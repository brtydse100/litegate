"""Each budget window's team cap split among the team's members (nightly).

The split is edited from a level above the team: LiteGate administrators edit
every team, and organization team owners edit the teams in their scope (their
group and all sub-teams) that they are not members of. Owners and LiteLLM team
admins who belong to a team see its split read-only.
"""

from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field

from app.config import settings
from app.routers.api_actor import ApiActor, get_api_actor, record_audit
from app.services import litellm, organization_access, organization_client as upstream, team_budget_window_sync
from app.services import team_window_split as split_state
from app.services.team_budget_windows import caps, clock, metadata, overrides, team_lock

router = APIRouter(prefix="/v1", tags=["api-v1"])
TeamId = Annotated[str, Path(min_length=1, max_length=128)]


class SplitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["percent", "dollars"]
    default: dict[str, float] = Field(default_factory=dict, max_length=1000)
    windows: dict[str, dict[str, float]] = Field(default_factory=dict, max_length=24)


def _windows_on() -> None:
    if settings.team_budget_windows is None:
        raise HTTPException(status_code=404, detail="Scheduled budget windows are not configured")


def _members(full: dict) -> list[dict]:
    roster = (full.get("team_info") or {}).get("members_with_roles")
    roster = roster if isinstance(roster, list) else []
    return [member for member in roster if isinstance(member, dict) and isinstance(member.get("user_id"), str)]


def _leads(full: dict, user_id: str) -> bool:
    return any(member["user_id"] == user_id and member.get("role") == "admin" for member in _members(full))


async def owned(actor: ApiActor) -> set[str]:
    """LiteLLM team IDs of the organization groups a team owner manages."""
    if actor.is_admin or not settings.organization_hierarchy.levels:
        return set()
    try:
        scope = await organization_access.resolve_scope(actor)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        return set()
    return {node.team_id for node in settings.organization_hierarchy.nodes.values() if scope.allows(node)}


async def _team(team_id: str, actor: ApiActor) -> tuple[dict, dict, bool]:
    """The team's full ``/team/info``, its record and whether the actor may edit its split."""
    _windows_on()
    if actor.proof_key and not actor.is_admin:
        raise HTTPException(status_code=403, detail="Sign in to the portal to manage your team's budget split")
    full = await upstream.team_info(team_id)
    info = full.get("team_info")
    if not isinstance(info, dict):
        raise HTTPException(status_code=404, detail="Team not found")
    user = actor.user.user_id
    member = user in split_state.roster(full)
    manages = team_id in await owned(actor)
    if not actor.is_admin and not manages and not _leads(full, user):
        raise HTTPException(status_code=403, detail="Team admin access required")
    # Nobody but an administrator edits a team they belong to.
    return full, {**info, "team_id": team_id}, actor.is_admin or (manages and not member)


def _view(full: dict, team: dict, can_edit: bool, actor: ApiActor) -> dict:
    config = settings.team_budget_windows
    saved = split_state.split(team)
    limits = caps(overrides(team), team["team_id"])
    members = split_state.roster(full)
    open_now = config.occurrence(clock())
    return {
        "team_id": team["team_id"],
        "team_alias": team.get("team_alias"),
        "split": saved,
        "members": [
            {"user_id": member["user_id"], "email": member.get("user_email") or "", "role": member.get("role") or "user"}
            for member in sorted(_members(full), key=lambda member: member["user_id"])
        ],
        "windows": [{**window, "cap": limits[window["id"]]} for window in config.public(caps=False)["windows"]],
        "allowances": split_state.allowances(saved, limits, members),
        "open_window": open_now[0].id if open_now else None,
        "actor_user_id": actor.user.user_id,
        "can_edit": can_edit,
    }


async def _save(team_id: str, actor: ApiActor, change, action: str) -> dict:
    """Validate and store a split under the team's lock, then apply it to the open window."""
    async with team_lock(team_id):
        full, team, can_edit = await _team(team_id, actor)
        if not can_edit:
            raise HTTPException(
                status_code=403, detail="You can't change the split of a team you belong to; a parent team owner or administrator can"
            )
        before = split_state.split(team)
        after = change(before)
        members = split_state.roster(full)
        strangers = sorted({user for values in (after["default"], *after["windows"].values()) for user in values} - set(members))
        if strangers:
            raise HTTPException(status_code=422, detail=f"Not members of this team: {', '.join(strangers)}")
        await litellm.update_team(team_id, {"metadata": {**metadata(team), split_state.SPLIT: after}})
        split_state.remember(team_id, after)
    # Move the members' limits for the open window now rather than at the next edge.
    try:
        await team_budget_window_sync._apply_team(team_id, clock())
    except HTTPException as exc:
        team_budget_window_sync._logger.warning("Window split for team %s saved; limits retry next minute: %s", team_id, exc.detail)
    await record_audit(actor, action, team_id, details={"mode": after["mode"], "windows": sorted(after["windows"])})
    return _view(*await _team(team_id, actor), actor=actor)


@router.get("/teams/{team_id}/window-split")
async def get_split(team_id: TeamId, actor: Annotated[ApiActor, Depends(get_api_actor)]):
    return _view(*await _team(team_id, actor), actor=actor)


@router.put("/teams/{team_id}/window-split")
async def put_split(team_id: TeamId, body: SplitRequest, actor: Annotated[ApiActor, Depends(get_api_actor)]):
    after = split_state.validate(body.model_dump())
    return await _save(team_id, actor, lambda before: after, "team.window_split_updated")


@router.post("/teams/{team_id}/window-split/reset")
async def reset_split(team_id: TeamId, actor: Annotated[ApiActor, Depends(get_api_actor)]):
    """Everyone back to an equal share of every window."""

    def equal(before: Optional[dict]) -> dict:
        return {"mode": before["mode"] if before else "percent", "default": {}, "windows": {}}

    return await _save(team_id, actor, equal, "team.window_split_reset")
