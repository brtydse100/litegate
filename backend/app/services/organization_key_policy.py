"""Verified lowest-team key allowances, key moves between teams; budgeted ancestors also cap keys."""

import asyncio
from dataclasses import replace

from fastapi import HTTPException

from app.config import settings
from app.organization import OrganizationNode, MembershipConflict
from app.services import audit, budget_enforcement, litellm, organization_client as upstream, organization_store as store
from app.services import organization_messages as messages, person_keys, window_runtime as windows


def key_policy(node: OrganizationNode) -> dict:
    return {"team_id": node.team_id, "max_budget": node.per_user, "budget_duration": node.duration}


def matches(key: dict, node: OrganizationNode) -> bool:
    return all(field in key and key[field] == value for field, value in key_policy(node).items())


def beside(node: OrganizationNode, extras) -> OrganizationNode:
    """The policy of the working key of a person who also has blocked extras."""
    return replace(node, per_user=person_keys.remaining(node.per_user, extras)) if extras else node


def protected(key: dict, node: OrganizationNode) -> bool:
    """The key resets with its owner's budget and can never exceed that budget."""
    cap = key.get("max_budget")
    return key.get("budget_duration") == node.duration and (node.per_user is None or (cap is not None and cap <= node.per_user))


async def apply_keys(node: OrganizationNode, keys: list[dict], moves: list[dict]) -> None:
    """Give the working key the person's allowance, and cap blocked extras beside it."""
    primary, extras = person_keys.split(keys)
    for key in primary:
        await apply_key(beside(node, extras), key)
    for key in extras:
        # An extra whose team is not managed stays there unless the move was planned.
        target = node if any(move["key"] is key for move in moves) else replace(node, team_id=key.get("team_id"))
        if key.get("team_id") != target.team_id or not protected(key, target):
            await apply_key(target, key)


_LIMITS = ("rpm_limit", "tpm_limit", "max_parallel_requests")
_POLICIES = (
    "models",
    "allowed_models",
    "model_rpm_limit",
    "model_tpm_limit",
    "model_aliases",
    "guardrails",
    "permissions",
    "object_permission",
    "object_permission_id",
    "mcp_rpm_limit",
    "tag_rpm_limit",
    "mcp_servers",
    "mcp_access_groups",
    "policies",
    "prompts",
    "allowed_routes",
    "enforced_params",
    "aliases",
    "config",
)


def _restrictions(info: dict, user_id: str) -> list[str]:
    """Native team and member controls that a key stops inheriting when it leaves the team."""
    team = info.get("team_info")
    if not isinstance(team, dict):
        raise HTTPException(status_code=502, detail="Could not verify the source team's restrictions")
    member = upstream.membership(info, user_id)
    roster = team.get("members_with_roles")
    if not isinstance(roster, list) or not isinstance(info.get("team_memberships"), list):
        raise HTTPException(status_code=502, detail="Could not verify the source team member's restrictions")
    roster_member = next((item for item in roster if item.get("user_id") == user_id), None)
    if member is not None or roster_member is not None:
        upstream.member_budget(info, user_id)  # Reject unhydrated linked policy records.
    upstream.default_member_budget(info)  # Verify linked default policies before inspecting rate/model controls.
    records = [
        team,
        team.get("team_member_budget_table") or {},
        member or {},
        roster_member or {},
        (member or {}).get("litellm_budget_table") or {},
    ]
    for record in list(records):
        metadata = record.get("metadata")
        if metadata is not None:
            if not isinstance(metadata, dict):
                raise HTTPException(status_code=502, detail="Could not verify source team policy metadata")
            records.append(metadata)
    found = {"blocked"} if any(record.get("blocked") for record in records) else set()
    found.update(field for field in _LIMITS for record in records if record.get(field) is not None)
    found.update(field for field in _POLICIES for record in records if record.get(field))
    return sorted(found)


async def guard_ancestor_restrictions(node: OrganizationNode, user_id: str, keys: list[dict]) -> list[dict]:
    """Plan moving keys into the member's team.

    A key leaving a team LiteGate manages simply takes the new team's settings;
    the returned plan lets ``record_moves`` audit what stopped applying. A team
    LiteGate does not manage keeps its native controls until an administrator
    reviews them, so its restrictions block the move with the exact settings;
    a blocked extra key there simply stays where it is.
    """
    from app.services import organization_retirement, organization_teams

    sources = sorted({key["team_id"] for key in keys if key.get("team_id") and key["team_id"] != node.team_id})
    managed = set(settings.organization_hierarchy.team_nodes)
    managed |= await asyncio.to_thread(organization_retirement.managed_team_ids) if sources else set()
    working = {key.get("team_id") for key in person_keys.split(keys)[0]}
    dropped: dict[str, list[str]] = {}
    staying: set[str] = set()
    for team_id in sources:
        if await asyncio.to_thread(organization_teams.copied_from, node, team_id):
            continue  # The same group's earlier team: every setting was already copied.
        info = await upstream.team_info(team_id)
        dropped[team_id] = _restrictions(info, user_id)
        if dropped[team_id] and team_id not in managed and team_id not in working:
            staying.add(team_id)
        elif dropped[team_id] and team_id not in managed:
            alias = (info.get("team_info") or {}).get("team_alias")
            label = f'"{alias}" ({team_id})' if isinstance(alias, str) and alias and alias != team_id else team_id
            raise HTTPException(status_code=409, detail=messages.move_blocked(label, dropped[team_id], node.path))
    return [
        {"key": key, "from_team": key.get("team_id"), "dropped": dropped.get(key.get("team_id") or "", [])}
        for key in keys
        if key.get("team_id") != node.team_id and key.get("team_id") not in staying
    ]


async def record_moves(user_id: str, node: OrganizationNode, moves: list[dict]) -> None:
    """Audit each key that moved to the member's team; never records key secrets."""
    for move in moves:
        await asyncio.to_thread(
            audit.record,
            actor_id="system:organization",
            actor_email="",
            action="organization.key_moved",
            target=user_id,
            details={
                "key_alias": move["key"].get("key_alias"),
                "from_team": move["from_team"],
                "to_team": node.team_id,
                "path": list(node.path),
                "settings_no_longer_applied": move["dropped"],
            },
        )


async def apply_key(node: OrganizationNode, key: dict) -> None:
    identifier = key.get("token") or key.get("api_key") or key.get("key")
    if not identifier:
        raise HTTPException(status_code=502, detail="Cannot synchronize a managed key without its identifier")
    changes = {field: value for field, value in key_policy(node).items() if field not in key or key[field] != value}
    if changes:
        await litellm.update_key(identifier, changes)
        verified = await litellm.get_key_info(identifier)
        if not verified or not matches(verified, node):
            raise HTTPException(status_code=502, detail="Could not verify the managed key's budget policy")
        # Keep the pass's cached copy current for later checks in this pass.
        key.update(changes)


def team_changes(node: OrganizationNode, info: dict) -> dict:
    """What still has to change in a managed team's own budget settings."""
    team = info.get("team_info")
    if not isinstance(team, dict) or "max_budget" not in team:
        raise HTTPException(status_code=502, detail="Could not verify the managed team's policy")
    changes = {field: value for field, value in {"max_budget": None, "budget_duration": node.duration}.items() if team.get(field) != value}
    if upstream.default_member_budget(info) is not None:
        changes["team_member_budget"] = None
    return {**changes, **windows.team_changes(node, team)}


def finished(node: OrganizationNode, info: dict) -> bool:
    """Whether this record proves that ``finish_team`` has nothing to do."""
    try:
        return not team_changes(node, info)
    except HTTPException:
        return False


async def finish_team(node: OrganizationNode) -> dict:
    """Clear old native shared caps only after every affected key is protected."""
    info = await upstream.team_info(node.team_id)
    changes = team_changes(node, info)
    if not changes:
        return info
    if info["team_info"]["max_budget"] is not None or "team_member_budget" in changes:
        for page in range(1, 51):
            result = await litellm.list_keys(page=page, size=100, team_id=node.team_id)
            for key in result["keys"]:
                owner = key.get("user_id") or ""
                identity = await asyncio.to_thread(store.get, owner)
                if identity and identity["auth_source"] == "configured_email" and identity.get("sync_error"):
                    raise HTTPException(status_code=409, detail="Revalidate configured email assignments before removing shared caps")
                try:
                    assigned = settings.organization_hierarchy.resolve(
                        owner,
                        identity["groups"] if identity else [],
                        email=identity["email"] if identity else "",
                        source=identity["auth_source"] if identity else "",
                    )
                except MembershipConflict as exc:
                    raise HTTPException(status_code=409, detail="Resolve conflicting team memberships before removing a shared cap") from exc
                # Compare against the enforced share, not the raw perUser.
                assigned = budget_enforcement.allowance(assigned, owner) if assigned else assigned
                if not assigned or assigned.team_id != node.team_id or not protected(key, assigned):
                    raise HTTPException(status_code=409, detail="Protect or migrate every key in this team before removing its old shared budget")
            if result.get("total_pages", 1) <= page:
                break
        else:
            raise HTTPException(status_code=422, detail="Team policy migration supports at most 5000 keys")
    if "budget_limits" in changes:
        await windows.mark_applied()
    await litellm.update_team(node.team_id, changes)
    verified = await upstream.team_info(node.team_id)
    actual = verified.get("team_info")
    if isinstance(actual, dict) and windows.team_changes(node, actual):
        windows.recheck()
        raise HTTPException(status_code=502, detail="LiteLLM did not keep the managed team's window budgets")
    if (
        not isinstance(actual, dict)
        or actual.get("max_budget") is not None
        or actual.get("budget_duration") != node.duration
        or upstream.default_member_budget(verified) is not None
    ):
        raise HTTPException(status_code=502, detail="LiteLLM did not remove the managed team's old shared budget")
    return verified


async def normalize_individual_caps(node: OrganizationNode, user_id: str, keys: list[dict] | None = None, *, extras=None) -> None:
    """Do not remove a user's ceiling while another credential is unprotected.

    A replacement names its ``extras``: the key it replaces may itself be blocked,
    but its spend moves to the new key instead of lowering that key's cap.
    """
    keys = await litellm.list_user_keys(user_id) if keys is None else keys
    if extras is None:
        primary, extras = person_keys.split(keys)
    else:
        known = {key.get("token") for key in extras}
        primary = [key for key in keys if key.get("token") not in known]
    allowed = beside(node, extras)
    if not keys or any(not matches(key, allowed) for key in primary) or any(not protected(key, node) for key in extras):
        raise HTTPException(status_code=409, detail="Verify all of this user's key allowances before removing individual user budgets")
    info = await finish_team(node)
    await upstream.sync_member(node, user_id, info)
    user = await litellm.get_user(user_id)
    record = user.get("user_info", user) if isinstance(user, dict) else None
    if not isinstance(record, dict) or "max_budget" not in record:
        raise HTTPException(status_code=502, detail="Could not verify the personal user budget")
    if record["max_budget"] is not None:
        await upstream.request("POST", "/user/update", payload={"user_id": user_id, "max_budget": None})
        user = await litellm.get_user(user_id)
        record = user.get("user_info", user) if isinstance(user, dict) else None
        if not isinstance(record, dict) or "max_budget" not in record or record["max_budget"] is not None:
            raise HTTPException(status_code=502, detail="LiteLLM did not remove the separate personal user budget")
