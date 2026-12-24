"""People's shares of their team's window budgets, saved as percentages.

A team's split is ``{"default": {user: percent}, "windows": {window: {user: percent}}}``:
a window's own entry replaces the default. Someone without a percentage gets an
equal share. Shares may add up to more than 100%; the team's budget still stops
everyone. Splits live in the revisioned budget state, by group ID.
"""

from fastapi import HTTPException

from app.organization import OrganizationNode
from app.services import budget_allocations as allocation, window_runtime as windows


def percentages(split: dict, name: str) -> dict[str, float]:
    return split["windows"].get(name, split["default"])


def amounts(splits: dict, envelopes: dict[str, int], memberships: dict, name: str | None) -> dict[str, int]:
    """Each named person's amount in one window; everyone else splits equally."""
    result = {}
    for user, group in memberships.items():
        if group in splits and group in envelopes:
            percent = percentages(splits[group], name).get(user)
            if percent is not None:
                result[user] = round(envelopes[group] * percent / 100)
    return result


def reference(node: OrganizationNode, name: str | None) -> float:
    """The window budget a dollar amount is a share of: the named window's, else the open or next limited one."""
    now = windows.clock()
    schedule = windows.schedule(now)
    if name is not None:
        candidates = [name]
    else:
        current = schedule.occurrence(now)
        candidates = [*([current.window] if current else []), *(item.window for item in schedule.upcoming(now))]
    total = next((value for value in (windows.budget(node, item)[0] for item in candidates) if value), None)
    if total is None:
        raise HTTPException(422, "Enter percentages: this team has no limited budget to split in dollars")
    return total


def change(split: dict | None, node: OrganizationNode, name: str | None, unit: str, values: dict[str, float] | None, members: set[str]) -> dict:
    """The split after saving one window, or the default for every window."""
    if name is not None and name not in windows.schedule().windows:
        raise HTTPException(422, f"Unknown budget window: {name}")
    if name is not None and windows.budget(node, name)[0] is None:
        raise HTTPException(422, f"{node.member.name} has no limit in {name}, so there is nothing to split")
    split = split or {"default": {}, "windows": {}}
    own = {window: shares for window, shares in split["windows"].items() if window != name}
    if values is None:
        if name is None:
            raise HTTPException(422, "Enter each person's share")
        return {**split, "windows": own}
    if unknown := sorted(values.keys() - members):
        raise HTTPException(422, f"Not in {node.member.name}: {', '.join(unknown)}")
    if unit == "dollars" and values:
        total = reference(node, name)
        above = next((value for value in values.values() if value > total), None)
        if above is not None:
            raise HTTPException(422, f"${above:,.2f} is more than the whole budget of {node.member.name}, which is ${total:,.2f}")
        for value in values.values():
            allocation.units(value)
        values = {user: value / total * 100 for user, value in values.items()}
    if any(value > 100 for value in values.values()):
        raise HTTPException(422, "One person's share cannot be more than 100%")
    return {**split, "windows": {**own, name: values}} if name is not None else {"default": values, "windows": own}
