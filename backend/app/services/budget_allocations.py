"""Integer micro-dollar budget splits among child groups and leaf members."""

from decimal import Decimal, DecimalException, localcontext

from fastapi import HTTPException

from app.organization import OrganizationHierarchy

SCALE = 1_000_000
MAX_UNITS = 9_000_000_000_000_000


def units(value) -> int:
    try:
        text = str(value)
        if len(text) > 80:
            raise ValueError
        amount = Decimal(text)
        with localcontext() as context:
            context.prec = 50
            # Check bounds before scaling: huge exponents must not overflow, and
            # tiny nonzero values must not underflow into a zero allocation.
            if not amount.is_finite() or amount < 0 or amount > Decimal(MAX_UNITS) / SCALE:
                raise ValueError
            rounded = amount.quantize(Decimal("0.000001"))
            if rounded != amount:
                raise ValueError
            return int(rounded * SCALE)
    except (DecimalException, ValueError, TypeError):
        raise HTTPException(422, "Budget must be nonnegative, finite, and have at most six decimal places") from None


def dollars(value: int) -> float:
    return float(Decimal(value) / SCALE)


def allocate(
    tree: OrganizationHierarchy, envelopes: dict, overrides: dict, memberships: dict, spent: dict | None = None, *, shared: set = frozenset()
) -> dict:
    """Split budgeted groups among child groups or, in a leaf, among its people.

    ``envelopes`` holds only groups that have a budget; a child without one counts
    with the budgets below it. Amounts may add up to more than the envelope
    (overcommit): key caps stop spend at every budgeted group on a person's path
    instead (``budget_enforcement.allowance``). Envelopes come only from
    configuration, which may overcommit a parent team. In a leaf with a budget,
    a manual override is that person's amount and everyone else gets ``envelope // participants``; no amount falls below consumed
    spend. In a leaf without one, people without an override keep ``perUser``
    (``None`` here), and so do people in a ``shared`` leaf, whose budget is not
    divided. ``spent`` sums current-period spend over each subtree.
    """
    spent = spent or {}
    people: dict[str, list[str]] = {}
    used = dict.fromkeys(tree.nodes, 0)
    children = dict.fromkeys(tree.nodes, 0)
    for node in sorted(tree.nodes.values(), key=lambda item: item.level, reverse=True):
        if node.parent_id:
            children[node.parent_id] += envelopes.get(node.id, children[node.id])
    for user, group in sorted(memberships.items()):
        people.setdefault(group, []).append(user)
        node = tree.nodes.get(group)
        while node is not None:
            used[node.id] += spent.get(user, 0)
            node = tree.nodes.get(node.parent_id) if node.parent_id else None
    result = {}
    for node in tree.nodes.values():
        assigned = envelopes.get(node.id)
        users = {}
        if node.id in tree.parent_ids:
            allocated = children[node.id]
        else:
            direct = people.get(node.id, [])
            share = assigned // len(direct) if assigned is not None and direct and node.id not in shared else None
            for user in direct:
                amount = overrides.get(user)
                amount = share if amount is None else amount
                users[user] = None if amount is None else max(amount, spent.get(user, 0))
            allocated = sum(value for value in users.values() if value is not None)
        result[node.id] = {
            "assigned": assigned or 0,
            "allocated": allocated,
            "remainder": assigned - allocated if assigned is not None else None,
            "overcommitted": assigned is not None and allocated > assigned,
            "spent": used[node.id],
            "unspent": assigned - used[node.id] if assigned is not None else None,
            "users": users,
        }
    return result
