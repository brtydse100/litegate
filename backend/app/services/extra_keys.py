"""Strictly one working key per person: block the extra ones, never delete them.

Extra keys are keys people made themselves in LiteLLM before LiteGate took that
away. Exactly one key keeps working; the rest are blocked in LiteLLM, which an
administrator can undo. The rule looks only at working keys, so an extra that an
administrator unblocks is blocked again only while another key still works: to
switch someone to it, block their current key.

Nothing is blocked for administrators, for people LiteGate does not manage, or
when it is unclear whether a key is extra; unclear cases are reported instead.
"""

import asyncio
import logging
from datetime import datetime, timezone

from fastapi import HTTPException

from app.config import settings
from app.services import audit, key_listing, key_rotation_freeze, key_secrets, litellm, litellm_roles, local_users, organization_store, person_keys

_logger = logging.getLogger(__name__)
_EPOCH = datetime.fromtimestamp(0, timezone.utc)
# Process-local, like the single replica itself: every sweep rebuilds them.
_blocked: dict[str, list[str]] = {}
_reported: dict[str, str] = {}
_background: asyncio.Task | None = None


def blocked_people() -> list[dict]:
    """People with blocked keys beside a working one, as of the last sweep."""
    return [{"user_id": user_id, "keys": names} for user_id, names in sorted(_blocked.items())]


def _token(key: dict) -> str:
    return key.get("token") or key.get("api_key") or key.get("key") or ""


def _remember(user_id: str, keys: list[dict]) -> None:
    names = [person_keys.label(key) for key in person_keys.blocked_extras(keys)]
    if names:
        _blocked[user_id] = names
    else:
        _blocked.pop(user_id, None)


async def _audit(action: str, user_id: str, outcome: str, details: dict) -> None:
    await asyncio.to_thread(audit.record, actor_id="system:litegate", actor_email="", action=action, target=user_id, outcome=outcome, details=details)


async def _unresolved(user_id: str, reason: str) -> None:
    """Report a person whose extra keys were left alone, once per reason."""
    if _reported.get(user_id) == reason:
        return
    _reported[user_id] = reason
    _logger.warning("Extra keys of %s need an administrator: %s", user_id, reason)
    await _audit("key.extra_unresolved", user_id, "failure", {"reason": reason})


def _administrator(user_id: str, identity: dict | None, emails: set[str]) -> bool | None:
    """Whether the person is a LiteGate administrator; None when only a sign-in can tell."""
    if user_id == f"local:{(settings.local_auth_username or '').lower()}":
        return True
    account = local_users.get_user(user_id.removeprefix("local:")) if user_id.startswith("local:") else None
    if account:
        return account["role"] == "admin"
    if any(settings.is_admin_email(email) for email in emails):
        return True
    if settings.admin_groups_set:
        if identity is None or identity["auth_source"] != "sso":
            return None  # Group claims are stored only for organization members.
        if {group.casefold() for group in identity["groups"]} & settings.admin_groups_set:
            return True
    return None if settings.admin_emails_set and not any(emails) else False


def keeps_keys(user: dict | None) -> bool:
    """LiteLLM administrators and other special roles may have several keys."""
    return litellm_roles.role_of(user) not in (litellm_roles.SELF_SERVICE, litellm_roles.VIEWER, None)


def _unclear(key: dict) -> bool:
    """Leftovers of an interrupted LiteGate rotation, and service account keys."""
    metadata = key.get("metadata") if isinstance(key.get("metadata"), dict) else {}
    alias = str(key.get("key_alias") or "")
    return key_rotation_freeze.frozen(key) or alias.startswith("litegate-rotation-") or bool(metadata.get("service_account_id"))


def _litegate_evidence(key: dict, user_id: str, emails: set[str]) -> int:
    """How surely LiteGate issued this key: 2 proven, 1 likely, 0 no evidence.

    Proven: LiteGate stored this key's secret, or LiteLLM recorded somebody other
    than the person as its creator (``default_user_id`` for the master key) and it
    carries LiteGate's alias. Likely: that alias without a recorded creator, as on
    keys older than LiteLLM's ``created_by``; LiteLLM always records a person who
    makes a key. An alias on the person's own key proves nothing.
    """
    if key_secrets.get(_token(key), user_id):
        return 2
    names = {f"{name.split('@')[0]}'s key".casefold() for name in emails if name} | {f"{user_id.split(':')[-1]}'s key".casefold()}
    alias = str(key.get("key_alias") or "").casefold()
    creator = key.get("created_by")
    if creator == user_id or not any(alias.startswith(name) for name in names):
        return 0
    return 2 if creator else 1


def choose(keys: list[dict], user_id: str, emails: set[str]) -> dict:
    """The key to keep: LiteGate's, else last used, highest spend, newest."""
    return max(
        keys,
        key=lambda key: (
            _litegate_evidence(key, user_id, emails),
            person_keys.parsed(key.get("last_active")) or _EPOCH,
            litellm.total_key_spend([key]),
            person_keys.parsed(key.get("created_at")) or _EPOCH,
            _token(key),
        ),
    )


async def _block(user_id: str, key: dict, kept: dict) -> None:
    token = _token(key)
    await litellm.update_key(token, {"blocked": True})
    verified = await litellm.get_key_info(token)
    if not verified or verified.get("user_id") != user_id or not verified.get("blocked"):
        raise HTTPException(502, f'LiteLLM did not confirm blocking "{person_keys.label(key)}"')
    name = person_keys.label(key)
    details = {"key_alias": name, "key_id": key_secrets.key_hash(token)[:12], "kept_key_alias": person_keys.label(kept)}
    await _audit("key.extra_blocked", user_id, "success", {**details, "blocked_again": name in _blocked.get(user_id, [])})


async def block_extras(user_id: str, *, administrator: bool | None = None) -> None:
    """Leave one working key for this person. Failures stay with this person.

    ``administrator`` is the role a sign-in just established; a sweep derives it.
    """
    from app.services import organization_sync

    try:
        async with organization_sync.lock_for("user", user_id):
            if user_id not in key_rotation_freeze.active:
                await _block_extras(user_id, administrator)
    except HTTPException as exc:
        await _unresolved(user_id, f"Extra keys could not be blocked: {exc.detail}")
    except Exception:
        _logger.exception("Checking extra keys of %s failed", user_id)


async def at_sign_in(user_id: str, user: dict | None, *, administrator: bool) -> None:
    """Catch people the sweep has not met, from the record the sign-in already read."""
    keys = user.get("keys") if isinstance(user, dict) else None
    if len([key for key in litellm.without_ui_sessions(keys or []) if person_keys.usable(key)]) > 1:
        await block_extras(user_id, administrator=administrator)


async def _block_extras(user_id: str, administrator: bool | None) -> None:
    user = await litellm.get_user(user_id)
    if not user or keeps_keys(user):
        _blocked.pop(user_id, None)
        return
    keys = litellm.without_ui_sessions(user.get("keys") or [])
    working = [key for key in keys if person_keys.usable(key)]
    if len(working) < 2:
        _reported.pop(user_id, None)
        _remember(user_id, keys)
        return
    identity = await asyncio.to_thread(organization_store.get, user_id)
    details = user.get("user_info") if isinstance(user.get("user_info"), dict) else user
    emails = {value for value in (details.get("user_email"), identity and identity["email"]) if isinstance(value, str)}
    if administrator is None:
        administrator = await asyncio.to_thread(_administrator, user_id, identity, emails)
    if administrator:
        _blocked.pop(user_id, None)
        return
    if administrator is None:
        await _unresolved(user_id, "This person may be an administrator; checked again at their next sign-in")
        return
    # Decide from live records: ownership, use and spend may have changed.
    live = [{**(await litellm.get_key_info(_token(key)) or {}), "token": _token(key)} for key in working if _token(key)]
    live = [key for key in litellm.without_ui_sessions(live) if key.get("user_id") == user_id and person_keys.usable(key)]
    clear = [key for key in live if not _unclear(key)]
    failures = []
    if len(clear) > 1:
        kept = await asyncio.to_thread(choose, clear, user_id, emails)
        for key in clear:
            if key is kept:
                continue
            try:
                await _block(user_id, key, kept)
            except HTTPException as exc:
                failures.append(str(exc.detail))
    _remember(user_id, litellm.without_ui_sessions(await litellm.list_user_keys(user_id)))
    if failures:
        raise HTTPException(502, "; ".join(failures))
    if len(live) > 1 and len(clear) < len(live):
        await _unresolved(user_id, "A key left by an interrupted replacement or a service account works beside the person's own key")
    else:
        _reported.pop(user_id, None)


async def sweep() -> None:
    """Find people LiteGate manages with several working keys and leave each one key."""
    try:
        people = set(await asyncio.to_thread(litellm_roles.known_user_ids))
        try:
            listed = await key_listing.list_all_keys()
        except HTTPException as exc:
            if exc.status_code != 409:
                _logger.warning("Could not check for extra keys: %s", exc.detail)
                return
            candidates = people  # Too many keys for one listing: read person by person.
        else:
            owned: dict[str, list[dict]] = {}
            for key in litellm.without_ui_sessions(listed):
                if key.get("user_id") in people:
                    owned.setdefault(key["user_id"], []).append(key)
            for user_id in set(_blocked) - set(owned):
                del _blocked[user_id]
            candidates = {user_id for user_id, keys in owned.items() if len([key for key in keys if person_keys.usable(key)]) > 1}
            for user_id in set(owned) - candidates:
                _remember(user_id, owned[user_id])
        semaphore = asyncio.Semaphore(litellm_roles.STARTUP_CONCURRENCY)

        async def one(user_id: str) -> None:
            async with semaphore:
                await block_extras(user_id)

        await asyncio.gather(*(one(user_id) for user_id in sorted(candidates)))
    except Exception:
        # The next pass retries; budgets and sign-ins must not fail over this.
        _logger.exception("Checking for extra keys failed")


async def _people_pass() -> None:
    await litellm_roles.restrict_known_users()
    if not settings.organization_hierarchy.levels:
        await sweep()  # With a hierarchy the organization pass does this before budgets.


def start_people_pass() -> None:
    """Retry role switches (and, without a hierarchy, the key check) beside the regular sync."""
    global _background
    if _background is None or _background.done():
        _background = asyncio.get_running_loop().create_task(_people_pass())


async def stop_people_pass() -> None:
    if _background is not None:
        _background.cancel()
        await asyncio.gather(_background, return_exceptions=True)
