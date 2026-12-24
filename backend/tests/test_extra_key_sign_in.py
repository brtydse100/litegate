"""Several working keys never keep an administrator out; everybody else is still refused."""

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.dependencies import decode_portal_token
from app.routers import auth
from app.services import extra_keys, litellm, local_users, organization_messages as messages, organization_store as store, organization_sync as sync
from tests.test_extra_key_budgets import managed, team  # noqa: F401 - shared fixture
from tests.test_extra_keys import events, proxy  # noqa: F401 - shared fixture


@pytest.fixture
def sign_in(team, proxy, monkeypatch):  # noqa: F811 - shared fixtures
    """Two working keys that LiteGate cannot reduce to one for ``ann``."""
    managed(proxy, "ann-1", spend=2.0)
    managed(proxy, "ann-2", spend=1.0)
    proxy.broken.update(("ann-1", "ann-2"))
    claims = {"sub": "ann", "email": "ann@example.invalid"}
    monkeypatch.setattr(auth.oidc_svc, "exchange_code", AsyncMock(return_value={"id_token": "id"}))
    monkeypatch.setattr(auth.oidc_svc, "verify_id_token", AsyncMock(return_value=claims))
    monkeypatch.setattr(auth, "resolve_sso_user_id", AsyncMock(return_value="ann"))
    monkeypatch.setattr(litellm, "ensure_user_exists", lambda user_id, email: proxy.get_user(user_id))
    memberships = AsyncMock()
    monkeypatch.setattr(litellm, "sync_user_team_memberships", memberships)

    async def sso():
        state = auth.oidc_svc.generate_state()
        return await auth.callback("code", state, state_cookie=state)

    return SimpleNamespace(sso=sso, memberships=memberships)


def session(response):
    cookie = next(value for value in response.headers.getlist("set-cookie") if value.startswith("litegate_session="))
    return decode_portal_token(cookie.split(";")[0].split("=", 1)[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("inherited", [False, True])
async def test_an_sso_administrator_signs_in_and_the_problem_is_reported(sign_in, proxy, monkeypatch, inherited):  # noqa: F811
    if inherited:
        monkeypatch.setattr(settings, "inherit_litellm_admin", True)
        proxy.roles["ann"] = "proxy_admin"
    else:
        monkeypatch.setattr(settings, "admin_emails", "ann@example.invalid")
    before = copy.deepcopy(proxy.keys)
    response = await sign_in.sso()
    assert response.headers["location"].endswith("/auth/callback")
    user = session(response)
    assert user.is_admin and user.team_ids == ["eng"]
    assert proxy.keys == before and not events("key.extra_blocked")  # Caps, teams and blocks are untouched.
    assert store.get("ann")["sync_error"].startswith("Multiple keys require aggregate")
    sign_in.memberships.assert_awaited_once_with("ann", "ann@example.invalid", [])
    await sync.reconcile()
    assert proxy.keys == before and store.get("ann")["sync_error"].startswith("Multiple keys require aggregate")


@pytest.mark.asyncio
async def test_anyone_else_is_still_refused(sign_in, proxy):  # noqa: F811
    response = await sign_in.sso()
    assert response.headers["location"].endswith("/login?error=organization_multiple_keys")
    assert not any(value.startswith("litegate_session=") for value in response.headers.getlist("set-cookie"))


@pytest.mark.asyncio
async def test_an_administrators_other_sync_errors_still_refuse(sign_in, monkeypatch):
    monkeypatch.setattr(settings, "admin_emails", "ann@example.invalid")
    monkeypatch.setattr(sync, "synchronize_user", AsyncMock(side_effect=HTTPException(409, "Your key could not move to Eng")))
    assert (await sign_in.sso()).headers["location"].endswith("/login?error=organization_key_move_blocked")


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "user"])
async def test_a_local_account_follows_the_same_rule(team, proxy, monkeypatch, role):  # noqa: F811
    local_users.create_user("ann", "ann@example.invalid", "synthetic-password", role)
    settings.organization_hierarchy.nodes[team.id].member.userIds.append("local:ann")
    managed(proxy, "ann-1", "local:ann")
    managed(proxy, "ann-2", "local:ann")
    proxy.broken.update(("ann-1", "ann-2"))
    monkeypatch.setattr(settings, "local_users_enabled", True)
    monkeypatch.setattr(litellm, "ensure_user_exists", lambda user_id, email: proxy.get_user(user_id))
    request = SimpleNamespace(client=SimpleNamespace(host="192.0.2.60"), headers={})
    if role == "user":
        with pytest.raises(HTTPException, match="Multiple keys require aggregate"):
            await auth.local_login(request, "ann", "synthetic-password")
        return
    user = session(await auth.local_login(request, "ann", "synthetic-password"))
    assert user.is_admin and user.team_ids == ["eng"]
    assert store.get("local:ann")["sync_error"].startswith("Multiple keys require aggregate")
    assert extra_keys.blocked_people() == []


@pytest.mark.asyncio
async def test_a_litellm_administrator_who_keeps_several_keys_signs_in_as_a_user(sign_in, proxy):  # noqa: F811
    proxy.roles["ann"] = "proxy_admin"
    before = copy.deepcopy(proxy.keys)
    response = await sign_in.sso()
    assert response.headers["location"].endswith("/auth/callback")
    assert not session(response).is_admin and proxy.keys == before


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["administrator", "proxy_admin", "user"])
async def test_a_team_that_is_not_ready_keeps_out_everyone_but_administrators(sign_in, proxy, monkeypatch, role):  # noqa: F811
    if role == "administrator":
        monkeypatch.setattr(settings, "admin_emails", "ann@example.invalid")
    elif role == "proxy_admin":
        proxy.roles["ann"] = "proxy_admin"
    monkeypatch.setattr(sync, "synchronize_user", AsyncMock(side_effect=HTTPException(409, messages.TEAM_NOT_READY)))
    target = (await sign_in.sso()).headers["location"]
    assert target.endswith("/auth/callback" if role == "administrator" else "/login?error=organization_team_not_ready")
