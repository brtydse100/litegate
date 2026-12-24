"""People's budget amounts within configured team budgets; native enforcement remains gated."""

import asyncio
import math
from functools import partial
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictStr

from app.config import settings
from app.routers.api_actor import ApiActor, get_api_actor, record_audit
from app.services import budget_allocations as allocation, budget_native as native, budget_store as store
from app.services import budget_enforcement as enforcement, organization_access as access, organization_sync
from app.services import window_runtime as windows, window_splits, window_views

router = APIRouter(prefix="/v1/organization/budgets", tags=["organization budgets"])


class Activation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)


class UserEdit(Activation):
    amount: StrictFloat | StrictStr | None


Share = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class SplitEdit(Activation):
    window: str | None = Field(default=None, max_length=64)  # Without one: every window.
    unit: Literal["percent", "dollars"]
    shares: dict[str, Share] | None = Field(max_length=5000)  # None: a window follows "every window" again.


async def _scope(actor):
    return await access.resolve_scope(actor)


def _node(node_id, scope):
    node = settings.organization_hierarchy.nodes.get(node_id)
    if node is None or not scope.allows(node):
        raise HTTPException(404, "Organization group not found")
    return node


def _view(state, scope, actor):
    members, emails = enforcement.members()
    allocated = enforcement.allocations(state, members)
    groups = []
    for node in settings.organization_hierarchy.nodes.values():
        if not scope.allows(node):
            continue
        row = allocated[node.id]
        users = [
            {
                "user_id": user,
                "email": emails.get(user, ""),
                "allocation": _displayed(node, value),
                "override": allocation.dollars(state["overrides"][user]) if state["overrides"].get(user) is not None else None,
                "mode": ("manual" if state["overrides"].get(user) is not None else "automatic" if row["remainder"] is not None else "fixed"),
                "used": None,
                "remaining": None,
                "can_edit": scope.global_admin or user != actor.user.user_id,
            }
            for user, value in row["users"].items()
        ]
        groups.append(
            {
                "id": node.id,
                "name": node.member.name,
                "path": scope.path(node),
                "parent_id": scope.metadata(node)["parent_id"],
                "duration": node.duration,
                **{key: allocation.dollars(row[key]) if row[key] is not None else None for key in ("assigned", "allocated", "remainder")},
                "overcommitted": row["overcommitted"],
                "used": None,
                "remaining": None,
                "per_user": node.per_user,
                "users": users,
            }
        )
    applied = enforcement.enforced()
    result = {"revision": state["revision"], "mode": "enforced" if applied else "preview", "applied": applied, "pending": False, "groups": groups}
    return window_views.add(result, state, members, allocated) if windows.on() else {**result, "windows": None}


def _displayed(node, value):
    """The person's share or manual amount, or perUser without either; perUser never limits them."""
    return node.per_user if value is None else allocation.dollars(value)


async def _response(state, scope, actor):
    result = await asyncio.to_thread(_view, state, scope, actor)
    result["capability"] = await native.capabilities()
    return result


@router.get("")
async def budget_view(actor: ApiActor = Depends(get_api_actor)):
    scope = await _scope(actor)
    return await _response(await asyncio.to_thread(store.read), scope, actor)


def _limit(node, value) -> float:
    shown = _displayed(node, value)
    return math.inf if shown is None else shown


def _money(*amounts) -> list[str]:
    places = 2 if all(amount % 10_000 == 0 for amount in amounts) else 6
    return [f"${allocation.dollars(amount):,.{places}f}" for amount in amounts]


def _refuse_above_team(node, user, before, after) -> None:
    """One person's amount may not exceed the whole team's budget; amounts already above it may stay or shrink."""
    row = after[node.id]
    amount, limit = row["users"].get(user), row["assigned"]
    # Without a budget of its own (no remainder) the team sets no limit; spend already made is no new amount.
    if row["remainder"] is None or amount is None or amount <= max(limit, before[node.id]["users"].get(user) or 0):
        return
    shown, total = _money(amount, limit)
    raise HTTPException(422, f"{shown} is more than the whole budget of {node.member.name}, which is {total}. Enter {total} or less")


def _edit(revision, actor, scope, change, check=None):
    def validate(state):
        members, _ = enforcement.members()
        # People's splits may add up to more than a budget (overcommit); key caps
        # stop spend at every budgeted group on their path instead.
        before = enforcement.allocations(state, members)
        before_splits = {**state, "splits": dict(state.get("splits", {}))}
        change(state, members)
        after = enforcement.allocations(state, members)
        if windows.on() and not scope.global_admin:
            window_views.refuse_own_increase(before_splits, state, members, actor.user.user_id)
        owner_group = members.get(actor.user.user_id)
        if not scope.global_admin and owner_group and not windows.on():
            user, node = actor.user.user_id, settings.organization_hierarchy.nodes[owner_group]
            own_before, own_after = before[owner_group]["users"].get(user), after[owner_group]["users"].get(user)
            # Without a share perUser applies, or no limit: neither naming an amount there
            # nor removing a lower one may give them more.
            if (own_after or 0) > (own_before or 0) or _limit(node, own_after) > _limit(node, own_before):
                raise HTTPException(403, "A parent or system administrator must increase your personal allowance")
        if check:
            check(before, after)

    state = store.edit(revision, validate)
    if enforcement.enforced():
        enforcement.refresh()
    return state


@router.patch("/groups/{node_id}/users/{user_id}")
async def edit_override(node_id: str, user_id: str, body: UserEdit, actor: ApiActor = Depends(get_api_actor)):
    scope = await _scope(actor)
    node = _node(node_id, scope)
    if windows.on():
        raise HTTPException(409, "Budget windows are on, so people's amounts come from the team's window split")
    amount = allocation.units(body.amount) if body.amount is not None else None

    def change(state, members):
        if members.get(user_id) != node_id:
            raise HTTPException(404, "Direct organization member not found")
        state["overrides"][user_id] = amount

    state = await asyncio.to_thread(_edit, body.revision, actor, scope, change, partial(_refuse_above_team, node, user_id))
    await record_audit(actor, "organization.budget_preview", user_id, details={"revision": state["revision"], "kind": "override"})
    organization_sync.request_reconciliation()
    return await _response(state, scope, actor)


def _split_node(node_id, scope):
    node = _node(node_id, scope)
    if not windows.on():
        raise HTTPException(409, "Budget windows are not on")
    if node.id in settings.organization_hierarchy.parent_ids:
        raise HTTPException(422, f"{node.member.name} has sub-teams; split the budget of a team that has people")
    return node


async def _save_split(node, revision, actor, scope, change, details):
    def validate(state, members):
        splits = dict(state.get("splits", {}))
        splits[node.id] = change(splits.get(node.id), {user for user, group in members.items() if group == node.id})
        state["splits"] = splits

    state = await asyncio.to_thread(_edit, revision, actor, scope, validate)
    await record_audit(actor, "organization.window_split", node.id, details={"path": list(node.path), "revision": state["revision"], **details})
    organization_sync.request_reconciliation()
    return await _response(state, scope, actor)


@router.put("/groups/{node_id}/window-split")
async def save_split(node_id: str, body: SplitEdit, actor: ApiActor = Depends(get_api_actor)):
    """Save people's shares of one window's budget, or of every window without its own split."""
    scope = await _scope(actor)
    node = _split_node(node_id, scope)
    return await _save_split(
        node,
        body.revision,
        actor,
        scope,
        lambda split, members: window_splits.change(split, node, body.window, body.unit, body.shares, members),
        {"window": body.window or "every window", "unit": body.unit},
    )


@router.post("/groups/{node_id}/window-split/reset")
async def reset_split(node_id: str, body: Activation, actor: ApiActor = Depends(get_api_actor)):
    """Give everyone an equal share of every window."""
    scope = await _scope(actor)
    node = _split_node(node_id, scope)
    return await _save_split(
        node, body.revision, actor, scope, lambda split, members: {"default": {}, "windows": {}}, {"window": "every window", "unit": "equal"}
    )


@router.post("/activate")
async def activate(body: Activation, actor: ApiActor = Depends(get_api_actor)):
    scope = await _scope(actor)
    if not scope.global_admin:
        raise HTTPException(403, "System administrator access required to activate budgets")
    if (await asyncio.to_thread(store.read))["revision"] != body.revision:
        raise HTTPException(409, "Budget revision changed; reload before activation")
    await native.require_capability()
    # Deliberately no activation implementation while native guarantees remain
    # unverified. A future capability implementation must not implicitly enable it.
    raise HTTPException(503, "Strict hierarchical enforcement is not available in this release")
