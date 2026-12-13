"""Native scheduled team budgets for the shared budget windows (nightly).

A LiteLLM build with scheduled team budgets (BerriAI/litellm#56337) enforces a
window itself: each capped window becomes a team ``budget_limits`` entry with
the window's ``schedule`` (LiteLLM derives its ``budget_duration`` label and
keeps one spend counter per period). An unlimited window has no entry. Plain
(unscheduled) entries a team already has are kept.

At startup LiteGate detects support once with a throwaway probe team: LiteLLM
must echo the schedule under its ``sched:`` label. Anything else (a rejection,
or a schedule silently dropped) keeps LiteGate's own enforcement
(``team_window_state``). The answer is kept for the life of the process.

A team changes mode only when LiteGate is not enforcing an open window for it:
outside every window, or at the edge of a window it has not started counting.
So no team gets an open window's cap twice. Likewise a changed schedule (new
labels) reaches a native team only once no window is open; a changed cap applies
at once, since LiteLLM keeps the period's spend under the same label.

If LiteLLM turns out not to support scheduled budgets while a native team's
window is open (a downgrade), the team is held at its current spend (``HOLD``
state) until that window ends, then LiteGate enforces the next window.
"""

import logging
from datetime import datetime
from typing import Optional
from uuid import uuid4

from fastapi import HTTPException

from app.config import settings
from app.services import litellm, organization_client as upstream, team_window_state
from app.services.team_budget_windows import OVERRIDES, caps, entries, metadata, overrides, scheduled, unscheduled

NATIVE = {"mode": "native"}
HOLD = "hold"
REJECTED = "LiteLLM team operation returned 4"

_logger = logging.getLogger(__name__)
_native: Optional[bool] = None


def mode() -> Optional[bool]:
    """True: LiteLLM enforces the windows; False: LiteGate does; None: not known yet."""
    return _native


def _remember(supported: bool, reason: str) -> bool:
    global _native
    _native = supported
    if supported:
        _logger.info("Budget windows: LiteLLM enforces them natively (%s)", reason)
    else:
        _logger.info("Budget windows: LiteGate enforces them (%s)", reason)
    return supported


async def detect() -> Optional[bool]:
    """Check once whether LiteLLM stores scheduled team budgets; None when LiteLLM could not answer."""
    if _native is not None:
        return _native
    config = settings.team_budget_windows
    window = config.windows[0]
    probe = f"litegate-window-probe-{uuid4().hex[:12]}"
    # No budget_duration: older builds reject the entry or drop its schedule.
    request = {
        "team_id": probe,
        "team_alias": "LiteGate budget window probe",
        "budget_limits": [{"max_budget": 0, "schedule": config.schedule(window)}],
    }
    try:
        await litellm.create_team(request)
    except HTTPException as exc:
        if isinstance(exc.detail, str) and exc.detail.startswith(REJECTED):
            return _remember(False, f"LiteLLM rejected a scheduled team budget: {exc.detail}")
        _logger.warning("Could not check LiteLLM for scheduled team budgets; LiteGate enforces the windows for now: %s", exc.detail)
        return None
    try:
        team = (await upstream.request("GET", "/team/info", params={"team_id": probe})).get("team_info") or {}
        echoed = any(entry.get("schedule") and entry.get("budget_duration") == config.label(window) for entry in entries(team))
        return _remember(True, "scheduled team budgets") if echoed else _remember(False, "LiteLLM dropped the scheduled team budget")
    except HTTPException as exc:
        _logger.warning("Could not read the scheduled budget probe; LiteGate enforces the windows for now: %s", exc.detail)
        return None
    finally:
        try:
            await litellm.delete_team(probe)
        except HTTPException as exc:
            _logger.warning("Could not delete the budget window probe team %s: %s", probe, exc.detail)


def native(team: dict) -> bool:
    """Whether this team's windows are currently enforced by LiteLLM."""
    return metadata(team).get(team_window_state.STATE) == NATIVE


def wanted(team: dict, now: datetime, created: bool = False) -> bool:
    """Whether this team should be native at ``now``; the switch waits while LiteGate enforces an open window."""
    current = native(team)
    if _native is None or _native == current or created:
        return current if _native is None else _native
    open_now = settings.team_budget_windows.occurrence(now)
    if open_now is None:
        return _native
    if current:
        # The open period's spend lives in LiteLLM's counter only.
        return current
    counted = team_window_state.state(team)
    return current if (counted.get("window"), counted.get("opened_at")) == (open_now[0].id, open_now[1].isoformat()) else _native


def merge(team: dict, limits: dict[str, Optional[float]]) -> list[dict]:
    """New budget_limits: plain entries kept, one scheduled entry per capped window."""
    config = settings.team_budget_windows
    kept = [{name: value for name, value in entry.items() if value is not None} for entry in unscheduled(team)]
    return kept + [
        {"max_budget": limits[window.id], "schedule": config.schedule(window)} for window in config.windows if limits[window.id] is not None
    ]


def _enforced(team: dict) -> dict[str, Optional[float]]:
    return {str(entry.get("budget_duration") or ""): entry.get("max_budget") for entry in entries(team) if scheduled(entry)}


def _held_entries(team: dict, labels: dict[str, float], known: set[str]) -> tuple[dict[str, Optional[float]], list[dict]]:
    """Entries of a superseded schedule kept as they are; the current windows' entries get their new caps."""
    enforced, held = {}, []
    for entry in entries(team):
        label = str(entry.get("budget_duration") or "")
        if not scheduled(entry) or (label in known and label not in labels):
            continue
        amount = labels.get(label, entry.get("max_budget"))
        enforced[label] = amount
        kept = {"schedule": entry["schedule"]} if entry.get("schedule") else {k: v for k, v in entry.items() if v is not None}
        held.append({**kept, "max_budget": amount})
    return enforced, held


def changes(team: dict, chosen: dict, now: datetime) -> dict:
    """The update that makes LiteLLM enforce these caps natively; empty when it already does."""
    config = settings.team_budget_windows
    limits = caps(chosen, team.get("team_id"))
    labels = {config.label(window): limits[window.id] for window in config.windows if limits[window.id] is not None}
    current = metadata(team)
    budget_limits = merge(team, limits)
    known = {config.label(window) for window in config.windows}
    if native(team) and config.occurrence(now) is not None and set(_enforced(team)) - known:
        # A changed schedule waits for the open window to end; changed caps apply now.
        labels, held = _held_entries(team, labels, known)
        budget_limits = [{name: value for name, value in entry.items() if value is not None} for entry in unscheduled(team)] + held
    if (
        team.get("max_budget") is None
        and team.get("budget_duration") is None
        and _enforced(team) == labels
        and current.get(team_window_state.STATE) == NATIVE
        and current.get(OVERRIDES) == chosen
    ):
        return {}
    return {
        "max_budget": None,
        "budget_duration": None,
        "budget_limits": budget_limits,
        "metadata": {**current, team_window_state.STATE: dict(NATIVE), OVERRIDES: chosen},
    }


def _hold(team: dict, record: dict, chosen: dict) -> dict:
    """Keep the team at the spend recorded when native enforcement was lost mid-window."""
    current = metadata(team)
    update = {}
    if team.get("max_budget") != record["spend"] or team.get("budget_duration") is not None:
        update.update(max_budget=record["spend"], budget_duration=None)
    if current.get(team_window_state.STATE) != record or current.get(OVERRIDES) != chosen:
        update["metadata"] = {**current, team_window_state.STATE: record, OVERRIDES: chosen}
    return update


def _held(team: dict, now: datetime) -> Optional[dict]:
    """The hold record for this team at ``now``; None when it is not (or no longer) held."""
    open_now = settings.team_budget_windows.occurrence(now)
    if open_now is None:
        return None
    occurrence = {"window": open_now[0].id, "opened_at": open_now[1].isoformat()}
    stored = team_window_state.state(team)
    if stored.get("mode") == HOLD and all(stored.get(name) == value for name, value in occurrence.items()):
        return stored
    if _native is False and native(team):
        # LiteLLM no longer enforces this window: no new spend until it ends.
        return {"mode": HOLD, **occurrence, "spend": team_window_state.team_spend(team)}
    return None


def plan(team: dict, now: datetime, chosen: Optional[dict] = None, created: bool = False) -> dict:
    """The LiteLLM team update for this team at ``now``, in whichever mode it should be in."""
    chosen = overrides(team) if chosen is None else chosen
    record = None if created else _held(team, now)
    if record is not None:
        update = _hold(team, record, chosen)
    elif wanted(team, now, created):
        return changes(team, chosen, now)
    else:
        update = team_window_state.changes(team, now, chosen)
    # Scheduled entries left by native mode or earlier nightly builds.
    if any(scheduled(entry) for entry in entries(team)):
        update["budget_limits"] = unscheduled(team)
    return update


def window_spend(info: dict, full: dict, label: str) -> float:
    """A native team's spend in the open period of this window, from LiteLLM's ``budget_limits_usage``."""
    usage = info.get("budget_limits_usage", full.get("budget_limits_usage"))
    current = usage.get(label) if isinstance(usage, dict) else None
    spend = current.get("current_spend") if isinstance(current, dict) else None
    return float(spend) if isinstance(spend, (int, float)) and not isinstance(spend, bool) else 0.0
