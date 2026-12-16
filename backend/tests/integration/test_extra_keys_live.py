"""One working key per person against the pinned LiteLLM, with keys people really make themselves.

The integration stack reserves *personal* key creation for administrators, so a
person makes their second key the way that setting still allows: as the admin of
a LiteLLM team, with their own key, through the same ``/key/generate``.
Everything created here is synthetic and removed again.
"""

import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import httpx
import jwt
import pytest
import pytest_asyncio

from app.config import settings
from app.dependencies import decode_portal_token
from app.organization import OrganizationHierarchy
from app.routers import auth
from app.services import audit, budget_enforcement, extra_keys, key_listing, litellm, litellm_roles, local_users
from app.services import organization_store as store, organization_sync as sync, person_keys

pytestmark = pytest.mark.skipif(os.environ.get("RUN_LITELLM_INTEGRATION") != "1", reason="requires the opt-in LiteLLM integration stack")


class Stack:
    """Calls LiteLLM as the master key or as a person, and removes what it created."""

    def __init__(self, client):
        self.client, self.users, self.teams = client, [], []

    async def call(self, path, sender=None, expect=200, **payload):
        headers = {"Authorization": f"Bearer {sender or settings.litellm_master_key}"}
        response = await self.client.post(path, headers=headers, json=payload)
        assert expect is None or response.status_code == expect, response.text[:300]
        return response

    async def person(self, prefix=""):
        user_id = f"{prefix}onekey-{uuid4().hex[:12]}"
        self.users.append(user_id)
        email = f"{user_id.removeprefix(prefix)}@example.invalid"
        await self.call("/user/new", user_id=user_id, user_email=email, user_role="internal_user", auto_create_key=False)
        return SimpleNamespace(id=user_id, email=email, key=(await litellm.generate_key(user_id, email))["key"])

    async def own_team(self, person):
        team_id = f"{person.id}-own-team"
        self.teams.append(team_id)
        await self.call("/team/new", team_id=team_id, members_with_roles=[{"role": "admin", "user_id": person.id}])
        return team_id

    async def second_key(self, person):
        team_id = await self.own_team(person)
        made = await self.call("/key/generate", person.key, team_id=team_id, key_alias=f"{person.id}-laptop")
        return made.json()["key"]

    async def chat(self, key):
        message = {"model": "litegate-integration-mock", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 5}
        return (await self.call("/chat/completions", key, expect=None, **message)).status_code

    async def ui_session(self, person):
        password = f"Aa1!{uuid4().hex}"  # LiteLLM 1.109 requires mixed characters.
        await self.call("/user/update", user_id=person.id, password=password)
        response = await self.call("/v2/login", username=person.email, password=password)
        return jwt.decode(response.json()["token"], options={"verify_signature": False})["key"]

    async def clean(self):
        for user_id in self.users:
            tokens = [key["token"] for key in (await litellm.list_keys(size=100, user_id=user_id))["keys"]]
            if tokens:
                await self.call("/key/delete", expect=None, keys=tokens)
        for team_id in self.teams:
            await self.call("/team/delete", expect=None, team_ids=[team_id])
        await self.call("/user/delete", expect=None, user_ids=self.users)


@pytest_asyncio.fixture
async def stack(monkeypatch):
    monkeypatch.setattr(extra_keys, "key_listing", key_listing)  # Off by default in tests.
    async with httpx.AsyncClient(base_url=settings.litellm_url, timeout=30) as client:
        result = Stack(client)
        try:
            yield result
        finally:
            await result.clean()


async def records(user_id):
    """Both replies LiteGate reads must agree on the fields its decisions use."""
    owned = {key["key_alias"]: key for key in await litellm.list_user_keys(user_id)}
    listed = {key["key_alias"]: key for key in await key_listing.list_all_keys() if key.get("user_id") == user_id}
    assert owned.keys() == listed.keys()
    for alias, key in owned.items():
        info = await litellm.get_key_info(key["token"])
        for field in ("created_by", "blocked", "team_id", "user_id", "expires"):
            assert key[field] == listed[alias][field] == info[field]
    return owned


def blocks(user_id):
    return [event for event in audit.list_events() if event["action"] == "key.extra_blocked" and event["target"] == user_id]


@pytest.mark.asyncio
async def test_a_self_made_key_is_blocked_and_blocked_again(stack):
    person = await stack.person()
    own = await stack.second_key(person)
    assert await stack.chat(own) == 200
    store.remember(person.id, person.email, "sso", [])

    # LiteLLM writes last_active in batches; without it the evidence must still hold.
    for _ in range(20):
        keys = await records(person.id)
        if keys[f"{person.id}-laptop"]["last_active"]:
            break
        await asyncio.sleep(2)
    official, laptop = keys[f"{person.id}'s key"], keys[f"{person.id}-laptop"]
    assert (official["created_by"], laptop["created_by"]) == ("default_user_id", person.id)
    assert person_keys.parsed(laptop["last_active"]) and official["last_active"] is None
    assert person_keys.parsed(official["created_at"]) < person_keys.parsed(laptop["created_at"])
    assert official["blocked"] is None and laptop["blocked"] is None

    # The self-made key is newer and the only one used, yet LiteGate's key stays.
    await extra_keys.sweep()
    assert await stack.chat(own) in (401, 403) and await stack.chat(person.key) == 200
    assert (await records(person.id))[f"{person.id}-laptop"]["blocked"] is True
    assert blocks(person.id)[0]["details"]["key_alias"] == f"{person.id}-laptop"

    await litellm.update_key(laptop["token"], {"blocked": False})
    assert await stack.chat(own) == 200
    await extra_keys.sweep()
    assert await stack.chat(own) in (401, 403) and await stack.chat(person.key) == 200
    assert [event["details"]["blocked_again"] for event in blocks(person.id)] == [True, False]


@pytest.mark.asyncio
async def test_a_key_without_a_recorded_creator_never_wins_over_litegates(stack):
    """LiteLLM records no creator for the key /user/new adds by itself, as on old keys."""
    user_id = f"onekey-{uuid4().hex[:12]}"
    stack.users.append(user_id)
    automatic = (await stack.call("/user/new", user_id=user_id, user_email=f"{user_id}@example.invalid", user_role="internal_user")).json()["key"]
    official = (await litellm.generate_key(user_id, f"{user_id}@example.invalid"))["key"]
    assert {key["created_by"] for key in await litellm.list_user_keys(user_id)} == {None, "default_user_id"}
    store.remember(user_id, f"{user_id}@example.invalid", "sso", [])
    await extra_keys.sweep()
    assert await stack.chat(automatic) in (401, 403) and await stack.chat(official) == 200


@pytest.mark.asyncio
async def test_a_dashboard_session_is_not_a_second_key(stack):
    person = await stack.person()
    session = await stack.ui_session(person)
    info = await litellm.get_key_info(session)
    assert (info["team_id"], info["user_id"], info["created_by"]) == ("litellm-dashboard", person.id, None)
    store.remember(person.id, person.email, "sso", [])
    assert len(await litellm.list_user_keys(person.id)) == 1
    await extra_keys.sweep()
    assert not blocks(person.id) and not (await litellm.get_key_info(session))["blocked"]
    assert await stack.chat(person.key) == 200


@pytest.mark.asyncio
async def test_after_the_role_switch_no_key_of_theirs_can_make_another(stack):
    person = await stack.person()
    own = await stack.second_key(person)
    session = await stack.ui_session(person)
    store.remember(person.id, person.email, "sso", [])
    assert await litellm_roles.restrict_known_users() == 1
    assert litellm_roles.role_of(await litellm.get_user(person.id)) == "internal_user_viewer"
    for key in (person.key, own, session):
        for payload in ({}, {"team_id": f"{person.id}-own-team"}):
            assert (await stack.call("/key/generate", key, expect=None, **payload)).status_code in (400, 401, 403)
    # Nor can they lift a block.
    await extra_keys.sweep()
    for path, payload in (("/key/update", {"key": own, "blocked": False}), ("/key/unblock", {"key": own})):
        assert (await stack.call(path, person.key, expect=None, **payload)).status_code in (400, 401, 403)
    assert await stack.chat(own) in (401, 403) and await stack.chat(person.key) == 200


@pytest.mark.asyncio
async def test_the_team_pass_counts_blocked_spend_and_passes_an_administrator_by(stack, monkeypatch):
    person, admin = await stack.person(), await stack.person("local:")
    name, password = admin.id.removeprefix("local:"), uuid4().hex
    local_users.create_user(name, admin.email, password, "admin")
    monkeypatch.setattr(settings, "local_users_enabled", True)
    own = await stack.second_key(person)
    second = (await litellm.generate_key(admin.id, admin.email, key_alias=f"{name} second"))["key"]
    await litellm.update_key(own, {"spend": 12.5})
    await litellm.update_key(second, {"max_budget": 7, "spend": 3})
    team_id = f"onekey-team-{uuid4().hex[:12]}"
    stack.teams.append(team_id)
    member = {"name": team_id, "litellmTeamId": team_id, "userIds": [person.id, admin.id], "budget": {"groupTotal": 100, "duration": "30d"}}
    hierarchy = OrganizationHierarchy.model_validate({"levels": [{"name": "Team", "groups": [{"members": [member]}]}]})
    monkeypatch.setattr(settings, "organization_hierarchy", hierarchy)
    for attribute, value in {"_spent": {}, "_primed": False, "_snapshot": None, "_marked": set()}.items():
        monkeypatch.setattr(budget_enforcement, attribute, value)
    for who, source in ((person, "explicit"), (admin, "local")):
        store.remember(who.id, who.email, source, [])
        budget_enforcement.mark_participant(who.id)

    await sync.reconcile()
    await sync.reconcile()  # The first pass may still be moving keys into the new team.

    assert store.get(person.id)["sync_error"] is None
    kept = await litellm.get_key_info(person.key)
    assert (kept["team_id"], kept["max_budget"]) == (team_id, 37.5)  # Half of 100, minus 12.50 on the blocked key.
    assert await stack.chat(own) in (401, 403) and await stack.chat(person.key) == 200

    # The administrator keeps both keys and caps, is reported, and can sign in.
    assert store.get(admin.id)["sync_error"].startswith("Multiple keys require aggregate")
    request = SimpleNamespace(client=SimpleNamespace(host="192.0.2.61"), headers={})
    response = await auth.local_login(request, name, password)
    cookie = next(value for value in response.headers.getlist("set-cookie") if value.startswith("litegate_session="))
    user = decode_portal_token(cookie.split(";")[0].split("=", 1)[1])
    assert user.is_admin and user.team_ids == [team_id]
    info = await litellm.get_key_info(second)
    assert (info["max_budget"], info["blocked"], info["team_id"]) == (7, None, None)
    assert await stack.chat(admin.key) == await stack.chat(second) == 200
