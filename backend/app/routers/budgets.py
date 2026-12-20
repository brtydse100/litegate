"""Scoped, durable allocation proposals; native enforcement remains gated."""

import asyncio
import math
from functools import partial

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictStr

from app.config import settings
from app.organization import MembershipConflict
from app.routers.api_actor import ApiActor, get_api_actor, record_audit
from app.services import budget_allocations as allocation, budget_native as native, budget_store as store
from app.services import budget_enforcement as enforcement, budget_pass, organization_access as access, organization_limits
from app.services import organization_store, organization_sync

router = APIRouter(prefix="/v1/organization/budgets", tags=["organization budgets"])


class Activation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)


class EnvelopeEdit(Activation):
    amount: StrictFloat | StrictStr


class UserEdit(Activation):
    amount: StrictFloat | StrictStr | None


async def _scope(actor):
    return await access.resolve_scope(actor)


def _node(node_id, scope):
    node = settings.organization_hierarchy.nodes.get(node_id)
    if node is None or not scope.allows(node):
        raise HTTPException(404, "Organization group not found")
    return node


def _can_edit_envelope(node, scope):
    return scope.global_admin or bool(node.parent_id and scope.allows(settings.organization_hierarchy.nodes[node.parent_id]))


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
                "can_edit_envelope": _can_edit_envelope(node, scope),
                "per_user": node.per_user,
                "per_user_config": organization_limits.configured_per_user(node.id),
                "per_user_override": organization_limits.override(node.id),
                "can_edit_per_user": scope.global_admin,
                "users": users,
            }
        )
    applied = enforcement.enforced()
    return {"revision": state["revision"], "mode": "enforced" if applied else "preview", "applied": applied, "pending": False, "groups": groups}


def _displayed(node, value):
    """The person's share capped by perUser, or perUser without a share."""
    if value is None:
        return node.per_user
    if node.per_user is not None:
        return min(allocation.dollars(value), node.per_user)
    return allocation.dollars(value)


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


def _own_path(actor) -> set[str]:
    """The actor's own team and every team above it, also before they have a key."""
    identity = organization_store.get(actor.user.user_id)
    user = identity or {"groups": [], "email": actor.user.email, "auth_source": actor.user.auth_source}
    tree = settings.organization_hierarchy
    try:
        node = tree.resolve(actor.user.user_id, user["groups"], email=user["email"], source=user["auth_source"])
    except MembershipConflict:
        node = None
    if node is None and identity:
        node = tree.team_nodes.get(identity["team_id"])
    return {group.id for group in tree.lineage(node)} if node else set()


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


def _refuse_child_overcommit(before, after, scope) -> None:
    """Amounts already above a parent's budget, for example from configuration, may stay or shrink."""
    for node in allocation.raised_overcommit(settings.organization_hierarchy, before, after):
        if not scope.allows(node):
            raise HTTPException(422, "A team above this one does not have enough budget for this amount; ask a system administrator")
        total, limit = _money(after[node.id]["allocated"], after[node.id]["assigned"])
        raise HTTPException(
            422,
            f"Child teams of {node.member.name} would have {total} in budgets, more than its {limit}. Lower a child budget or raise {node.member.name}'s first",
        )


def _edit(revision, actor, scope, change, check=None):
    def validate(state):
        members, _ = enforcement.members()
        # People's splits may add up to more than a budget (overcommit); key caps
        # stop spend at every budgeted group on their path instead. Child teams' may not.
        before = enforcement.allocations(state, members)
        change(state, members)
        after = enforcement.allocations(state, members)
        # Their key also stops at these teams' remaining money, so a raise lifts their cap now or later.
        if not scope.global_admin and any(after[group]["assigned"] > before[group]["assigned"] for group in _own_path(actor)):
            raise HTTPException(403, "A parent or system administrator must increase the budget of a team you belong to")
        owner_group = members.get(actor.user.user_id)
        if not scope.global_admin and owner_group:
            user, node = actor.user.user_id, settings.organization_hierarchy.nodes[owner_group]
            own_before, own_after = before[owner_group]["users"].get(user), after[owner_group]["users"].get(user)
            # Without a share perUser applies, or no limit: neither naming an amount there
            # nor removing a lower one may give them more.
            if (own_after or 0) > (own_before or 0) or _limit(node, own_after) > _limit(node, own_before):
                raise HTTPException(403, "A parent or system administrator must increase your personal allowance")
        if check:
            check(before, after)
        _refuse_child_overcommit(before, after, scope)

    state = store.edit(revision, validate)
    if enforcement.enforced():
        enforcement.refresh()
    return state


@router.patch("/groups/{node_id}")
async def edit_envelope(node_id: str, body: EnvelopeEdit, actor: ApiActor = Depends(get_api_actor)):
    scope = await _scope(actor)
    node = _node(node_id, scope)
    if not _can_edit_envelope(node, scope):
        raise HTTPException(
            403, "Only a parent or system administrator can change this team's assigned budget; redistribute it among members or child teams"
        )
    amount = allocation.units(body.amount)
    state = await asyncio.to_thread(_edit, body.revision, actor, scope, lambda state, members: state["envelopes"].update({node_id: amount}))
    # Money may have moved between groups: apply every decrease before any raise.
    budget_pass.mark_cross_group_edit()
    budget_pass.settle_soon()
    await record_audit(actor, "organization.budget_preview", node_id, details={"revision": state["revision"], "kind": "envelope"})
    organization_sync.request_reconciliation()
    return await _response(state, scope, actor)


@router.patch("/groups/{node_id}/users/{user_id}")
async def edit_override(node_id: str, user_id: str, body: UserEdit, actor: ApiActor = Depends(get_api_actor)):
    scope = await _scope(actor)
    node = _node(node_id, scope)
    amount = allocation.units(body.amount) if body.amount is not None else None

    def change(state, members):
        if members.get(user_id) != node_id:
            raise HTTPException(404, "Direct organization member not found")
        state["overrides"][user_id] = amount

    state = await asyncio.to_thread(_edit, body.revision, actor, scope, change, partial(_refuse_above_team, node, user_id))
    await record_audit(actor, "organization.budget_preview", user_id, details={"revision": state["revision"], "kind": "override"})
    organization_sync.request_reconciliation()
    return await _response(state, scope, actor)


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
