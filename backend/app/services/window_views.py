"""Budget windows in the organization budget view."""

import math

from fastapi import HTTPException

from app.config import settings
from app.services import budget_allocations as allocation, budget_enforcement as enforcement, window_runtime as windows


def _amount(value: int | None) -> float | None:
    return None if value is None else allocation.dollars(value)


def add(result: dict, state: dict, members: dict, open_rows: dict) -> dict:
    """Add the schedule, and each visible group's budgets, split and shares per window."""
    now, tree = windows.clock(), settings.organization_hierarchy
    schedule = windows.schedule(now)
    current = schedule.occurrence(now)
    starts = {item.window: item.start.isoformat() for item in schedule.upcoming(now)}
    rows = {name: enforcement.window_allocations(state, members, name, {}) for name in schedule.ordered}
    spent = enforcement.spent()
    for group in result["groups"]:
        node = tree.nodes[group["id"]]
        budgets = {name: windows.budget(node, name) for name in schedule.ordered}
        group["windows"] = [{"name": name, "budget": amount, "source": source} for name, (amount, source) in budgets.items()]
        group["split"] = state.get("splits", {}).get(node.id)
        group["used"] = allocation.dollars(open_rows[node.id]["spent"]) if current else None
        for user in group["users"]:
            user_id = user["user_id"]
            user["windows"] = {name: _amount(rows[name][node.id]["users"].get(user_id)) for name in schedule.ordered}
            user["used"] = allocation.dollars(spent.get(user_id, 0)) if current else None
    return {
        **result,
        "windows": {
            "timezone": schedule.timezone,
            "open": current.window if current else None,
            "until": schedule.next_edge(now).isoformat(),
            "items": [
                {"name": name, "days": schedule.windows[name].days, "hours": schedule.windows[name].hours, "next_start": starts.get(name)}
                for name in schedule.ordered
            ],
        },
    }


def with_spend(groups: list[dict]) -> list[dict]:
    """Groups in a report, with their spend in the open window instead of the team's running total."""
    if not windows.on():
        return groups
    members, _ = enforcement.members()
    rows = enforcement.window_allocations({}, members, None, enforcement.spent())
    return [{**group, "group_spend": allocation.dollars(rows[group["id"]]["spent"])} for group in groups]


def refuse_own_increase(before: dict, after: dict, members: dict, user_id: str) -> None:
    """Owners split their teams' budgets, but only someone above them may raise their own share."""
    group = members.get(user_id)
    if group is None:
        return
    for name in windows.schedule().windows:
        shares = [enforcement.window_allocations(state, members, name, {})[group]["users"].get(user_id) for state in (before, after)]
        was, now = (math.inf if share is None else share for share in shares)
        if now > was:
            raise HTTPException(403, f"A parent team or system administrator must increase your own share ({name})")
