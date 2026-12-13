"""The window timer: keeps every team's LiteLLM cap on the open window (nightly).

At startup it detects whether LiteLLM enforces the windows natively (see
``team_window_native``), then catches every team up (missed edges, changed
caps, teams created outside LiteGate, a change of mode) and removes scheduled
``budget_limits`` entries from teams LiteGate enforces. Then it sleeps to each
window edge, in steps of at most a minute so clock jumps and sleep are
tolerated, and applies the edge to every team that needs it: native teams only
for member splits or a change of mode. Failed writes are retried every minute
until the next edge. With ``TEAM_BUDGET_WINDOWS`` unset it removes the caps it
set earlier.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException

from app.config import settings
from app.services import audit, litellm, organization_client as upstream, team_window_native as native, team_window_split as split_state
from app.services.team_budget_windows import caps, entries, metadata, overrides, scheduled, team_lock, unscheduled
from app.services.team_window_state import STATE

CONCURRENCY = 5
MAX_PAGES = 50
PAGE_SIZE = 100
TICK_SECONDS = 60

_logger = logging.getLogger(__name__)


def clock() -> datetime:
    return datetime.now(timezone.utc)


async def _teams() -> tuple[list[dict], bool]:
    teams, complete = [], False
    for page in range(1, MAX_PAGES + 1):
        result = await litellm.list_teams(page=page, page_size=PAGE_SIZE)
        teams += [team for team in result["teams"] if isinstance(team, dict) and team.get("team_id")]
        if result.get("total_pages", 1) <= page:
            complete = True
            break
    if not complete:
        _logger.warning("Budget window pass stopped after %d teams", MAX_PAGES * PAGE_SIZE)
    return teams, complete


async def _write_all(jobs: dict[str, Callable[[], Awaitable[bool]]]) -> tuple[int, list[str]]:
    """Run each team's write with bounded concurrency; how many wrote, and the IDs that failed."""
    semaphore = asyncio.Semaphore(CONCURRENCY)

    async def one(team_id: str, job: Callable[[], Awaitable[bool]]) -> Optional[bool]:
        async with semaphore:
            try:
                return await job()
            except HTTPException as exc:
                _logger.warning("Could not apply budget windows to team %s: %s", team_id, exc.detail)
                return None

    results = dict(zip(jobs, await asyncio.gather(*(one(team_id, job) for team_id, job in jobs.items()))))
    return sum(1 for wrote in results.values() if wrote), sorted(team_id for team_id, wrote in results.items() if wrote is None)


def _plan(team: dict, now: datetime) -> dict:
    """The update that puts this team on the window open at ``now``; empty when it already is."""
    return native.plan(team, now)


def _candidate(team: dict, now: datetime) -> bool:
    """Teams whose cap needs a write, and every team with member splits (re-read in full)."""
    return bool(_plan(team, now)) or any(name in metadata(team) for name in (split_state.SPLIT, split_state.MEMBERS))


def _same(actual: Optional[float], wanted: Optional[float]) -> bool:
    return actual == wanted if actual is None or wanted is None else abs(actual - wanted) < 1e-6


async def _set_members(team_id: str, full: dict, wanted: dict[str, Optional[float]]) -> bool:
    """Write and verify the team-member budgets that differ from ``wanted``."""
    current = split_state.limits(full)
    stale = {user: value for user, value in wanted.items() if not _same(current.get(user), value)}
    for user, value in stale.items():
        await upstream.request("POST", "/team/member_update", payload={"team_id": team_id, "user_id": user, "max_budget_in_team": value})
    if stale:
        verified = split_state.limits(await upstream.team_info(team_id))
        if any(not _same(verified.get(user), value) for user, value in stale.items()):
            raise HTTPException(status_code=502, detail="LiteLLM did not apply the members' window budgets")
    return bool(stale)


async def _apply_team(team_id: str, now: datetime) -> bool:
    """Re-read the team under its lock so a sparse listing or a concurrent save is never written back."""
    async with team_lock(team_id):
        full = await upstream.team_info(team_id)
        info = full.get("team_info")
        if not isinstance(info, dict):
            raise HTTPException(status_code=404, detail="Team not found")
        team = {**info, "team_id": team_id}
        update = _plan(team, now)
        saved = split_state.split(team)
        split_state.remember(team_id, saved)
        if saved is None and split_state.MEMBERS not in metadata(team):
            if update:
                await litellm.update_team(team_id, update)
            return bool(update)
        wanted, record = split_state.targets(full, now, saved, caps(overrides(team), team_id))
        kept = update.get("metadata", metadata(team))
        if saved is None:
            # The split was removed: clear the members' limits, then forget them.
            await _set_members(team_id, full, wanted)
            update["metadata"] = {name: value for name, value in kept.items() if name != split_state.MEMBERS}
            await litellm.update_team(team_id, update)
            return True
        if metadata(team).get(split_state.MEMBERS) != record:
            update["metadata"] = {**kept, split_state.MEMBERS: record}
        # Record each member's window start before moving their limits.
        if update:
            await litellm.update_team(team_id, update)
        wrote = await _set_members(team_id, full, wanted)
        return bool(update) or wrote


def _record(outcome: str, details: dict) -> None:
    audit.record(
        actor_id="system:litegate",
        actor_email="",
        action="team.budget_windows_applied",
        target="teams",
        outcome=outcome,
        details=details,
    )


async def apply_all(now: datetime, only: Optional[Iterable[str]] = None) -> Optional[list[str]]:
    """Put every team (or only these IDs) on the window open at ``now``; the IDs that failed.

    None means LiteLLM could not be listed, so nothing was checked.
    """
    config = settings.team_budget_windows
    try:
        teams, complete = await _teams()
    except HTTPException as exc:
        _logger.warning("Could not list LiteLLM teams for budget windows: %s", exc.detail)
        return None
    missing = sorted(set(config.team_budget_overrides) - {team["team_id"] for team in teams})
    if complete and missing:
        _logger.warning("TEAM_BUDGET_WINDOWS sets caps for teams not found in LiteLLM: %s", ", ".join(missing))
    wanted = None if only is None else set(only)
    # The listing only picks candidates; each one is re-read in full before writing.
    jobs = {
        team["team_id"]: (lambda team_id=team["team_id"]: _apply_team(team_id, now))
        for team in teams
        if (wanted is None or team["team_id"] in wanted) and _candidate(team, now)
    }
    updated, failed = await _write_all(jobs)
    open_now = config.occurrence(now)
    details = {"window": open_now[0].id if open_now else None, "updated": updated, "failed": failed}
    await asyncio.to_thread(_record, "failure" if failed else "success", details)
    return failed


async def cleanup() -> int:
    """Remove the caps and state windows left on teams once TEAM_BUDGET_WINDOWS is unset."""
    try:
        teams, _ = await _teams()
    except HTTPException as exc:
        _logger.warning("Could not list LiteLLM teams to remove budget window caps: %s", exc.detail)
        return 0

    async def clear(team: dict) -> bool:
        if split_state.MEMBERS in metadata(team):
            full = await upstream.team_info(team["team_id"])
            await _set_members(team["team_id"], full, dict.fromkeys(split_state.roster(full)))
        kept = {name: value for name, value in metadata(team).items() if name not in (STATE, split_state.MEMBERS)}
        update = {"max_budget": None, "metadata": kept}
        if any(scheduled(entry) for entry in entries(team)):
            update["budget_limits"] = unscheduled(team)
        await litellm.update_team(team["team_id"], update)
        return True

    jobs = {team["team_id"]: (lambda team=team: clear(team)) for team in teams if STATE in metadata(team) or split_state.MEMBERS in metadata(team)}
    if not jobs:
        return 0
    cleared, failed = await _write_all(jobs)
    await asyncio.to_thread(_record, "failure" if failed else "success", {"cleared": cleared, "failed": failed})
    return cleared


async def _pass(now: datetime, only: Optional[set[str]] = None) -> Optional[list[str]]:
    """One pass that never ends the timer: an unexpected error retries every team next minute."""
    try:
        return await apply_all(now, only)
    except Exception:
        _logger.exception("Budget window pass failed; retrying every team")
        return None


async def run() -> None:
    """The lifespan task: catch up now, then follow every window edge."""
    config = settings.team_budget_windows
    if config is None:
        await cleanup()
        return
    await native.detect()
    now = clock()
    failed = await _pass(now)
    edge = config.next_edge(now)
    while True:
        now = clock()
        if now >= edge:
            failed = await _pass(now)
            edge = config.next_edge(now)
            continue
        await asyncio.sleep(min(TICK_SECONDS, (edge - now).total_seconds()))
        if native.mode() is None and await native.detect() is not None:
            # The mode is known now: teams outside a window can switch.
            failed = None
        if failed != [] and clock() < edge:
            # None: the pass did not finish, so retry every team.
            failed = await _pass(clock(), None if failed is None else set(failed))
