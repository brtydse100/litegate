"""Team leaders split each budget window's team cap among members (nightly).

A team's split lives in its LiteLLM metadata under ``SPLIT``:
``{"mode": "percent" | "dollars", "default": {user: value}, "windows":
{window_id: {user: value}}}``. In a window, the window's own split replaces the
default. A percent value is that share of the window's cap; a dollar value is
the amount. A member without a value gets an equal share (cap / members).
Values may add up to more than the cap: the team's window cap still stops the
whole team. Unlimited windows, the time between windows and teams without a
split set no member limits.

Limits are LiteLLM team-member budgets (``max_budget_in_team``), one per member
across all their keys in the team. When a window opens LiteGate records each
member's team spend under ``MEMBERS`` and sets ``start + allowance``, so a
restart never refills a window (single replica, like the team windows).
"""

import math
from datetime import datetime
from typing import Optional

from fastapi import HTTPException

from app.config import settings

SPLIT = "litegate_window_split"
MEMBERS = "litegate_window_members"
MODES = ("percent", "dollars")
CLOSED = {"window": None, "opened_at": None, "start": {}}

# Teams with a saved split, as last read from LiteLLM. On these teams the split
# replaces hierarchy key caps and member budgets are not cleared (single replica).
_split_teams: set[str] = set()


def _number(value) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _metadata(team: dict) -> dict:
    return team.get("metadata") if isinstance(team.get("metadata"), dict) else {}


def _values(raw, mode: str) -> dict[str, float]:
    if not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail="A split maps members to amounts")
    values = {}
    for user, value in raw.items():
        number = _number(value)
        if not isinstance(user, str) or not user or number is None or number < 0:
            raise HTTPException(status_code=422, detail="Split amounts must be zero or more")
        if mode == "percent" and number > 100:
            raise HTTPException(status_code=422, detail="A member's share cannot be more than 100% of a window")
        values[user] = number
    return values


def validate(raw) -> dict:
    """A clean split from a request or stored metadata; 422 when it is malformed."""
    if not isinstance(raw, dict) or raw.get("mode") not in MODES:
        raise HTTPException(status_code=422, detail="Choose percent or dollars for the split")
    mode = raw["mode"]
    windows = raw.get("windows") or {}
    if not isinstance(windows, dict):
        raise HTTPException(status_code=422, detail="Per-window splits must be keyed by window")
    known = {window.id for window in settings.team_budget_windows.windows}
    unknown = sorted(set(windows) - known)
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown budget windows: {', '.join(unknown)}")
    return {
        "mode": mode,
        "default": _values(raw.get("default") or {}, mode),
        "windows": {name: _values(values, mode) for name, values in sorted(windows.items())},
    }


def split(team: dict) -> Optional[dict]:
    """The team's saved split, or None when the leader never set one (or it is unreadable)."""
    stored = _metadata(team).get(SPLIT)
    if stored is None:
        return None
    try:
        return validate(stored)
    except HTTPException:
        return None


def remember(team_id: str, saved: Optional[dict]) -> None:
    if saved is None:
        _split_teams.discard(team_id)
    else:
        _split_teams.add(team_id)


def replaces_key_caps(team_id: Optional[str]) -> bool:
    """A saved split owns its members' limits: hierarchy key caps step aside."""
    return settings.team_budget_windows is not None and bool(team_id) and team_id in _split_teams


def roster(info: dict) -> list[str]:
    """Team members by user ID, from ``/team/info``."""
    members = (info.get("team_info") or {}).get("members_with_roles")
    if not isinstance(members, list):
        return []
    return sorted({member["user_id"] for member in members if isinstance(member, dict) and isinstance(member.get("user_id"), str)})


def allowance(saved: Optional[dict], cap: Optional[float], window_id: str, user: str, members: int) -> Optional[float]:
    """A member's limit in one window; None is no limit."""
    if saved is None or cap is None:
        return None
    values = saved["windows"].get(window_id, saved["default"])
    if user not in values:
        return cap / members if members else cap
    return cap * values[user] / 100 if saved["mode"] == "percent" else values[user]


def allowances(saved: Optional[dict], caps: dict[str, Optional[float]], members: list[str]) -> dict[str, dict[str, Optional[float]]]:
    """Every member's limit in every window."""
    return {name: {user: allowance(saved, cap, name, user, len(members)) for user in members} for name, cap in caps.items()}


def _spends(info: dict) -> dict[str, float]:
    rows = info.get("team_memberships")
    rows = rows if isinstance(rows, list) else []
    return {row["user_id"]: _number(row.get("spend")) or 0.0 for row in rows if isinstance(row, dict) and isinstance(row.get("user_id"), str)}


def limits(info: dict) -> dict[str, Optional[float]]:
    """Each member's current team-member budget (None is no limit)."""
    rows = info.get("team_memberships")
    rows = rows if isinstance(rows, list) else []
    result = {}
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("user_id"), str):
            budget = row.get("litellm_budget_table")
            result[row["user_id"]] = _number(budget.get("max_budget")) if isinstance(budget, dict) else None
    return result


def targets(info: dict, now: datetime, saved: Optional[dict], caps: dict[str, Optional[float]]) -> tuple[dict[str, Optional[float]], dict]:
    """Each member's team-member budget at ``now`` and the window record to store."""
    members = roster(info)
    open_now = settings.team_budget_windows.occurrence(now)
    if saved is None or open_now is None or caps.get(open_now[0].id) is None:
        return {user: None for user in members}, dict(CLOSED)
    window, opened = open_now
    opened_at = opened.isoformat()
    stored = _metadata(info.get("team_info") or {}).get(MEMBERS)
    stored = stored if isinstance(stored, dict) else {}
    same = stored.get("window") == window.id and stored.get("opened_at") == opened_at
    previous = stored.get("start") if same and isinstance(stored.get("start"), dict) else {}
    spends, starts, result = _spends(info), {}, {}
    for user in members:
        spend, start = spends.get(user, 0.0), _number(previous.get(user))
        # A spend below the recorded start means it was reset outside LiteGate.
        starts[user] = spend if start is None or spend < start else start
        result[user] = starts[user] + allowance(saved, caps[window.id], window.id, user, len(members))
    return result, {"window": window.id, "opened_at": opened_at, "start": starts}


def own_raised(before: Optional[dict], after: Optional[dict], caps: dict[str, Optional[float]], members: list[str], user: str) -> bool:
    """Whether a change gives ``user`` a higher limit in any window (no limit is the highest)."""
    for name, cap in caps.items():
        old = allowance(before, cap, name, user, len(members))
        new = allowance(after, cap, name, user, len(members))
        old, new = math.inf if old is None else old, math.inf if new is None else new
        if new > old + 1e-9:
            return True
    return False
