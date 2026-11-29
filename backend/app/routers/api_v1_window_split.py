"""Team leaders split each budget window among their team's members (nightly).

Leaders are LiteLLM team admins of a team and organization team owners for
every team in their scope (their group and all sub-teams); LiteGate
administrators manage every team.
"""

import asyncio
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


async def owned(actor: ApiActor) -> dict[str, list[str]]:
    """Organization teams a team owner manages, by LiteLLM team ID, with their paths."""
    if actor.is_admin or not settings.organization_hierarchy.levels:
        return {}
    try:
        scope = await organization_access.resolve_scope(actor)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        return {}
    return {node.team_id: scope.path(node) for node in settings.organization_hierarchy.nodes.values() if scope.allows(node)}


async def _team(team_id: str, actor: ApiActor) -> tuple[dict, dict]:
    """The team's full ``/team/info`` and record, for the people who may split it."""
    _windows_on()
    if actor.proof_key and not actor.is_admin:
        raise HTTPException(status_code=403, detail="Sign in to the portal to manage your team's budget split")
    full = await upstream.team_info(team_id)
    info = full.get("team_info")
    if not isinstance(info, dict):
        raise HTTPException(status_code=404, detail="Team not found")
    if not actor.is_admin and not _leads(full, actor.user.user_id) and team_id not in await owned(actor):
        raise HTTPException(status_code=403, detail="Team admin access required")
    return full, {**info, "team_id": team_id}


def _view(full: dict, team: dict, actor: ApiActor) -> dict:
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
        "can_edit_own": actor.is_admin,
    }


async def _save(team_id: str, actor: ApiActor, change, action: str) -> dict:
    """Validate and store a split under the team's lock, then apply it to the open window."""
    async with team_lock(team_id):
        full, team = await _team(team_id, actor)
        before = split_state.split(team)
        after = change(before)
        members = split_state.roster(full)
        strangers = sorted({user for values in (after["default"], *after["windows"].values()) for user in values} - set(members))
        if strangers:
            raise HTTPException(status_code=422, detail=f"Not members of this team: {', '.join(strangers)}")
        user = actor.user.user_id
        if not actor.is_admin and user in members and split_state.own_raised(before, after, caps(overrides(team), team_id), members, user):
            raise HTTPException(status_code=403, detail="A team admin cannot raise their own window budget; ask a LiteGate administrator")
        await litellm.update_team(team_id, {"metadata": {**metadata(team), split_state.SPLIT: after}})
        split_state.remember(team_id, after)
    # Move the members' limits for the open window now rather than at the next edge.
    try:
        await team_budget_window_sync._apply_team(team_id, clock())
    except HTTPException as exc:
        team_budget_window_sync._logger.warning("Window split for team %s saved; limits retry next minute: %s", team_id, exc.detail)
    await record_audit(actor, action, team_id, details={"mode": after["mode"], "windows": sorted(after["windows"])})
    full, team = await _team(team_id, actor)
    return _view(full, team, actor)


def _row(team_id: str, full: dict, path: Optional[list[str]]) -> dict:
    info = {**(full.get("team_info") or {}), "team_id": team_id}
    open_now = settings.team_budget_windows.occurrence(clock())
    alias = info.get("team_alias") or team_id
    return {
        "team_id": team_id,
        "team_alias": info.get("team_alias"),
        "path": path or [alias],
        "members": len(_members(full)),
        "open_window": open_now[0].id if open_now else None,
        "open_cap": caps(overrides(info), team_id)[open_now[0].id] if open_now else None,
        "has_split": split_state.split(info) is not None,
    }


@router.get("/window-split/teams")
async def my_split_teams(actor: Annotated[ApiActor, Depends(get_api_actor)]):
    """Teams the signed-in user may split: LiteLLM team admin roles and organization ownership."""
    if settings.team_budget_windows is None or actor.proof_key:
        return {"teams": []}
    paths = await owned(actor)
    candidates = sorted(set(await litellm.list_user_team_ids(actor.user.user_id)) | set(paths))
    semaphore = asyncio.Semaphore(5)

    async def read(team_id: str) -> tuple[str, Optional[dict]]:
        async with semaphore:
            try:
                return team_id, await upstream.team_info(team_id)
            except HTTPException:
                return team_id, None  # An unreachable team is left out, not fatal.

    rows = []
    for team_id, full in await asyncio.gather(*(read(team_id) for team_id in candidates)):
        if full and isinstance(full.get("team_info"), dict) and (team_id in paths or _leads(full, actor.user.user_id)):
            rows.append(_row(team_id, full, paths.get(team_id)))
    return {"teams": sorted(rows, key=lambda row: [name.casefold() for name in row["path"]])}


@router.get("/teams/{team_id}/window-split")
async def get_split(team_id: TeamId, actor: Annotated[ApiActor, Depends(get_api_actor)]):
    full, team = await _team(team_id, actor)
    return _view(full, team, actor)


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
