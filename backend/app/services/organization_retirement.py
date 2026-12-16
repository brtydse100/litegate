"""Durable creation evidence, stale-membership removal and removed-team retirement."""

import asyncio
import logging
from datetime import datetime, timezone

from fastapi import HTTPException

from app.config import settings
from app.services import audit, litellm, local_users, organization_messages as messages, organization_store
from app.services import organization_client as upstream

_logger = logging.getLogger("uvicorn.error")
# Kept teams shown to administrators after the last pass.
_issues: list[dict] = []
# Last reason audited per team. The periodic reconciler would otherwise record
# an identical event every pass. Production is single-replica, so process-local
# state suffices; a restart re-reports each candidate once.
_reported: dict[str, str] = {}
# LiteLLM adds the account behind its master key to every team created with it.
# The name is a constant in LiteLLM, not a setting.
_BUILT_IN_ADMIN = "default_user_id"


def mark_created(team_id: str, node_id: str) -> None:
    """Call only after this installation's create operation is confirmed."""
    now = datetime.now(timezone.utc).isoformat()
    with local_users.connect() as db:
        db.execute(
            """INSERT INTO organization_owned_teams(team_id, created_at, node_id) VALUES (?, ?, ?)
            ON CONFLICT(team_id) DO UPDATE SET node_id=excluded.node_id""",
            (team_id, now, node_id),
        )


def assign(team_id: str, node_id: str) -> None:
    """Remember which group a managed team serves: another group can later get the same readable ID.

    After a rename the settings went along with the team, so the former name's
    saved copy is dropped; a later group with that name must not receive it.
    """
    former = assigned(team_id)
    with local_users.connect() as db:
        if former and former != node_id and former not in settings.organization_hierarchy.nodes:
            db.execute("DELETE FROM organization_team_settings WHERE node_id=?", (former,))
        db.execute("UPDATE organization_owned_teams SET node_id=? WHERE team_id=? AND node_id IS NOT ?", (node_id, team_id, node_id))


def assigned(team_id: str) -> str | None:
    """The group a managed team was last prepared for; None for teams from earlier versions."""
    with local_users.connect() as db:
        row = db.execute("SELECT node_id FROM organization_owned_teams WHERE team_id=?", (team_id,)).fetchone()
    return row[0] if row else None


def settings_owner(team_id: str):
    """The configured group whose settings this team holds, if any."""
    tree, node_id = settings.organization_hierarchy, assigned(team_id)
    return tree.nodes.get(node_id) if node_id else tree.team_nodes.get(team_id)


def mark_managed(team_ids) -> None:
    """Remember teams that served as organization groups, including explicit
    ``litellmTeamId`` teams, so they are cleaned up once removed from the hierarchy."""
    now = datetime.now(timezone.utc).isoformat()
    with local_users.connect() as db:
        db.executemany("INSERT OR IGNORE INTO organization_owned_teams(team_id, created_at) VALUES (?, ?)", [(team, now) for team in team_ids])


def owned_teams() -> list[str]:
    with local_users.connect() as db:
        return [row[0] for row in db.execute("SELECT team_id FROM organization_owned_teams ORDER BY team_id")]


def is_owned(team_id: str) -> bool:
    with local_users.connect() as db:
        return db.execute("SELECT 1 FROM organization_owned_teams WHERE team_id=?", (team_id,)).fetchone() is not None


def issues() -> list[dict]:
    return list(_issues)


def external_team_ids() -> set[str]:
    """Teams referenced by configuration other than the organization hierarchy."""
    references: set[str] = set()
    for teams in settings.oidc_group_team_mapping.values():
        references.update([teams] if isinstance(teams, str) else teams)
    references.update((settings.sso_default_team_id, settings.key_team_id))
    return {team.strip() for team in references if team and team.strip()}  # Sign-in ignores surrounding spaces too.


def configured_team_ids() -> set[str]:
    """Teams configuration names by ID; cleanup never deletes them."""
    pinned = {node.member.litellmTeamId for node in settings.organization_hierarchy.nodes.values() if node.member.litellmTeamId}
    return pinned | external_team_ids()


def managed_team_ids() -> set[str]:
    """Teams LiteGate created, adopted by name or synchronized as groups: the only ones cleanup may change."""
    return set(owned_teams())


def _is_person(row, info: dict) -> bool:
    """False only for LiteLLM's built-in account as a team admin without a key in the team."""
    if not isinstance(row, dict) or row.get("user_id") != _BUILT_IN_ADMIN:
        return True
    roster, keys = (info.get("team_info") or {}).get("members_with_roles"), info.get("keys") or []
    roles = [item.get("role") for item in roster or [] if isinstance(item, dict) and item.get("user_id") == _BUILT_IN_ADMIN]
    return set(roles) != {"admin"} or any(not isinstance(key, dict) or key.get("user_id") == _BUILT_IN_ADMIN for key in keys)


def member_ids(info: dict) -> set[str]:
    """The team's roster. A limit record without a roster entry is left over from someone who already left."""
    team = info.get("team_info") if isinstance(info.get("team_info"), dict) else {}
    rows = team.get("members_with_roles") or []
    return {row["user_id"] for row in rows if isinstance(row, dict) and isinstance(row.get("user_id"), str) and _is_person(row, info)}


async def retirement_reason(team_id: str) -> str:
    return (await _inspect(team_id))[0]


async def missing(team_id: str) -> bool:
    """Only a successful answer proves a team does not exist."""
    try:
        return await litellm.get_team(team_id) is None
    except HTTPException:
        return False


async def _inspect(team_id: str) -> tuple[str, dict]:
    """Why a team must stay, or "empty", with the fresh read it is based on."""
    if team_id in configured_team_ids():
        return "configured_reference", {}
    try:
        info = await upstream.team_info(team_id)
    except HTTPException:
        info = None
    if await asyncio.to_thread(organization_store.team_referenced, team_id):
        return "local_identity_reference", info or {}
    if info is None:
        return "remote_check_unavailable", {}
    reason = _remote_reason(team_id, info)
    return (await _key_reason(team_id) if reason == "empty" else reason), info


async def _key_reason(team_id: str) -> str:
    """Team info omits expired keys and has no count, so the key list must confirm there are none."""
    try:
        listed = await upstream.request("GET", "/key/list", params={"team_id": team_id, "page": 1, "size": 1, "return_full_object": "true"})
    except HTTPException:
        return "remote_check_unavailable"
    keys, total = listed.get("keys"), listed.get("total_count")
    if isinstance(keys, list) and keys:
        return "keys_present"
    return "empty" if keys == [] and type(total) is int and total == 0 else "remote_check_incomplete"


def _remote_reason(team_id: str, info: dict) -> str:
    team = info.get("team_info")
    if not isinstance(team, dict) or team.get("team_id") != team_id:
        return "remote_check_incomplete"
    members, memberships, keys = team.get("members_with_roles"), info.get("team_memberships"), info.get("keys")
    if isinstance(members, list) and any(_is_person(row, info) for row in members):
        return "members_present"
    if isinstance(keys, list) and keys:
        return "keys_present"
    total = info.get("total_keys", 0)  # Not sent by every LiteLLM version.
    if not isinstance(members, list) or not isinstance(memberships, list) or keys != [] or type(total) is not int or total != 0:
        return "remote_check_incomplete"
    return "empty"


async def _leave(team_id: str, user_id: str, reason: str) -> bool:
    """Remove one person from a team, or say it must be tried again; one failure never stops the others.

    LiteLLM deletes a removed member's keys in that team, so their keys are read
    right before and must have moved.
    """
    try:
        if any(key.get("team_id") == team_id for key in await litellm.list_user_keys(user_id)):
            return False
        await litellm.remove_team_member(team_id, user_id)
    except HTTPException as exc:
        if "not found in team" in str(exc.detail):
            return True  # Someone else removed them first.
        _logger.warning("%s could not leave LiteLLM team %s yet: %s", user_id, team_id, exc.detail)
        return False
    await asyncio.to_thread(
        audit.record,
        actor_id="system:organization",
        actor_email="",
        action="organization.membership_removed",
        target=user_id,
        details={"team_id": team_id, "reason": reason},
    )
    return True


async def remove_stale_memberships(user_id: str, node) -> bool:
    """After a move, leave every managed team except the member's own; False when some must be tried again."""
    nodes = settings.organization_hierarchy.nodes.values()
    managed = {item.team_id for item in nodes} | await asyncio.to_thread(managed_team_ids)
    stale = managed - {node.team_id} - external_team_ids()
    try:
        joined = await litellm.list_user_team_ids(user_id)
    except HTTPException as exc:
        _logger.warning("LiteLLM teams of %s could not be read: %s", user_id, exc.detail)
        return False
    return all([await _leave(team_id, user_id, "moved") for team_id in joined if team_id in stale])


async def _release_moved_members(team_id: str, reason: str = "team_removed") -> None:
    """Remove members whose synchronized group now lives in another team.

    Nobody belongs in a parent group's team, so a synchronization error, such as an
    administrator's several keys, does not keep people there.
    """
    tree = settings.organization_hierarchy
    group = tree.team_nodes.get(team_id)
    parent = group is not None and group.id in tree.parent_ids
    try:
        info = await upstream.team_info(team_id)
    except HTTPException:
        return
    for user_id in sorted(member_ids(info)):
        identity = await asyncio.to_thread(organization_store.get, user_id)
        if identity and identity.get("team_id") and identity["team_id"] != team_id and (parent or not identity.get("sync_error")):
            await _leave(team_id, user_id, reason)


def _forget(team_id: str) -> None:
    with local_users.connect() as db:
        db.execute("DELETE FROM organization_owned_teams WHERE team_id=?", (team_id,))


async def _delete(team_id: str, reason: str) -> None:
    await litellm.delete_team(team_id)
    await asyncio.to_thread(_forget, team_id)
    await asyncio.to_thread(
        audit.record,
        actor_id="system:organization",
        actor_email="",
        action="organization.team_deleted",
        target=team_id,
        details={"reason": reason},
    )


async def empty_parent_teams() -> None:
    """Earlier versions also put people in every team above theirs; those that stay (litellmTeamId) lose them here."""
    from app.services import organization_sync

    tree, external = settings.organization_hierarchy, external_team_ids()
    for node in tree.nodes.values():
        if node.id in tree.parent_ids and node.member.litellmTeamId and node.team_id not in external:
            async with organization_sync.lock_for("team", node.team_id):
                await _release_moved_members(node.team_id, "own_team_only")


async def retire_removed_teams() -> list[dict]:
    """Delete managed teams that are empty and that no group needs.

    That covers teams of removed groups, a group's earlier team after its people
    moved, and the team of a configured group nobody is in, such as a parent. Members who already
    moved are removed first, and a team is deleted only when a fresh read shows
    no members and no keys. Anything else stays and is reported. Without any
    configured groups nothing is deleted, so an empty or unreadable hierarchy
    cannot remove every team.
    """
    global _issues
    from app.services import organization_teams

    await empty_parent_teams()
    configured = configured_team_ids()
    groups = {node.team_id: node for node in settings.organization_hierarchy.nodes.values()}
    used = await asyncio.to_thread(organization_teams.groups_in_use)
    candidates = [
        team_id
        for team_id in sorted(await asyncio.to_thread(managed_team_ids))
        if team_id not in configured and (team_id not in groups or groups[team_id].id not in used)
    ]
    semaphore = asyncio.Semaphore(5)

    async def one(team_id: str):
        async with semaphore:
            return await _retire(team_id, groups.get(team_id))

    outcomes = [item for item in await asyncio.gather(*(one(team_id) for team_id in candidates)) if item]
    # Forget teams that were reconfigured or removed so a recurrence is audited.
    for team_id in set(_reported) - {result["team_id"] for result, _ in outcomes if result["status"] != "deleted"}:
        del _reported[team_id]
    _issues = [issue for _, issue in outcomes if issue]
    return [result for result, _ in outcomes]


async def _retire(team_id: str, group) -> tuple[dict, dict | None] | None:
    """One candidate, under the lock a sign-in takes to create or use the same team."""
    from app.services import organization_sync, organization_teams

    tree = settings.organization_hierarchy
    async with organization_sync.lock_for("team", team_id):
        reason, info = await _inspect(team_id)
        if tree.levels and reason == "members_present":
            await _release_moved_members(team_id)
            reason, info = await _inspect(team_id)
        if not info and await missing(team_id):
            await asyncio.to_thread(_forget, team_id)  # Already deleted in LiteLLM.
            return None
        owner = tree.team_nodes.get(team_id)
        if tree.levels and reason == "empty":
            # A person is recorded before their team is used, so this sees a sign-in in progress.
            if group and group.id in await asyncio.to_thread(organization_teams.groups_in_use):
                return None
            try:
                holder = await asyncio.to_thread(settings_owner, team_id)
                if holder:
                    await asyncio.to_thread(organization_teams.keep_settings, holder, team_id, info)
                await _delete(team_id, "group_without_people" if group else "replaced_by_new_team" if owner else "removed_from_organization")
                return {"team_id": team_id, "status": "deleted"}, None
            except ValueError:
                reason = "settings_unreadable"
    result = {"team_id": team_id, "status": "review_required", "reason": reason}
    if _reported.get(team_id) != reason:
        _reported[team_id] = reason
        await asyncio.to_thread(
            audit.record,
            actor_id="system:organization",
            actor_email="",
            action="organization.retirement",
            target=team_id,
            outcome="success",
            details=result,
        )
    alias = (info.get("team_info") or {}).get("team_alias")
    people = sorted(member_ids(info)) if reason == "members_present" else []
    error = messages.team_kept(reason, people, configured=owner is not None)
    return result, {"team_id": team_id, "name": " / ".join(owner.path) if owner else alias or team_id, "error": error} if error else None
