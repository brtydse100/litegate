import asyncio
import hmac
import logging
from collections.abc import Awaitable
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Cookie, Depends, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
import jwt

from app.config import settings
from app.dependencies import get_current_user
from app.models import CurrentUser
from app.organization import OrganizationNode
from app.rate_limit import check_login_rate_limit, clear_login_failures, record_login_failure
from app.services import litellm as llm
from app.services import analytics_store, local_users
from app.services import extra_keys, generic_sso
from app.services import key_team_migration
from app.services import oidc as oidc_svc
from app.services import organization_messages, organization_store, organization_sync
from app.services.sso_legacy import resolve_sso_user_id
from app.services.sso_identity import lookup_binding, provider_authority

_logger = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/auth", tags=["auth"])
_OIDC_STATE_COOKIE = "litegate_oidc_state"
_SESSION_COOKIE = "litegate_session"
_CANONICAL_PATH = organization_messages.CANONICAL_PATH
_EXPIRED = {"Invalid state", "SSO configuration changed; start a new login"}


def _login_client_id(request: Request) -> str:
    host = request.client.host if request.client else "unknown"
    if host in {"127.0.0.1", "::1"}:
        forwarded = request.headers.get("x-real-ip", "").strip()
        if forwarded:
            host = forwarded
    return host[:128]


def _make_jwt(
    user_id: str,
    email: str,
    role: str = "user",
    auth_source: str = "sso",
    team_ids: list[str] | None = None,
) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expire_minutes)
    return jwt.encode(
        {
            "sub": user_id,
            "email": email,
            "role": role,
            "auth_source": auth_source,
            "team_ids": team_ids or [],
            "exp": expire,
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )


def _set_session_cookie(response: JSONResponse | RedirectResponse, token: str) -> None:
    response.set_cookie(
        _SESSION_COOKIE,
        token,
        max_age=settings.jwt_expire_minutes * 60,
        httponly=True,
        secure=settings.root_url.casefold().startswith("https://"),
        samesite="lax",
        path="/api",
    )


def _is_litellm_proxy_admin(user: dict | None) -> bool:
    if not isinstance(user, dict):
        return False
    details = user.get("user_info", user)
    return isinstance(details, dict) and details.get("user_role") == "proxy_admin"


async def _synchronize(
    user_id: str, synchronization: Awaitable[OrganizationNode | None], *, administrator: bool, keeps_keys: bool
) -> tuple[OrganizationNode | None, bool]:
    """Synchronize at sign-in; also whether a tolerated problem prevented it.

    LiteGate never blocks the keys of administrators or LiteLLM roles that keep
    theirs (``keeps_keys``), so several working keys must not keep them out. A team
    that is not ready must not keep out the administrator who has to fix it. Their
    keys and caps stay as they are and the error stays on the Organization page.
    Every other error, and everybody else, is still refused.
    """
    try:
        return await synchronization, False
    except HTTPException as exc:
        code = organization_messages.login_error_code(exc.detail)
        if not (administrator and code == "organization_team_not_ready" or (administrator or keeps_keys) and code == "organization_multiple_keys"):
            raise
        await asyncio.to_thread(organization_store.failed, user_id, str(exc.detail))
        return None, True


@router.get("/login")
async def login():
    if not settings.sso_enabled:
        raise HTTPException(status_code=503, detail="SSO not configured")
    state = oidc_svc.generate_state("generic" if settings.generic_sso_enabled else "oidc")
    url = generic_sso.get_authorization_url(state) if settings.generic_sso_enabled else await oidc_svc.get_authorization_url(state)
    response = RedirectResponse(url)
    response.set_cookie(
        _OIDC_STATE_COOKIE,
        state,
        max_age=600,
        httponly=True,
        secure=settings.root_url.casefold().startswith("https://"),
        samesite="lax",
        path="/api/auth",
    )
    return response


@router.get("/callback")
async def callback(
    code: str = Query(...),
    state: str = Query(...),
    state_cookie: str | None = Cookie(default=None, alias=_OIDC_STATE_COOKIE),
):
    """Finish SSO; a failure returns to the login page with only a short error code.

    Names, emails and team details never enter the URL: the member's detailed
    synchronization error stays in their stored status for administrators.
    """
    try:
        return await _callback(code, state, state_cookie)
    except HTTPException as exc:
        expired = isinstance(exc.detail, str) and exc.detail in _EXPIRED
        error = "sign_in_expired" if expired else organization_messages.login_error_code(exc.detail) or "sign_in_failed"
        response = RedirectResponse(f"{settings.root_url}/login?error={error}", status_code=303)
        response.delete_cookie(_OIDC_STATE_COOKIE, path="/api/auth")
        return response


async def _callback(code: str, state: str, state_cookie: str | None):
    if not state_cookie or not hmac.compare_digest(state, state_cookie) or not oidc_svc.validate_state(state):
        raise HTTPException(status_code=400, detail="Invalid state")
    nonce = oidc_svc.state_nonce(state)
    if not nonce:
        raise HTTPException(status_code=400, detail="Invalid state")
    expected_flow = "generic" if settings.generic_sso_enabled else "oidc"
    if oidc_svc.state_flow(state) != expected_flow:
        raise HTTPException(status_code=400, detail="SSO configuration changed; start a new login")
    if settings.generic_sso_enabled:
        claims = await generic_sso.get_user_claims(code, state)
    else:
        tokens = await oidc_svc.exchange_code(code)
        id_token = tokens.get("id_token")
        if not id_token:
            raise HTTPException(status_code=400, detail="No id_token in response")
        claims = await oidc_svc.verify_id_token(id_token, expected_nonce=nonce)
    user_id, email = claims["sub"], claims.get("email", "")
    if not isinstance(user_id, str) or not user_id.strip() or not isinstance(email, str):
        raise HTTPException(status_code=400, detail="SSO provider returned an invalid identity")
    email = email.strip().casefold()
    tree, default_team_id = settings.organization_hierarchy, settings.sso_default_team_id.strip()
    configured_team_ids = list(dict.fromkeys([*settings.mapped_team_ids(claims), *([default_team_id] if default_team_id else [])]))
    # Established organization budget policy remains authoritative.
    provider = provider_authority()
    binding = lookup_binding(provider, user_id)
    previous_user_id = binding["user_id"] if binding else user_id
    try:
        legacy_node = organization_sync.resolve(user_id, settings.oidc_groups(claims), email=email, source="sso")
    except HTTPException:
        # Persist rejected verified claims so existing sessions cannot retain
        # a previous managed organization path after a conflicting login.
        await organization_sync.record_identity(previous_user_id, email, "sso", settings.oidc_groups(claims))
        raise

    def validate_user_id(canonical_id: str) -> None:
        proposed_node = organization_sync.resolve(canonical_id, settings.oidc_groups(claims), email=email, source="sso")
        if legacy_node and proposed_node != legacy_node:
            raise HTTPException(status_code=409, detail=_CANONICAL_PATH)

    user_id = await resolve_sso_user_id(provider, user_id, email, validate_user_id=validate_user_id)
    node = await organization_sync.record_identity(user_id, email, "sso", settings.oidc_groups(claims))
    if legacy_node and node != legacy_node:
        raise HTTPException(status_code=409, detail=_CANONICAL_PATH)
    team_ids = [team for team in configured_team_ids if not tree.is_managed_team(team)]
    if settings.oidc_require_team_mapping and not team_ids and node is None:
        raise HTTPException(status_code=403, detail="Your SSO groups are not mapped to a LiteLLM team")

    provisioned_user = await llm.ensure_user_exists(user_id, email)
    if provisioned_user is None and (node or team_ids or settings.oidc_require_team_mapping or settings.inherit_litellm_admin):
        raise HTTPException(status_code=502, detail="Could not provision the LiteLLM user")
    role = "admin" if settings.is_admin_identity(email, claims) else "user"
    if settings.inherit_litellm_admin and _is_litellm_proxy_admin(provisioned_user):
        role = "admin"
    await extra_keys.at_sign_in(user_id, provisioned_user, administrator=role == "admin")
    synchronized, prevented = await _synchronize(
        user_id, organization_sync.synchronize_user(user_id), administrator=role == "admin", keeps_keys=extra_keys.keeps_keys(provisioned_user)
    )
    node = node if prevented else synchronized
    if node:
        # Settings may also name a team above the person's own; nobody else joins those.
        parents = set()
        for parent in tree.lineage(node)[:-1]:
            if parent.team_id in configured_team_ids and not prevented:
                try:
                    await organization_sync.sync_root(parent)
                    parents.add(parent.team_id)
                except HTTPException as exc:  # The next sign-in tries again.
                    _logger.warning("LiteLLM team %s is not ready for %s: %s", parent.team_id, user_id, exc.detail)
        team_ids = [node.team_id, *[team for team in configured_team_ids if team in team_ids or team in parents]]
    if team_ids:
        # Without a synchronization the organization team may not exist yet.
        await llm.sync_user_team_memberships(user_id, email, team_ids[1:] if prevented else team_ids)
        if node is None:
            await key_team_migration.migrate_user_keys(user_id, email, team_ids[0])

    token = _make_jwt(user_id, email, role, "sso", team_ids)
    response = RedirectResponse(f"{settings.root_url}/auth/callback")
    _set_session_cookie(response, token)
    response.delete_cookie(_OIDC_STATE_COOKIE, path="/api/auth")
    return response


@router.post("/local")
async def local_login(request: Request, username: str = Form(...), password: str = Form(...)):
    """Authenticate the bootstrap admin or an admin-created local account."""
    client_id = _login_client_id(request)
    check_login_rate_limit(client_id)
    bootstrap_match = bool(
        settings.local_auth_enabled
        and hmac.compare_digest(username, settings.local_auth_username or "")
        and hmac.compare_digest(password, settings.local_auth_password or "")
    )
    if bootstrap_match:
        user_id = f"local:{username.lower()}"
        email = f"{username}@local"
        role = "admin"
    elif settings.local_users_enabled and username.casefold() != (settings.local_auth_username or "").casefold():
        account = await asyncio.to_thread(local_users.authenticate, username, password)
        if not account:
            record_login_failure(client_id)
            raise HTTPException(status_code=401, detail="Invalid credentials")
        user_id = account["user_id"]
        email = account["email"]
        role = account["role"]
    else:
        record_login_failure(client_id)
        raise HTTPException(status_code=401, detail="Invalid credentials")
    clear_login_failures(client_id)
    provisioned = await llm.ensure_user_exists(user_id, email)
    if organization_sync.resolve(user_id, []) and provisioned is None:
        raise HTTPException(status_code=502, detail="Could not provision the LiteLLM user")
    await extra_keys.at_sign_in(user_id, provisioned, administrator=role == "admin")
    node, prevented = await _synchronize(
        user_id, organization_sync.remember(user_id, email, "local", []), administrator=role == "admin", keeps_keys=extra_keys.keeps_keys(provisioned)
    )
    if prevented:
        node = organization_sync.resolve(user_id, [], email=email, source="local")
    response = JSONResponse({"authenticated": True}, headers={"Cache-Control": "no-store"})
    _set_session_cookie(response, _make_jwt(user_id, email, role, "bootstrap" if bootstrap_match else "local", [node.team_id] if node else []))
    return response


@router.post("/logout")
async def logout():
    response = JSONResponse({"signed_out": True}, headers={"Cache-Control": "no-store"})
    response.delete_cookie(_SESSION_COOKIE, path="/api")
    return response


@router.get("/config")
async def auth_config():
    return {
        "sso_enabled": settings.sso_enabled,
        "local_enabled": settings.local_auth_enabled or settings.local_users_enabled,
        "login_text": settings.login_text,
        "logo_url": settings.logo_url,
    }


@router.get("/me")
async def me(current_user: CurrentUser = Depends(get_current_user)):
    if settings.analytics_enabled:
        await asyncio.to_thread(analytics_store.remember_portal_user, current_user.user_id, current_user.email, current_user.auth_source)
    return current_user
