"""Create each group's LiteLLM team and carry the group's settings onto it.

A group gets another team when an earlier version used a different ID for it,
when ``litellmTeamId`` is removed, or when its empty team was deleted and
someone joins again. Settings an administrator made in LiteLLM must survive all
three, so people are placed in a team only after its settings were copied, read
back and verified. The copy is recorded only then: an interrupted one restarts
from the source team, and later changes to the new team are never overwritten.
"""

import asyncio
import json
import logging
import re
from uuid import uuid4

from fastapi import HTTPException

from app.config import settings
from app.organization import MembershipConflict, OrganizationNode
from app.services import audit, litellm, local_users, organization_key_policy as key_policy, organization_messages as messages
from app.services import organization_client as upstream, organization_retirement as retirement, organization_store as store
from app.services import window_runtime as windows

_logger = logging.getLogger(__name__)

_FIELDS = {
    *key_policy._LIMITS,
    *key_policy._POLICIES,
    "access_group_ids",
    "default_team_member_models",
    "model_max_budget",
    "organization_id",
    "router_settings",
    "soft_budget",
}
# A setting added by a newer LiteLLM is copied too; if it cannot be, verification stops the move.
_RESTRICTIVE = re.compile(r"limit|guardrail|polic|permission|blocked|allowed|routes")
_SEPARATE = {"metadata", "model_aliases", "object_permission", "object_permission_id", "team_member_budget_table"}
_OWN_METADATA = {"litegate_creation", "team_member_budget_id"}
_PERMISSION_LINKS = {"object_permission_id", "teams", "verification_tokens", "organizations", "users", "end_users", "projects", "agents_table"}
_MEMBER_LIMITS = ("tpm_limit", "rpm_limit", "allowed_models")
# Groups whose team cannot be prepared, with the reason shown to administrators.
_issues: dict[str, str] = {}


def create_table(db) -> None:
    db.execute(
        """CREATE TABLE organization_team_settings (
            node_id TEXT PRIMARY KEY, team_id TEXT NOT NULL, settings_json TEXT NOT NULL,
            sources_json TEXT NOT NULL, applied INTEGER NOT NULL)"""
    )


def load(node_id: str) -> dict | None:
    """Settings last read for a group, the teams they came from, and whether its team has them."""
    with local_users.connect() as db:
        row = db.execute("SELECT * FROM organization_team_settings WHERE node_id=?", (node_id,)).fetchone()
    if row is None:
        return None
    return {
        "team_id": row["team_id"],
        "settings": json.loads(row["settings_json"]),
        "sources": json.loads(row["sources_json"]),
        "applied": bool(row["applied"]),
    }


def _save(node_id: str, team_id: str, values: dict, sources: list[str], *, applied: bool) -> None:
    with local_users.connect() as db:
        db.execute(
            "INSERT OR REPLACE INTO organization_team_settings VALUES (?, ?, ?, ?, ?)",
            (node_id, team_id, json.dumps(values), json.dumps(sorted(set(sources))), int(applied)),
        )


def _discard(node_id: str) -> None:
    with local_users.connect() as db:
        db.execute("DELETE FROM organization_team_settings WHERE node_id=?", (node_id,))


def issues() -> list[dict]:
    nodes = settings.organization_hierarchy.nodes
    return [
        {"team_id": nodes[node_id].team_id, "name": " / ".join(nodes[node_id].path), "error": error}
        for node_id, error in sorted(_issues.items())
        if node_id in nodes
    ]


def _blocked(node: OrganizationNode, reason: str) -> HTTPException:
    """Administrators see the reason; members only learn that their move waits."""
    if _issues.get(node.id) != reason:
        _logger.warning("LiteLLM team %s is not ready: %s", node.team_id, reason)
    _issues[node.id] = reason
    return HTTPException(status_code=409, detail=messages.TEAM_NOT_READY)


def groups_in_use(identities: list[dict] | None = None, skip=frozenset()) -> set[str]:
    """Groups a known person belongs to; the groups above them have no people."""
    tree, result = settings.organization_hierarchy, set()
    for identity in store.list_identities() if identities is None else identities:
        if identity["user_id"] in skip:
            continue
        try:
            node = tree.resolve(identity["user_id"], identity["groups"], email=identity["email"], source=identity["auth_source"])
        except MembershipConflict:
            continue
        if node is not None:
            result.add(node.id)
    return result


def _set(value) -> bool:
    """Zero is a real limit; LiteLLM's empty values mean the setting is not used."""
    return value is not None and value is not False and value not in ("", [], {})


def _filled(values: dict) -> dict:
    return {
        key: sorted(value) if isinstance(value, list) and all(isinstance(item, str) for item in value) else value
        for key, value in values.items()
        if _set(value)
    }


def _linked(team: dict, link: str, record: str) -> dict:
    value = team.get(record)
    if value is None and team.get(link):
        raise ValueError(f"LiteLLM did not return the team's {record}")
    if value is not None and not isinstance(value, dict):
        raise ValueError(f"LiteLLM returned an invalid {record}")
    return value or {}


def read_settings(info: dict, team_id: str) -> dict:
    """The team's own LiteLLM settings as team create/update fields, without LiteGate's budgets."""
    team = info.get("team_info")
    if not isinstance(team, dict) or team.get("team_id") != team_id:
        raise ValueError("LiteLLM did not return the team's settings")
    metadata = _linked(team, "", "metadata")
    values = {key: value for key, value in team.items() if key not in _SEPARATE and (key in _FIELDS or _RESTRICTIVE.search(key))}
    aliases = _linked(team, "model_id", "litellm_model_table").get("model_aliases") or team.get("model_aliases")
    values["model_aliases"] = json.loads(aliases) if isinstance(aliases, str) else aliases
    permission = _linked(team, "object_permission_id", "object_permission")
    values["object_permission"] = _filled({key: value for key, value in permission.items() if key not in _PERMISSION_LINKS})
    values["metadata"] = {key: value for key, value in metadata.items() if key not in _OWN_METADATA and value is not None}
    defaults = _linked({**team, "default": metadata.get("team_member_budget_id")}, "default", "team_member_budget_table")
    unsupported = sorted(
        key for key in key_policy._LIMITS + key_policy._POLICIES if key not in ("rpm_limit", "tpm_limit") and _set(defaults.get(key))
    )
    if unsupported:
        raise ValueError(f"its default member limits ({', '.join(unsupported)}) cannot be copied")
    if isinstance(team.get("budget_limits"), list):  # Windows without LiteLLM's own reset times and spend.
        values["budget_limits"] = [{key: item[key] for key in ("budget_duration", "max_budget") if key in item} for item in windows.unscheduled(team)]
    values.update({f"team_member_{key}": defaults.get(key) for key in ("rpm_limit", "tpm_limit")})
    return _filled(values)


def _has(wanted: dict, info: dict, team_id: str) -> bool:
    actual = read_settings(info, team_id)
    for key, value in wanted.items():
        current = actual.get(key)
        if key in ("metadata", "object_permission"):
            if any((current or {}).get(name) != item for name, item in value.items()):
                return False
        elif current != value:
            return False
    return True


def _occupied(info: dict) -> bool:
    return bool(retirement.member_ids(info) or info.get("keys") or info.get("total_keys"))


async def _source(node: OrganizationNode, existing: bool, saved: dict | None) -> tuple[dict, list[str]]:
    """Settings the group's team must have, read live from earlier teams that still exist."""
    tree = settings.organization_hierarchy
    candidates = dict.fromkeys(tree.earlier_team_ids(node))
    for team_id in await asyncio.to_thread(store.earlier_teams, node.id, node.team_id):
        serves = await asyncio.to_thread(retirement.assigned, team_id) or tree.team_nodes.get(team_id, node).id
        if serves == node.id and await asyncio.to_thread(retirement.is_owned, team_id):
            candidates[team_id] = None  # Its litellmTeamId was removed.
    copied = saved["sources"] if saved else []  # Later settings of this group's own team replaced these.
    found = {team: await upstream.team_info(team) for team in candidates if team not in copied and await litellm.get_team(team) is not None}
    if found:
        await asyncio.to_thread(retirement.mark_managed, list(found))
        used = {team_id: info for team_id, info in found.items() if _occupied(info)} or found
        try:
            policies = [read_settings(info, team_id) for team_id, info in used.items()]
        except ValueError as exc:
            raise _blocked(node, messages.copy_failed(", ".join(used), node.team_id, str(exc))) from exc
        if any(policy != policies[0] for policy in policies):
            raise _blocked(node, messages.copy_failed(", ".join(used), node.team_id, "these teams have different settings"))
        return policies[0], list(found)
    if saved and not (existing and saved["team_id"] == node.team_id):
        return saved["settings"], []
    return {}, []


def _metadata(info: dict) -> dict:
    team = info.get("team_info")
    return (team.get("metadata") if isinstance(team, dict) else None) or {}


async def _usable(node: OrganizationNode, create: bool) -> bool:
    """Whether the existing team with this group's ID is the group's own.

    A renamed or replaced group can get the ID of another group's team. After a
    rename the team holds only this group's people and stays. An empty one is
    replaced, so the other group's settings do not apply here. Anything else is
    left alone and reported.
    """
    team_id = node.team_id
    owned = await asyncio.to_thread(retirement.is_owned, team_id)
    serves = await asyncio.to_thread(retirement.assigned, team_id)
    if serves == node.id:
        return True
    info = await upstream.team_info(team_id)
    if not owned:
        if "litegate_creation" not in _metadata(info):
            raise _blocked(node, messages.TEAM_ID_TAKEN)
        await asyncio.to_thread(retirement.mark_created, team_id, node.id)
        return True
    known = {identity["user_id"]: identity for identity in await asyncio.to_thread(store.list_identities)}
    people = retirement.member_ids(info) | {user_id for user_id, identity in known.items() if identity["team_id"] == team_id}
    others = sorted(user_id for user_id in people if user_id not in known or node.id not in groups_in_use([known[user_id]]))
    if people and not others:
        await asyncio.to_thread(retirement.assign, team_id, node.id)
        await asyncio.to_thread(
            audit.record,
            actor_id="system:organization",
            actor_email="",
            action="organization.team_reassigned",
            target=team_id,
            details={"path": list(node.path), "people": len(people)},
        )
        return True
    if not create:
        return False  # Cleanup deletes or reports it.
    if serves and not people:
        reason, info = await retirement._inspect(team_id)
        if reason == "empty":
            try:
                holder = await asyncio.to_thread(retirement.settings_owner, team_id)
                if holder:
                    await asyncio.to_thread(keep_settings, holder, team_id, info)
            except ValueError as exc:
                raise _blocked(node, messages.team_of_another_group([])) from exc
            await retirement._delete(team_id, "replaced_by_new_team")
            return False
    raise _blocked(node, messages.team_of_another_group(others))


async def prepare(node: OrganizationNode, *, create: bool = True, listed: bool = False) -> dict | None:
    """The group's team with its settings verified; None when it is missing and not needed yet."""
    # A pinned team is the administrator's: only an unpinned one receives settings.
    pinned = bool(node.member.litellmTeamId)
    existing = (listed or await litellm.get_team(node.team_id) is not None) and (pinned or await _usable(node, create))
    if not existing and not create:
        _issues.pop(node.id, None)
        return None
    if pinned:  # Removing litellmTeamId later must copy that team's settings, not older ones.
        await asyncio.to_thread(_discard, node.id)
        await asyncio.to_thread(retirement.assign, node.team_id, node.id)
    saved = None if pinned else await asyncio.to_thread(load, node.id)
    pending = not pinned and not (existing and saved and saved["applied"])
    wanted, sources = await _source(node, existing, saved) if pending else ({}, [])
    origin = ", ".join(sources) or node.team_id
    try:
        if not existing:
            await _create(node, wanted)
        info = await upstream.team_info(node.team_id)
        if wanted and not _has(wanted, info, node.team_id):
            await litellm.update_team(node.team_id, {**wanted, "metadata": {**_metadata(info), **wanted.get("metadata", {})}})
            info = await upstream.team_info(node.team_id)
            if not _has(wanted, info, node.team_id):
                raise ValueError("LiteLLM did not keep every setting")
    except (HTTPException, ValueError) as exc:
        if not wanted:
            raise
        raise _blocked(node, messages.copy_failed(origin, node.team_id, str(getattr(exc, "detail", exc)))) from exc
    if pending:
        await asyncio.to_thread(_save, node.id, node.team_id, wanted, [*(saved or {}).get("sources", []), *sources], applied=True)
    if sources:
        await asyncio.to_thread(
            audit.record,
            actor_id="system:organization",
            actor_email="",
            action="organization.team_replaced",
            target=node.team_id,
            details={"path": list(node.path), "from_teams": sources, "settings_copied": sorted(wanted)},
        )
    _issues.pop(node.id, None)
    return info


async def _create(node: OrganizationNode, wanted: dict) -> None:
    marker = uuid4().hex
    created = await litellm.create_team(
        {
            **wanted,
            "team_id": node.team_id,
            "team_alias": node.member.name,
            "metadata": {**wanted.get("metadata", {}), "litegate_creation": marker},
            "max_budget": None,
            "budget_duration": node.duration,
        }
    )
    if (
        isinstance(created, dict)
        and created.get("team_id") == node.team_id
        and isinstance(created.get("metadata"), dict)
        and created["metadata"].get("litegate_creation") == marker
    ):
        await asyncio.to_thread(retirement.mark_created, node.team_id, node.id)


def keep_settings(node: OrganizationNode, team_id: str, info: dict) -> None:
    """Before an empty team is deleted, keep its settings for when someone joins again."""
    saved = load(node.id)
    sources = saved["sources"] if saved else []
    if node.member.litellmTeamId or team_id in sources and team_id != node.team_id:
        return
    values = read_settings(info, team_id)
    if saved and team_id not in (node.team_id, saved["team_id"]):
        if values != saved["settings"]:
            raise ValueError("another team of this group has different settings")
        return
    _save(node.id, team_id, values, sources, applied=False)


def copied_from(node: OrganizationNode, team_id: str) -> bool:
    """Whether ``team_id`` was this group's earlier team; fails unless its settings were copied."""
    if node.member.litellmTeamId:
        return False
    saved = load(node.id)
    if saved and saved["applied"] and team_id in saved["sources"]:
        return True
    group = settings.organization_hierarchy.team_nodes.get(team_id)
    if group is None or group.id != node.id:
        return False
    _discard(node.id)  # Found late: copy again before anyone moves.
    raise _blocked(node, messages.copy_failed(team_id, node.team_id, "its settings were not copied yet"))


async def carry_member_limits(node: OrganizationNode, user_id: str, team_ids: set[str]) -> None:
    """Give a person their own limits from the group's earlier team before anything moves."""
    for team_id in sorted(team_ids - {node.team_id}):
        if not await asyncio.to_thread(copied_from, node, team_id):
            continue
        info = await upstream.team_info(team_id)
        member = upstream.membership(info, user_id)
        if member is None:
            continue
        upstream.member_budget(info, user_id)  # Reject unhydrated linked policy records.
        budget = member.get("litellm_budget_table") or {}
        unsupported = sorted(
            {
                key
                for key in key_policy._LIMITS + key_policy._POLICIES
                for record in (member, budget)
                if key not in _MEMBER_LIMITS and _set(record.get(key))
            }
        )
        if unsupported:
            raise _blocked(
                node, messages.copy_failed(team_id, node.team_id, f"{user_id} has member limits that cannot be copied: {', '.join(unsupported)}")
            )
        limits = _filled({key: budget.get(key) for key in _MEMBER_LIMITS})
        if not limits:
            continue

        def has(current: dict) -> bool:
            record = (upstream.membership(current, user_id) or {}).get("litellm_budget_table") or {}
            actual = _filled(record)
            return all(actual.get(key) == value for key, value in limits.items())

        current = await upstream.team_info(node.team_id)
        if upstream.membership(current, user_id) is None:
            await litellm.add_team_member(node.team_id, user_id)
            current = await upstream.team_info(node.team_id)
        if not has(current):
            payload = {"team_id": node.team_id, "user_id": user_id, "max_budget_in_team": None, **limits}
            await upstream.request("POST", "/team/member_update", payload=payload)
            if not has(await upstream.team_info(node.team_id)):
                raise _blocked(node, messages.copy_failed(team_id, node.team_id, f"the member limits of {user_id} were not kept"))
