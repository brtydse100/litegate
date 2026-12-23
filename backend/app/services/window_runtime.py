"""Whether budget windows are on, which schedule applies, and each team's amounts.

Windows need a LiteLLM that supports scheduled team budgets
(BerriAI/litellm#56337). LiteGate tests the feature once per start with a
temporary team. With support, windows replace ``groupTotal``, ``perUser`` and
``duration``; without it the window settings are ignored and those apply.

LiteLLM enforces each team's own window budget. LiteGate enforces parent teams'
windows and people's splits through key caps (``budget_enforcement``).
"""

import asyncio
import logging
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException

from app.budget_windows import SCHEDULE_PREFIX, BudgetWindows, Occurrence
from app.config import settings
from app.organization import OrganizationNode
from app.services import budget_allocations as allocation, litellm, organization_client as upstream, window_store as store, window_usage

# LiteLLM's answer to a team request it understood but does not support.
_REJECTED = ("LiteLLM team operation returned 400", "LiteLLM team operation returned 422")
_logger = logging.getLogger(__name__)
# Whether LiteLLM answered the feature test since LiteGate started.
_checked = False
# The schedule in use: a changed one waits until the open window of the previous one ends.
_active: BudgetWindows | None = None
_until: datetime | None = None
# Whether LiteGate ever wrote window budgets to LiteLLM teams, so it may remove them.
_applied = False


def clock() -> datetime:
    return datetime.now(timezone.utc)


def configured() -> BudgetWindows | None:
    return settings.budget_windows if settings.organization_hierarchy.levels else None


def on() -> bool:
    return settings.organization_hierarchy.windowed


def load() -> None:
    """At startup: restore the last known answer, schedule and spend, before any synchronization."""
    global _checked, _active, _until, _applied
    store.create_tables()
    window_usage.load()
    saved = store.load()
    _checked, _active, _until, _applied = False, None, None, bool(saved.get("applied"))
    if settings.budget_windows and not settings.organization_hierarchy.levels:
        _logger.warning("budgetWindows has no effect without organizationHierarchy")
    if configured() is None:
        store.save(schedule=None, until=None)
    elif saved.get("supported"):
        _turn_on(saved)


def _turn_on(saved: dict) -> None:
    global _active, _until
    config, now = configured(), clock()
    _active, _until = config, None
    previous = BudgetWindows.model_validate(saved["schedule"]) if saved.get("schedule") else None
    if previous is not None and not previous.same_schedule(config):
        open_now = previous.occurrence(now)
        until = datetime.fromisoformat(saved["until"]) if saved.get("until") else open_now.end if open_now else None
        if until is not None and until.timestamp() > now.timestamp():
            _active, _until = previous, until
            _logger.info("The changed budget window schedule applies from %s, when the open window ends", until.isoformat())
    store.save(schedule=_active.model_dump(), until=_until.isoformat() if _until else None)
    _set_hierarchy(True)


def _set_hierarchy(windowed: bool) -> None:
    from app.services import budget_enforcement, budget_pass

    if settings.organization_hierarchy.windowed != windowed:
        settings.organization_hierarchy = settings.organization_hierarchy.with_windows(windowed)
        budget_enforcement.forget_snapshot()
        budget_pass.mark_unverified()  # Every budget changed: decreases come first again.


def pending() -> bool:
    """Whether LiteLLM still has to answer the feature test; meanwhile its last known answer applies."""
    return configured() is not None and not _checked


async def check() -> None:
    """Test LiteLLM once per start."""
    global _checked
    if not pending():
        return
    supported = await _probe()
    if supported is None:
        return
    _checked = True
    if supported:
        if not on():
            _turn_on(await asyncio.to_thread(store.load))
        _logger.info("Budget windows are on: LiteLLM supports scheduled team budgets")
    else:
        _set_hierarchy(False)
        await asyncio.to_thread(store.save, schedule=None, until=None)
        _warn_ignored()
    await asyncio.to_thread(store.save, supported=supported)


def recheck() -> None:
    """LiteLLM did not keep a window budget: test it again before the next pass."""
    global _checked
    _checked = False


def _warn_ignored() -> None:
    tree = settings.organization_hierarchy
    open_ended = [
        "/".join(node.path)
        for node in tree.nodes.values()
        if node.id not in tree.parent_ids and node.per_user is None and all(item.member.budget.groupTotal is None for item in tree.lineage(node))
    ]
    _logger.warning(
        "This LiteLLM does not support scheduled team budgets, so budgetWindows is ignored; groupTotal and perUser apply.%s",
        f" Teams without any budget limit: {', '.join(open_ended)}" if open_ended else "",
    )


async def _delete_probe(team_id: str) -> None:
    try:
        await litellm.delete_team(team_id)
    except HTTPException as exc:
        if not str(exc.detail).startswith("LiteLLM team operation returned 404"):
            _logger.warning("Could not delete the temporary team %s; retrying at the next check: %s", team_id, exc.detail)
            return
    await asyncio.to_thread(store.save, probe=None)


async def _probe() -> bool | None:
    """Whether LiteLLM keeps a scheduled team budget; None when it could not answer."""
    config = configured()
    name = config.ordered[0]
    left_over = (await asyncio.to_thread(store.load)).get("probe")
    if left_over:
        await _delete_probe(left_over)
    team_id = f"litegate-window-probe-{uuid4().hex[:12]}"
    await asyncio.to_thread(store.save, probe=team_id)
    request = {"team_id": team_id, "team_alias": team_id, "budget_limits": [{"max_budget": 0, "schedule": config.schedule(name)}]}
    try:
        await litellm.create_team(request)
    except HTTPException as exc:
        if str(exc.detail).startswith(_REJECTED):
            await asyncio.to_thread(store.save, probe=None)
            return False
        _logger.warning("Could not test LiteLLM for scheduled team budgets; retrying in a minute: %s", exc.detail)
        return None
    try:
        info = await upstream.team_info(team_id)
        return any(label == config.label(name) for label in _enforced(info.get("team_info") or {}))
    except HTTPException as exc:
        _logger.warning("Could not read LiteLLM's scheduled team budget; retrying in a minute: %s", exc.detail)
        return None
    finally:
        await _delete_probe(team_id)


def schedule(now: datetime | None = None) -> BudgetWindows:
    """The schedule that applies now; a changed one starts when the open window has ended."""
    global _active, _until
    if _until is not None and (now or clock()).timestamp() >= _until.timestamp():
        _active, _until = configured(), None
        store.save(schedule=_active.model_dump(), until=None)
    return _active or configured()


def occurrence(now: datetime | None = None) -> Occurrence | None:
    now = now or clock()
    return schedule(now).occurrence(now)


def occurrence_key() -> str:
    current = occurrence()
    return current.key if current else ""


def seconds_to_edge() -> float:
    """How long until amounts change; infinite while windows are off."""
    if not on():
        return float("inf")
    now = clock()
    # Just past the edge, so the pass sees the new window.
    return (schedule(now).next_edge(now).timestamp() - now.timestamp()) + 0.5


def budget(node: OrganizationNode, name: str) -> tuple[float | None, str | None]:
    """A team's amount in one window (None is unlimited) and whether it is its own or the default."""
    own = node.member.budget.windows
    if name in own:
        return (None if own[name] == "unlimited" else own[name]), "own"
    if node.id in settings.organization_hierarchy.parent_ids:
        return None, None
    return schedule().windows[name].budget, "default"


def open_budget(node: OrganizationNode) -> float | None:
    current = occurrence()
    return budget(node, current.window)[0] if current else None


def envelopes(name: str | None) -> dict[str, int]:
    """Every team's limited amount in one window, in micro-dollars."""
    if name is None:
        return {}
    amounts = {node.id: budget(node, name)[0] for node in settings.organization_hierarchy.nodes.values()}
    return {node_id: allocation.units(amount) for node_id, amount in amounts.items() if amount is not None}


def _scheduled(entry: dict) -> bool:
    return entry.get("schedule") is not None or str(entry.get("budget_duration") or "").startswith(SCHEDULE_PREFIX)


def _entries(team: dict) -> list[dict]:
    entries = team.get("budget_limits")
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def unscheduled(team: dict) -> list[dict]:
    """The team's budget limits that are not windows."""
    return [entry for entry in _entries(team) if not _scheduled(entry)]


def _enforced(team: dict) -> dict[str, float | None]:
    return {str(entry.get("budget_duration") or ""): entry.get("max_budget") for entry in _entries(team) if _scheduled(entry)}


def team_changes(node: OrganizationNode, team: dict) -> dict:
    """What makes LiteLLM enforce exactly this team's window budgets; empty when it already does."""
    if not on() and not _applied:
        return {}
    config, wanted = schedule() if on() else None, {}
    if config is not None and node.id not in settings.organization_hierarchy.parent_ids:
        amounts = {name: budget(node, name)[0] for name in config.ordered}
        wanted = {name: amount for name, amount in amounts.items() if amount is not None}
    if _enforced(team) == {config.label(name): amount for name, amount in wanted.items()}:
        return {}
    kept = [{key: value for key, value in entry.items() if value is not None} for entry in unscheduled(team)]
    return {"budget_limits": kept + [{"max_budget": amount, "schedule": config.schedule(name)} for name, amount in wanted.items()]}


async def mark_applied() -> None:
    global _applied
    if not _applied:
        await asyncio.to_thread(store.save, applied=True)
        _applied = True


def personal(node: OrganizationNode, user_id: str, spend: float, cap: float | None) -> dict:
    """One person's limit and spend in the open window, from their key's running total."""
    now = clock()
    current = occurrence(now)
    used, base = window_usage.current(user_id, _floor(spend), current.key if current else "")
    edge = current.end if current else next((item.start for item in schedule(now).upcoming(now)), None)
    return {
        "per_user": None if cap is None else max(0.0, allocation.dollars(_floor(cap) - base)),
        "spend": allocation.dollars(used),
        "window": {
            "name": current.window if current else None,
            "until": edge.isoformat() if edge else None,
            "team_budget": budget(node, current.window)[0] if current else None,
        },
    }


def personal_spend(user_id: str, spend: float) -> float:
    return allocation.dollars(window_usage.current(user_id, _floor(spend), occurrence_key())[0])


def _floor(value: float) -> int:
    from app.services import budget_enforcement

    return budget_enforcement._units(value)
