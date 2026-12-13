"""What a team's LiteLLM record needs now to enforce the budget windows (nightly).

Stock LiteLLM enforces one team ``max_budget`` against the team's total spend.
When a window opens, LiteGate records the team's spend as the window's
``start_spend`` and sets ``max_budget = start_spend + cap``, so the team gets
exactly its window cap; unlimited windows and the time outside every window
have no cap. The record lives in the team's metadata under ``STATE`` and is
tied to one occurrence of one window, so a restart never refills a window.
The team's own reset period is cleared, since a LiteLLM spend reset would move
spend out from under the recorded start.
"""

from datetime import datetime
from typing import Optional

from app.config import settings

STATE = "litegate_window_state"
CLOSED = {"window": None, "opened_at": None, "start_spend": None, "cap": None}


def team_spend(team: dict) -> float:
    spend = team.get("spend")
    return float(spend) if isinstance(spend, (int, float)) and not isinstance(spend, bool) else 0.0


def _metadata(team: dict) -> dict:
    return team.get("metadata") if isinstance(team.get("metadata"), dict) else {}


def state(team: dict) -> dict:
    stored = _metadata(team).get(STATE)
    return stored if isinstance(stored, dict) else {}


def target(team: dict, now: datetime, chosen: Optional[dict] = None) -> tuple[Optional[float], dict, dict]:
    """The ``max_budget``, window state and custom choices this team should have at ``now``."""
    from app.services.team_budget_windows import caps, overrides

    chosen = overrides(team) if chosen is None else chosen
    open_now = settings.team_budget_windows.occurrence(now)
    if open_now is None:
        return None, dict(CLOSED), chosen
    window, opened = open_now
    cap = caps(chosen, team.get("team_id"))[window.id]
    spend, stored, opened_at = team_spend(team), state(team), opened.isoformat()
    start = stored.get("start_spend")
    same = stored.get("window") == window.id and stored.get("opened_at") == opened_at
    # A spend below the recorded start means LiteLLM's spend was reset or
    # adjusted outside LiteGate; the start moves down with it.
    if not same or not isinstance(start, (int, float)) or isinstance(start, bool) or spend < start:
        start = spend
    record = {"window": window.id, "opened_at": opened_at, "start_spend": start, "cap": cap}
    return (None if cap is None else start + cap), record, chosen


def changes(team: dict, now: datetime, chosen: Optional[dict] = None) -> dict:
    """The LiteLLM team update fields needed now; empty when the team is already right."""
    from app.services.team_budget_windows import OVERRIDES

    max_budget, record, chosen = target(team, now, chosen)
    metadata = _metadata(team)
    if (
        team.get("max_budget") == max_budget
        and team.get("budget_duration") is None
        and metadata.get(STATE) == record
        and metadata.get(OVERRIDES) == chosen
    ):
        return {}
    return {
        "max_budget": max_budget,
        "budget_duration": None,
        "metadata": {**metadata, STATE: record, OVERRIDES: chosen},
    }


def window_spend(team: dict) -> float:
    """The team's spend since its recorded window opened (0 outside a window)."""
    start = state(team).get("start_spend")
    if not isinstance(start, (int, float)) or isinstance(start, bool):
        return 0.0
    return max(0.0, team_spend(team) - start)
