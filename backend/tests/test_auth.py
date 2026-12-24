from unittest.mock import AsyncMock, patch
from http.cookies import SimpleCookie

import jwt
import pytest
from fastapi import HTTPException
from jwt import InvalidTokenError
from starlette.requests import Request

from app.dependencies import decode_portal_token, get_current_user
from app.config import settings
from app.routers import auth
from app.services import organization_messages


@pytest.fixture(autouse=True)
def key_migration(monkeypatch):
    monkeypatch.setattr(auth.key_team_migration, "migrate_user_keys", AsyncMock())


def _response_cookie(response, name: str) -> str:
    cookies = SimpleCookie()
    for header_name, value in response.raw_headers:
        if header_name == b"set-cookie":
            cookies.load(value.decode("latin-1"))
    return cookies[name].value


def test_portal_token_round_trip():
    token = jwt.encode(
        {
            "sub": "user-1",
            "email": "user@example.com",
            "role": "admin",
            "auth_source": "sso",
            "team_ids": ["team-primary", "team-secondary"],
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    user = decode_portal_token(token)
    assert user.user_id == "user-1"
    assert user.is_admin is True
    assert user.team_ids == ["team-primary", "team-secondary"]


def test_portal_token_requires_subject():
    token = jwt.encode({"email": "nobody@example.com"}, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    with pytest.raises(InvalidTokenError):
        decode_portal_token(token)


def test_session_cookie_authenticates_without_authorization_header():
    token = auth._make_jwt("cookie-user", "cookie@example.com")
    user = get_current_user(credentials=None, session_cookie=token)
    assert user.user_id == "cookie-user"
    assert user.email == "cookie@example.com"


@pytest.mark.asyncio
async def test_sso_callback_syncs_mapped_teams_and_embeds_them_in_token(monkeypatch):
    state = auth.oidc_svc.generate_state()
    monkeypatch.setattr(auth.settings, "oidc_groups_claim", "groups")
    monkeypatch.setattr(auth.settings, "admin_groups", "ENGINEERING")
    monkeypatch.setattr(
        auth.settings,
        "oidc_group_team_mapping",
        {"Engineering": ["team-primary", "team-shared"]},
    )
    monkeypatch.setattr(auth.settings, "oidc_require_team_mapping", True)
    monkeypatch.setattr(auth.settings, "sso_default_team_id", "team-everyone")
    monkeypatch.setattr(auth.settings, "inherit_litellm_admin", False)

    with (
        patch.object(auth.oidc_svc, "validate_state", return_value=True),
        patch.object(auth.oidc_svc, "exchange_code", new=AsyncMock(return_value={"id_token": "id"})),
        patch.object(
            auth.oidc_svc,
            "verify_id_token",
            new=AsyncMock(
                return_value={
                    "sub": "oidc-user",
                    "email": "user@example.com",
                    "groups": ["engineering"],
                }
            ),
        ),
        patch.object(auth.llm, "ensure_user_exists", new=AsyncMock(return_value={"user_id": "oidc-user"})),
        patch.object(auth.llm, "sync_user_team_memberships", new=AsyncMock()) as sync,
    ):
        response = await auth.callback("code", state, state_cookie=state)

    sync.assert_awaited_once_with("oidc-user", "user@example.com", ["team-primary", "team-shared", "team-everyone"])
    assert "#token=" not in response.headers["location"]
    token = _response_cookie(response, "litegate_session")
    user = decode_portal_token(token)
    assert user.is_admin is True
    assert user.team_ids == ["team-primary", "team-shared", "team-everyone"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("inherit_litellm_admin", "litellm_role", "is_admin"),
    [
        (True, "proxy_admin", True),
        (True, "proxy_admin_viewer", False),
        (True, "org_admin", False),
        (True, "team_admin", False),
        (True, "internal_user", False),
        (False, "proxy_admin", False),
    ],
)
async def test_sso_callback_optionally_inherits_only_full_litellm_admin(monkeypatch, inherit_litellm_admin, litellm_role, is_admin):
    state = auth.oidc_svc.generate_state()
    monkeypatch.setattr(auth.settings, "admin_emails", "")
    monkeypatch.setattr(auth.settings, "admin_groups", "")
    monkeypatch.setattr(auth.settings, "oidc_group_team_mapping", {})
    monkeypatch.setattr(auth.settings, "oidc_require_team_mapping", False)
    monkeypatch.setattr(auth.settings, "sso_default_team_id", "team-everyone")
    monkeypatch.setattr(auth.settings, "inherit_litellm_admin", inherit_litellm_admin)

    with (
        patch.object(auth.oidc_svc, "validate_state", return_value=True),
        patch.object(auth.oidc_svc, "exchange_code", new=AsyncMock(return_value={"id_token": "id"})),
        patch.object(
            auth.oidc_svc,
            "verify_id_token",
            new=AsyncMock(return_value={"sub": "oidc-user", "email": "user@example.com"}),
        ),
        patch.object(
            auth.llm,
            "ensure_user_exists",
            new=AsyncMock(return_value={"user_info": {"user_role": litellm_role}}),
        ),
        patch.object(auth.llm, "sync_user_team_memberships", new=AsyncMock()) as sync,
    ):
        response = await auth.callback("code", state, state_cookie=state)

    sync.assert_awaited_once_with("oidc-user", "user@example.com", ["team-everyone"])
    user = decode_portal_token(_response_cookie(response, "litegate_session"))
    assert user.is_admin is is_admin


@pytest.mark.asyncio
async def test_default_team_satisfies_required_team_mapping(monkeypatch):
    state = auth.oidc_svc.generate_state()
    monkeypatch.setattr(auth.settings, "oidc_group_team_mapping", {"Engineering": "team-eng"})
    monkeypatch.setattr(auth.settings, "oidc_require_team_mapping", True)
    monkeypatch.setattr(auth.settings, "sso_default_team_id", "team-everyone")
    monkeypatch.setattr(auth.settings, "inherit_litellm_admin", False)

    with (
        patch.object(auth.oidc_svc, "validate_state", return_value=True),
        patch.object(auth.oidc_svc, "exchange_code", new=AsyncMock(return_value={"id_token": "id"})),
        patch.object(
            auth.oidc_svc,
            "verify_id_token",
            new=AsyncMock(return_value={"sub": "user", "email": "user@example.com", "groups": ["Finance"]}),
        ),
        patch.object(auth.llm, "ensure_user_exists", new=AsyncMock(return_value={"user_id": "user"})),
        patch.object(auth.llm, "sync_user_team_memberships", new=AsyncMock()) as sync,
        patch.object(auth.key_team_migration, "migrate_user_keys", new=AsyncMock()) as migrate,
    ):
        response = await auth.callback("code", state, state_cookie=state)

    sync.assert_awaited_once_with("user", "user@example.com", ["team-everyone"])
    migrate.assert_awaited_once_with("user", "user@example.com", "team-everyone")
    assert decode_portal_token(_response_cookie(response, "litegate_session")).team_ids == ["team-everyone"]


@pytest.mark.asyncio
async def test_sso_callback_rejects_user_without_required_team_mapping(monkeypatch):
    state = auth.oidc_svc.generate_state()
    monkeypatch.setattr(auth.settings, "oidc_group_team_mapping", {"Engineering": "team-eng"})
    monkeypatch.setattr(auth.settings, "oidc_require_team_mapping", True)
    monkeypatch.setattr(auth.settings, "sso_default_team_id", "")

    with (
        patch.object(auth.oidc_svc, "validate_state", return_value=True),
        patch.object(auth.oidc_svc, "exchange_code", new=AsyncMock(return_value={"id_token": "id"})),
        patch.object(
            auth.oidc_svc,
            "verify_id_token",
            new=AsyncMock(return_value={"sub": "user", "groups": ["Finance"]}),
        ),
        patch.object(auth.llm, "ensure_user_exists", new=AsyncMock()) as ensure,
    ):
        with pytest.raises(HTTPException) as exc:
            await auth._callback("code", state, state_cookie=state)

    assert exc.value.status_code == 403
    ensure.assert_not_awaited()


@pytest.mark.asyncio
async def test_sso_callback_allows_unmapped_user_without_default_team(monkeypatch):
    state = auth.oidc_svc.generate_state()
    monkeypatch.setattr(auth.settings, "admin_emails", "")
    monkeypatch.setattr(auth.settings, "admin_groups", "")
    monkeypatch.setattr(auth.settings, "oidc_group_team_mapping", {})
    monkeypatch.setattr(auth.settings, "oidc_require_team_mapping", False)
    monkeypatch.setattr(auth.settings, "sso_default_team_id", "")
    monkeypatch.setattr(auth.settings, "inherit_litellm_admin", False)

    with (
        patch.object(auth.oidc_svc, "validate_state", return_value=True),
        patch.object(auth.oidc_svc, "exchange_code", new=AsyncMock(return_value={"id_token": "id"})),
        patch.object(
            auth.oidc_svc,
            "verify_id_token",
            new=AsyncMock(return_value={"sub": "oidc-user", "email": "user@example.com"}),
        ),
        patch.object(auth.llm, "ensure_user_exists", new=AsyncMock(return_value={"user_id": "oidc-user"})),
        patch.object(auth.llm, "sync_user_team_memberships", new=AsyncMock()) as sync,
    ):
        response = await auth.callback("code", state, state_cookie=state)

    sync.assert_not_awaited()
    user = decode_portal_token(_response_cookie(response, "litegate_session"))
    assert user.team_ids == []


@pytest.mark.asyncio
async def test_sso_callback_deduplicates_default_and_mapped_team(monkeypatch):
    state = auth.oidc_svc.generate_state()
    monkeypatch.setattr(auth.settings, "oidc_group_team_mapping", {"Engineering": "team-engineering"})
    monkeypatch.setattr(auth.settings, "oidc_require_team_mapping", False)
    monkeypatch.setattr(auth.settings, "sso_default_team_id", "team-engineering")
    monkeypatch.setattr(auth.settings, "inherit_litellm_admin", False)

    with (
        patch.object(auth.oidc_svc, "validate_state", return_value=True),
        patch.object(auth.oidc_svc, "exchange_code", new=AsyncMock(return_value={"id_token": "id"})),
        patch.object(
            auth.oidc_svc,
            "verify_id_token",
            new=AsyncMock(return_value={"sub": "oidc-user", "email": "user@example.com", "groups": ["Engineering"]}),
        ),
        patch.object(auth.llm, "ensure_user_exists", new=AsyncMock(return_value={"user_id": "oidc-user"})),
        patch.object(auth.llm, "sync_user_team_memberships", new=AsyncMock()) as sync,
    ):
        response = await auth.callback("code", state, state_cookie=state)

    sync.assert_awaited_once_with("oidc-user", "user@example.com", ["team-engineering"])
    user = decode_portal_token(_response_cookie(response, "litegate_session"))
    assert user.team_ids == ["team-engineering"]


@pytest.mark.asyncio
async def test_sso_callback_fails_closed_when_mapped_user_cannot_be_provisioned(monkeypatch):
    state = auth.oidc_svc.generate_state()
    monkeypatch.setattr(auth.settings, "oidc_group_team_mapping", {"Engineering": "team-eng"})
    monkeypatch.setattr(auth.settings, "oidc_require_team_mapping", False)

    with (
        patch.object(auth.oidc_svc, "validate_state", return_value=True),
        patch.object(auth.oidc_svc, "exchange_code", new=AsyncMock(return_value={"id_token": "id"})),
        patch.object(
            auth.oidc_svc,
            "verify_id_token",
            new=AsyncMock(return_value={"sub": "user", "groups": ["Engineering"]}),
        ),
        patch.object(auth.llm, "ensure_user_exists", new=AsyncMock(return_value=None)),
        patch.object(auth.llm, "sync_user_team_memberships", new=AsyncMock()) as sync,
    ):
        with pytest.raises(HTTPException) as exc:
            await auth._callback("code", state, state_cookie=state)

    assert exc.value.status_code == 502
    sync.assert_not_awaited()


@pytest.mark.asyncio
async def test_sso_callback_rejects_state_from_another_browser():
    with patch.object(auth.oidc_svc, "validate_state", return_value=True):
        with pytest.raises(HTTPException) as exc:
            await auth._callback("code", "signed-state", state_cookie="different-state")
    assert exc.value.status_code == 400


def test_oidc_state_carries_a_verifiable_nonce():
    state = auth.oidc_svc.generate_state()
    assert auth.oidc_svc.validate_state(state) is True
    assert len(auth.oidc_svc.state_nonce(state)) >= 16


@pytest.mark.asyncio
async def test_local_login_uses_httponly_session_cookie(monkeypatch):
    monkeypatch.setattr(auth.settings, "local_auth_username", "admin")
    monkeypatch.setattr(auth.settings, "local_auth_password", "strong-test-password")
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/local",
            "headers": [],
            "client": ("192.0.2.44", 12345),
            "server": ("testserver", 80),
            "scheme": "http",
        }
    )
    with patch.object(auth.llm, "ensure_user_exists", new=AsyncMock(return_value={})):
        response = await auth.local_login(request, "admin", "strong-test-password")

    assert response.body == b'{"authenticated":true}'
    assert _response_cookie(response, "litegate_session")
    session_header = next(
        value.decode("latin-1") for name, value in response.raw_headers if name == b"set-cookie" and value.startswith(b"litegate_session=")
    )
    assert "HttpOnly" in session_header
    assert "SameSite=lax" in session_header


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("detail", "code"),
    [
        (
            'Organization mappings conflict; each user must belong to one organizational path. This account is matched by userIds "alice@example.com"',
            "organization_mapping_conflict",
        ),
        ('Your managed organization mapping was removed: no team lists user ID "alice", email "alice@example.com"', "organization_mapping_removed"),
        (auth._CANONICAL_PATH, "organization_identity_mismatch"),
        ('Your key could not move to Secret / Team: its current LiteLLM team "Hidden" (hidden-team) is not managed', "organization_key_move_blocked"),
        (organization_messages.TEAM_NOT_READY, "organization_team_not_ready"),
        ("Multiple keys require aggregate budget accounting; existing controls were preserved", "organization_multiple_keys"),
        ("Your SSO groups are not mapped to a LiteLLM team", "team_not_mapped"),
        ("Invalid state", "sign_in_expired"),
        ("SSO configuration changed; start a new login", "sign_in_expired"),
        ("LiteLLM unavailable for alice@example.com", "sign_in_failed"),
    ],
)
async def test_failed_sso_callback_redirects_with_only_an_error_code(monkeypatch, detail, code):
    monkeypatch.setattr(auth, "_callback", AsyncMock(side_effect=HTTPException(status_code=409, detail=detail)))
    response = await auth.callback("code", "state", state_cookie="state")
    assert response.status_code == 303
    location = response.headers["location"]
    assert location == f"{auth.settings.root_url}/login?error={code}"
    for private in ("alice", "example.com", "Secret", "Hidden", "hidden-team"):
        assert private not in location
    cookies = response.headers.getlist("set-cookie")
    assert any(cookie.startswith("litegate_oidc_state=") and "Path=/api/auth" in cookie for cookie in cookies)
    assert not any(cookie.startswith("litegate_session=") for cookie in cookies)
