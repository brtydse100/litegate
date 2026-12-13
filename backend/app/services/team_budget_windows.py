"""Each team's caps for the shared scheduled budget windows (nightly).

LiteGate owns the schedule (``TEAM_BUDGET_WINDOWS``). A LiteLLM build with
scheduled team budgets enforces it natively (see ``team_window_native``);
otherwise LiteGate enforces it by moving each team's ``max_budget`` (see
``team_window_state``). A
team's cap in a window comes from, in order: the team's entry in the
configuration's ``team_budget_overrides`` block (read-only in the UI), a custom
cap or unlimited an administrator chose, or the window's
``default_team_budget``. Windows are keyed by their configured ``id``. Custom
choices live in the team's LiteLLM metadata under ``OVERRIDES``. While windows
are on they are the authority: a team's own ``max_budget``, reset period and
``budget_limits`` cannot be set.
"""

import asyncio
from collections import defaultdict
from datetime import datetime, timezone

from fastapi import HTTPException

from app.budget_windows import SCHEDULE_PREFIX
from app.config import settings
from app.services import organization_client as upstream, team_window_state

OVERRIDES = "litegate_window_budgets"
CONFIG = "config"
MANAGED_FIELDS = ("max_budget", "budget_duration", "budget_limits")
_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def team_lock(team_id: str) -> asyncio.Lock:
    """Serializes LiteGate's read-and-write of one team's window cap (single replica)."""
    return _locks[team_id]


def clock() -> datetime:
    return datetime.now(timezone.utc)


def entries(team: dict) -> list[dict]:
    limits = team.get("budget_limits")
    return [entry for entry in limits if isinstance(entry, dict)] if isinstance(limits, list) else []


def metadata(team: dict) -> dict:
    return team.get("metadata") if isinstance(team.get("metadata"), dict) else {}


def scheduled(entry: dict) -> bool:
    """A LiteLLM scheduled entry: native window caps, or left by earlier nightly builds."""
    return entry.get("schedule") is not None or str(entry.get("budget_duration") or "").startswith(SCHEDULE_PREFIX)


def unscheduled(team: dict) -> list[dict]:
    """The team's plain budget_limits entries (scheduled ones are the windows')."""
    return [entry for entry in entries(team) if not scheduled(entry)]


def configured(team_id: str | None) -> dict[str, float | None]:
    """Windows whose cap configuration sets for this team (read-only in the UI)."""
    return dict(settings.team_budget_windows.team_budget_overrides.get(team_id or "", {}))


def overrides(team: dict) -> dict[str, float | None]:
    """Windows where an administrator chose a custom cap (None is unlimited)."""
    names = {window.id for window in settings.team_budget_windows.windows}
    stored = metadata(team).get(OVERRIDES)
    if not isinstance(stored, dict):
        return {}
    return {
        name: value
        for name, value in stored.items()
        if name in names and (value is None or (isinstance(value, (int, float)) and not isinstance(value, bool)))
    }


def caps(chosen: dict[str, float | None], team_id: str | None = None) -> dict[str, float | None]:
    """Each window's cap: configuration for this team, else the custom choice, else the default."""
    fixed = configured(team_id)
    return {
        window.id: fixed[window.id] if window.id in fixed else chosen.get(window.id, window.default_team_budget)
        for window in settings.team_budget_windows.windows
    }


def choose(team: dict, changes: dict[str, float | str | None]) -> dict[str, float | None]:
    """The team's custom choices after a request: an amount or None is custom, "config" follows configuration."""
    chosen = overrides(team)
    unknown = sorted(set(changes) - set(caps({})))
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown budget windows: {', '.join(unknown)}")
    fixed = configured(team.get("team_id"))
    locked = sorted(name for name, value in changes.items() if name in fixed and value != CONFIG)
    if locked:
        raise HTTPException(status_code=409, detail=f"Budget windows set in configuration for this team: {', '.join(locked)}")
    for name, value in changes.items():
        if value == CONFIG:
            chosen.pop(name, None)
        else:
            chosen[name] = value
    return chosen


async def apply(team_id: str | None, changes: dict, window_budgets: dict | None) -> dict:
    """Add the open window's cap and state to a create (team_id None) or update request."""
    if settings.team_budget_windows is None:
        if window_budgets:
            raise HTTPException(status_code=422, detail="Scheduled budget windows are not configured (TEAM_BUDGET_WINDOWS)")
        return changes
    for field in MANAGED_FIELDS:
        if field in changes:
            raise HTTPException(status_code=422, detail=f"{field} is managed by the budget windows")
    # An update touching neither leaves the team's windows and metadata as they are.
    if team_id is not None and window_budgets is None and "metadata" not in changes:
        return changes
    if team_id is None:
        team = {"team_id": changes.get("team_id"), "spend": 0}
    else:
        team = {"team_id": team_id, **((await upstream.team_info(team_id)).get("team_info") or {})}
    if isinstance(changes.get("metadata"), dict):
        team["metadata"] = changes["metadata"]
    from app.services import team_window_native

    return {**changes, **team_window_native.plan(team, clock(), choose(team, window_budgets or {}), created=team_id is None)}


def decorate(team: dict) -> dict:
    """The team's custom choices and its configuration-set caps, for the team dialog."""
    if settings.team_budget_windows is None:
        return {}
    fixed = configured(str(team.get("team_id") or ""))
    custom = {name: value for name, value in overrides(team).items() if name not in fixed}
    return {"window_budgets": custom, "window_config": fixed}


async def usage(team_id: str) -> dict:
    """Each window's cap, where it comes from, spend in the open window and next start."""
    config = settings.team_budget_windows
    if config is None:
        raise HTTPException(status_code=404, detail="Scheduled budget windows are not configured")
    from app.services import team_window_native

    full = await upstream.team_info(team_id)
    info = full.get("team_info")
    if not isinstance(info, dict):
        raise HTTPException(status_code=404, detail="Team not found")
    native = team_window_native.native(info)
    now = clock()
    chosen, fixed = overrides(info), configured(team_id)
    limits, starts = caps(chosen, team_id), config.next_starts(now)
    open_now = config.occurrence(now)
    open_id = open_now[0].id if open_now else None
    # Spend counts only once the timer has recorded the open window (or LiteLLM counts it).
    recorded = native or team_window_state.state(info).get("window") == open_id
    windows = []
    for window in config.public()["windows"]:
        name = window["id"]
        active = name == open_id
        windows.append(
            {
                **window,
                "max_budget": limits[name],
                "source": "custom" if name in chosen and name not in fixed else CONFIG,
                "locked": name in fixed,
                "current_spend": (team_window_native.window_spend(info, full, window["label"]) if native else team_window_state.window_spend(info))
                if active and recorded
                else 0,
                "active": active,
                "next_start": starts[name].isoformat(),
            }
        )
    return {"team_id": team_id, "timezone": config.timezone, "zone": config.zone, "windows": windows}
