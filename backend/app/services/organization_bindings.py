"""Recognize teams LiteLLM already has: ones earlier versions used, and same-named ones that are not LiteGate's.

Version 2.23 adopted an existing LiteLLM team by name. LiteGate no longer does;
the stored adoptions only tell the team-ID migration where a group's people,
keys and settings are.
"""

import asyncio

from fastapi import HTTPException

from app.config import settings
from app.services import audit, litellm_snapshot, local_users, organization_limits, organization_messages as messages
from app.services import organization_retirement, organization_teams

# Unmanaged teams named like a group: team ID -> issue shown to administrators.
_same_named: dict[str, dict] = {}


def rows() -> dict[str, str]:
    with local_users.connect() as db:
        return {row["node_id"]: row["team_id"] for row in db.execute("SELECT node_id, team_id FROM organization_team_bindings")}


def load() -> None:
    """Recognize earlier adoptions at startup, before any synchronization."""
    if settings.organization_hierarchy.levels:
        settings.organization_hierarchy = organization_limits.base().bound(rows())
        organization_limits.apply()


def issues() -> list[dict]:
    """Every LiteLLM team an administrator must look at; never show these to owners."""
    same_named = [_same_named[team_id] for team_id in sorted(_same_named)]
    return [*organization_teams.issues(), *organization_retirement.issues(), *same_named]


async def inspect() -> dict[str, dict]:
    """Claim teams older versions derived from a group's path; report unmanaged same-named teams.

    Returns the teams LiteLLM listed, empty when the listing failed.
    """
    try:
        teams = await litellm_snapshot.load_teams()
    except (HTTPException, TypeError, ValueError):
        return {}  # Each group still checks its own teams before anyone moves.
    tree = settings.organization_hierarchy
    derived = {f"litegate-org-{node_id}" for node_id in tree.nodes}
    await asyncio.to_thread(organization_retirement.mark_managed, sorted(derived & teams.keys()))
    known = await asyncio.to_thread(organization_retirement.managed_team_ids)
    known |= tree.team_nodes.keys() | organization_retirement.external_team_ids()
    groups: dict[str, list] = {}
    for node in tree.nodes.values():
        if not node.member.litellmTeamId:
            groups.setdefault(node.member.name, []).append(node)
    found = {}
    for team_id, team in teams.items():
        metadata = team.get("metadata")
        if team_id in known or (isinstance(metadata, dict) and "litegate_creation" in metadata):
            continue
        nodes = groups.get(team.get("team_alias")) if isinstance(team.get("team_alias"), str) else None
        if nodes:
            found[team_id] = {"team_id": team_id, "name": team["team_alias"], "error": messages.same_named([node.path for node in nodes])}
    for team_id in sorted(found.keys() - _same_named.keys()):
        await asyncio.to_thread(
            audit.record,
            actor_id="system:organization",
            actor_email="",
            action="organization.same_named_team",
            target=team_id,
            details={"team_alias": found[team_id]["name"]},
        )
    _same_named.clear()
    _same_named.update(found)
    return teams
