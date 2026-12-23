"""Enforced hierarchical allowances: budget splits and key caps for leaf members.

A group is *budgeted* when it has a configured ``groupTotal`` or a manual
override for one of its members. Group budgets come only from configuration. A
parent group's budget is split among its child groups; a leaf's budget among its
participating people: a manual override is that person's share, everyone else
gets ``envelope // participants``. Splits may add up to more than the budget
(overcommit). ``perUser`` is only the amount of people with neither a share nor
an override; it never limits shares or overrides.

Spend stops at every budgeted group on a person's path: each pass caps a key at
the person's share, and at their spend plus the smallest unspent budget of their
leaf and its budgeted ancestors, never below their spend. Group spend is the sum
of the current-period spend LiteGate already observes for the group's members,
so requests between passes (and spend not yet observed for other members) can
overshoot a group budget until the next pass lowers the caps.

Participants are users who signed in or already hold a key, so nothing is
reserved for people who never use LiteGate. A new participant changes every
share in the group. The sign-in pass lowers affected caps at once; the next
organization sweep applies the rest.

Shares come from a snapshot. Each reconciliation pass pins one snapshot for
all of its members, so a sign-in or budget edit during a pass cannot make the
pass disagree with itself. Shares are recomputed every pass from current spend
(so restarts and period resets are reflected), but keys are only rewritten when
a share actually changes.
"""

import asyncio
import contextvars
import itertools
import logging
import math
import threading
from dataclasses import replace
from datetime import datetime, timezone
from decimal import ROUND_FLOOR, Decimal

from fastapi import HTTPException

from app.config import settings
from app.organization import MembershipConflict, OrganizationNode
from app.services import budget_allocations as allocation, budget_store, database, litellm, organization_store, person_keys
from app.services import window_runtime as windows, window_splits, window_usage

# Latest verified current-period spend per user, in micro-dollars. A snapshot
# copies it when built; shares never fall below that consumed spend.
_spent: dict[str, int] = {}
# When each person was last observed, so a slower bulk read never replaces a newer one.
_observed_at: dict[str, int] = {}
_observations = 0
_snapshot: dict | None = None
_primed = False
_tickets = itertools.count(1)
_lock = threading.Lock()
# Users marked by this process, so a key holder recorded after a snapshot was
# built is never mistaken for a non-participant and capped at zero.
_marked: set[str] = set()
# People no team lists any more who have no working key and no spend left to count.
_left: set[str] = set()
_pinned: contextvars.ContextVar[dict | None] = contextvars.ContextVar("budget_snapshot", default=None)


def create_table(db) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS organization_participants (user_id TEXT PRIMARY KEY, since TEXT NOT NULL)")


def enforced() -> bool:
    return bool(settings.organization_hierarchy.levels)


def mark_participant(*user_ids: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with database.connect() as db:
        db.executemany("INSERT OR IGNORE INTO organization_participants VALUES (?, ?)", [(user_id, now) for user_id in user_ids])
    _marked.update(user_ids)


def participants() -> set[str]:
    with database.connect(read_only=True) as db:
        return {row[0] for row in db.execute("SELECT user_id FROM organization_participants")}


def _units(value) -> int:
    return int((Decimal(str(value)) * allocation.SCALE).to_integral_value(rounding=ROUND_FLOOR))


def observations() -> int:
    """A mark to pass to ``observe_listing`` for a listing about to be read."""
    return _observations


def observe_spend(user_id: str, spend: float) -> None:
    global _observations
    _observations += 1
    _observed_at[user_id] = _observations
    # Rounded down: a cap at this floor must never exceed real spend, or an exhausted key reopens.
    _spent[user_id] = _units(spend) if math.isfinite(spend) and spend > 0 else 0
    if windows.on():
        window_usage.record(user_id, _spent[user_id], windows.occurrence_key())


async def observe(user_id: str, keys: list[dict]) -> None:
    """Record a member's current-period key spend; key holders participate."""
    if not enforced():
        return
    # An absent key is not evidence that its budget period reset.
    if keys:
        observe_spend(user_id, person_keys.period_spend(keys))
        await asyncio.to_thread(mark_participant, user_id)


async def observe_listing(listing: dict[str, list[dict]], since: int) -> None:
    """Record many people read in bulk, never over a newer observation of a person."""
    holders = {user_id: keys for user_id, keys in listing.items() if keys}
    for user_id, keys in holders.items():
        if _observed_at.get(user_id, 0) <= since:
            observe_spend(user_id, person_keys.period_spend(keys))
    await asyncio.to_thread(mark_participant, *holders)


async def observe_all(user_ids: list[str], semaphore: asyncio.Semaphore) -> None:
    """Record existing key holders once, before any share is applied.

    Only the first pass after startup lists every member's keys. Later passes
    rely on the spend and key holders the regular sync already reads, adding no
    LiteLLM requests.
    """
    global _primed
    if not enforced() or _primed:
        return

    async def one(user_id: str):
        async with semaphore:
            try:
                await observe(user_id, await litellm.list_user_keys(user_id))
            except HTTPException:
                pass  # Keep the previous spend floor; the member retries next pass.

    await asyncio.gather(*(one(user_id) for user_id in user_ids))
    _primed = True


async def observe_unplaced(user_id: str, keys: list[dict]) -> None:
    """Record a person without a valid group, who stays counted while their keys can or did spend."""
    await observe(user_id, keys)
    if person_keys.period_spend(keys) > 0 or any(person_keys.usable(key) for key in keys):
        _left.discard(user_id)
    else:
        _left.add(user_id)


def spent() -> dict[str, int]:
    """Everyone's observed spend in the current budget period, or in the open budget window."""
    if windows.on():
        return window_usage.floors(windows.occurrence_key())[0]
    return dict(_spent) if enforced() else {}


def forget_snapshot() -> None:
    global _snapshot
    with _lock:
        _snapshot = None


def members() -> tuple[dict, dict]:
    """Map participating users to their direct group.

    Transient synchronization errors do not remove anyone: dropping a member
    would cap their key at zero and enlarge everyone else's share. For the same
    reason a person with conflicting or removed mappings stays in their last team
    while their key works or its spend counts (``observe_unplaced``).
    """
    tree = settings.organization_hierarchy
    active = participants()
    memberships, emails = {}, {}
    for identity in organization_store.list_identities():
        if identity["user_id"] not in active:
            continue
        try:
            node = tree.resolve(identity["user_id"], identity["groups"], email=identity["email"], source=identity["auth_source"])
        except MembershipConflict:
            node = None
        if node is None and identity["user_id"] not in _left:
            # Their team may be gone as well: its parent's budget still has to count them.
            node = tree.team_nodes.get(identity["team_id"]) or tree.nodes.get((identity["policy"] or {}).get("parent_id"))
        if node:
            memberships[identity["user_id"]], emails[identity["user_id"]] = node.id, identity["email"]
    return memberships, emails


def drop_portal_budgets() -> None:
    """Configuration is the only source of team budgets and per-user limits: drop any saved in the portal."""
    dropped = budget_store.drop_portal_budgets()
    nodes = settings.organization_hierarchy.nodes
    for kind, setting in (("envelopes", "groupTotal"), ("per_user", "perUser")):
        for node_id, value in sorted(dropped[kind].items()):
            node = nodes.get(node_id)
            name = "/".join(node.path) if node else f"a removed group ({node_id})"
            configured = getattr(node.member.budget, setting) if node else None
            saved = allocation.dollars(value) if value is not None else None
            if node and saved == configured:
                continue
            logging.getLogger(__name__).warning(
                "Dropped the %s of %s saved in the portal (%s); the configured value applies: %s",
                setting,
                name,
                saved,
                configured,
            )


def warn_unused_limits() -> None:
    """Report each perUser on a team with sub-teams: people sit only on teams without them, so it limits nobody."""
    nodes = settings.organization_hierarchy.nodes
    parents = {node.parent_id for node in nodes.values()}
    for node in nodes.values():
        if node.id in parents and node.member.budget.perUser is not None:
            logging.getLogger(__name__).warning(
                "The perUser of %s limits nobody: the team has sub-teams, which do not inherit it. Set perUser on each team that has people",
                "/".join(node.path),
            )


def budgeted_nodes(state: dict, memberships: dict) -> set[str]:
    """Groups with a configured total or a member override, or with a budget in the open window."""
    tree = settings.organization_hierarchy
    if windows.on():
        return set(windows.envelopes(_open_window()))
    result = {node.id for node in tree.nodes.values() if node.member.budget.groupTotal is not None}
    result.update(group for user, group in memberships.items() if state["overrides"].get(user) is not None)
    return result


def _open_window() -> str | None:
    current = windows.occurrence()
    return current.window if current else None


def window_allocations(state: dict, memberships: dict, name: str | None, floors: dict) -> dict:
    """Shares in one budget window; people have none until their team saves a split."""
    envelopes, splits = windows.envelopes(name), state.get("splits", {})
    amounts = window_splits.amounts(splits, envelopes, memberships, name)
    return allocation.allocate(
        settings.organization_hierarchy, envelopes, amounts, memberships, spent=floors, shared=envelopes.keys() - splits.keys()
    )


def allocations(state: dict, memberships: dict, *, floors: dict | None = None) -> dict:
    tree = settings.organization_hierarchy
    if windows.on():
        return window_allocations(state, memberships, _open_window(), spent() if floors is None else floors)
    envelopes = {
        node.id: allocation.units(node.member.budget.groupTotal) for node in tree.nodes.values() if node.member.budget.groupTotal is not None
    }
    return allocation.allocate(tree, envelopes, state["overrides"], memberships, spent=spent() if floors is None else floors)


def refresh() -> dict:
    """Return a current snapshot, replacing it when shares or spend floors change.

    Shares are recomputed from current members, budgets and spend every time,
    so a restart, a spend change or a period reset is reflected. The snapshot
    object changes with accounting; keys are only written when their caps differ.
    Safe to call from worker threads: each call takes a ticket, and an older
    build finishing late never replaces a newer one.
    """
    global _snapshot
    ticket = next(_tickets)
    state = budget_store.read()
    memberships, _ = members()
    floors, bases = spent(), {}
    if windows.on():
        window_usage.flush()
        floors, bases = window_usage.floors(windows.occurrence_key())
    budgeted = budgeted_nodes(state, memberships)
    rows = allocations(state, memberships, floors=floors)
    active = participants()
    with _lock:
        current = _snapshot
        if current is not None and current["ticket"] > ticket:
            return current
        built = {"rows": rows, "budgeted": budgeted, "memberships": memberships, "participants": active, "floors": floors, "bases": bases}
        if current is not None and all(current.get(name, {}) == value for name, value in built.items()):
            current["ticket"] = ticket
            return current
        _snapshot = {"ticket": ticket, "state": state, **built}
        return _snapshot


def membership(user_id: str) -> str | None:
    """The member's group in the latest snapshot, before any change being applied."""
    snapshot = _snapshot
    return snapshot["memberships"].get(user_id) if snapshot else None


async def refresh_async() -> None:
    if enforced():
        await asyncio.to_thread(refresh)


async def pin(skipped: dict[str, str] | None = None) -> contextvars.Token | None:
    """Freeze one snapshot for the rest of the current reconciliation pass.

    ``skipped`` people (with the reason) could not be verified in this pass; their
    caps are left unchanged instead of failing the whole pass.
    """
    if not enforced():
        return None
    if _pinned.get() is not None:
        return None
    snapshot = await asyncio.to_thread(refresh)
    return _pinned.set({**snapshot, "skipped": dict(skipped)} if skipped else snapshot)


def unpin(token: contextvars.Token | None) -> None:
    if token is not None:
        _pinned.reset(token)


def _path(node: OrganizationNode) -> list[str]:
    nodes, result = settings.organization_hierarchy.nodes, []
    while node is not None:
        result.append(node.id)
        node = nodes.get(node.parent_id) if node.parent_id else None
    return result


def allowance(node: OrganizationNode, user_id: str) -> OrganizationNode:
    """Return ``node`` with ``per_user`` replaced by the user's enforced key cap."""
    if not enforced():
        return node
    snapshot = _pinned.get()
    pinned = snapshot is not None
    if snapshot is None:
        snapshot = _snapshot or refresh()
    path = _path(node)
    if not pinned and any(group not in snapshot["rows"] for group in path):
        snapshot = refresh()  # Built for an earlier hierarchy.
    if not snapshot["budgeted"].intersection(path):
        return node
    if any(group not in snapshot["rows"] for group in path):
        raise HTTPException(409, "Organization hierarchy changed during synchronization; retrying next pass")
    if user_id in snapshot.get("skipped", ()):
        raise HTTPException(409, snapshot["skipped"][user_id])
    rows, floor = snapshot["rows"], snapshot["floors"].get(user_id, 0)
    value = None  # No share and no override: perUser applies, limited by budgeted ancestors.
    if snapshot["memberships"].get(user_id) == node.id:
        value = rows[node.id]["users"].get(user_id)
    elif node.id in snapshot["budgeted"]:
        # The team splits its own budget, but the snapshot has no share for this person.
        if user_id not in snapshot["participants"] and user_id not in _marked:
            value = 0  # No sign-in or key yet: nothing is reserved.
        elif not pinned and refresh() is not snapshot:
            return allowance(node, user_id)
        else:
            # Membership changed after the snapshot was built. Never cap a
            # participant at zero: keep the key's current cap and retry.
            raise HTTPException(409, "Organization membership changed during synchronization; retrying next pass")
    if value is None and node.per_user is not None:
        value = _units(node.per_user)
    # In a budget window LiteLLM itself stops the person's own team; key caps are for the teams above.
    capping = path[1:] if windows.on() else path
    unspent = [rows[group]["unspent"] for group in capping if rows[group]["unspent"] is not None]
    if unspent and value != 0:
        # Stop at the tightest budgeted group on the path; never below spend.
        stop = floor + min(unspent)
        value = max(floor, stop if value is None else min(value, stop))
    if value is None:
        return node
    # A key's total also holds the spend of earlier budget windows.
    return replace(node, per_user=allocation.dollars(max(0, value + snapshot.get("bases", {}).get(user_id, 0))))
