"""Budget previews obey delegated roots and never activate on version alone."""

from importlib import import_module, util
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.models import CurrentUser
from app.organization import OrganizationHierarchy
from app.routers.api_actor import ApiActor
from app.services import organization_access, organization_store


@pytest.fixture
def context(monkeypatch):
    tree = OrganizationHierarchy.model_validate(
        {
            "levels": [
                {
                    "name": "Division",
                    "groups": [
                        {
                            "members": [
                                {"name": "Root", "litellmTeamId": "root", "budget": {"groupTotal": 100}},
                                {"name": "Other", "litellmTeamId": "other", "budget": {"groupTotal": 20}},
                            ]
                        }
                    ],
                },
                {"name": "Team", "groups": [{"parent": "Root", "members": [{"name": "Child", "userIds": ["alice", "delegate"]}]}]},
            ]
        }
    )
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    from app.services import budget_enforcement

    # Only signed-in members (or key holders) take part in budget splits.
    for user in ("alice", "delegate"):
        organization_store.remember(user, "", "explicit", [])
        budget_enforcement.mark_participant(user)
    root = tree.roots[0]
    child = next(node for node in tree.nodes.values() if node.parent_id == root.id)
    scope = organization_access.OrganizationScope(roots=(root.id,))
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=scope))
    actor = ApiActor(CurrentUser(user_id="delegate", email="delegate@example.test", role="user", auth_source="sso"))
    return tree, root, child, actor


def router(monkeypatch):
    assert util.find_spec("app.routers.budgets") is not None, "Budget endpoints must be implemented"
    routes = import_module("app.routers.budgets")
    monkeypatch.setattr(routes.native, "capabilities", AsyncMock(return_value={"supported": False, "version": "1.98.0", "reasons": ["unverified"]}))
    return routes


@pytest.mark.asyncio
async def test_scope_hides_other_groups_and_root_envelope_cannot_be_edited(monkeypatch, context):
    tree, root, child, actor = context
    routes = router(monkeypatch)
    view = await routes.budget_view(actor)
    assert {row["id"] for row in view["groups"]} == {root.id, child.id}
    assert view["applied"] is True  # Budgets are always enforced with a hierarchy.
    root_row = next(row for row in view["groups"] if row["id"] == root.id)
    assert root_row["can_edit_envelope"] is False
    with pytest.raises(HTTPException) as denied:
        await routes.edit_envelope(root.id, routes.EnvelopeEdit(revision=0, amount=200), actor)
    assert denied.value.status_code == 403
    with pytest.raises(HTTPException) as hidden:
        await routes.edit_envelope(tree.roots[1].id, routes.EnvelopeEdit(revision=0, amount=10), actor)
    assert hidden.value.status_code == 404


@pytest.mark.asyncio
async def test_delegate_cannot_increase_own_allowance_indirectly(monkeypatch, context):
    _, root, child, actor = context
    routes = router(monkeypatch)
    with pytest.raises(HTTPException) as denied:
        await routes.edit_envelope(child.id, routes.EnvelopeEdit(revision=0, amount=40), actor)
    assert denied.value.status_code == 403
    assert (await routes.budget_view(actor))["revision"] == 0


@pytest.mark.asyncio
async def test_budget_edits_wake_the_organization_sweep(monkeypatch, context):
    tree, root, child, actor = context
    routes = router(monkeypatch)
    wake = Mock()
    monkeypatch.setattr(routes.organization_sync, "request_reconciliation", wake)
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=organization_access.GLOBAL_SCOPE))
    await routes.edit_envelope(child.id, routes.EnvelopeEdit(revision=0, amount=40), actor)
    await routes.edit_override(child.id, "alice", routes.UserEdit(revision=1, amount=0), actor)
    assert wake.call_count == 2


@pytest.mark.asyncio
async def test_admin_edit_automatic_zero_override_and_scoped_subject_validation(monkeypatch, context):
    tree, root, child, actor = context
    routes = router(monkeypatch)
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=organization_access.GLOBAL_SCOPE))
    view = await routes.edit_envelope(child.id, routes.EnvelopeEdit(revision=0, amount=40), actor)
    assert view["revision"] == 1
    view = await routes.edit_override(child.id, "alice", routes.UserEdit(revision=1, amount=0), actor)
    row = next(row for row in view["groups"] if row["id"] == child.id)
    # Unassigned people get envelope / participants; manual people their amount.
    assert {u["user_id"]: u["allocation"] for u in row["users"]} == {"alice": 0, "delegate": 20}
    assert next(u for u in row["users"] if u["user_id"] == "alice")["mode"] == "manual"
    with pytest.raises(HTTPException) as absent:
        await routes.edit_override(root.id, "alice", routes.UserEdit(revision=2, amount=1), actor)
    assert absent.value.status_code == 404
    with pytest.raises(HTTPException) as stale:
        await routes.edit_override(child.id, "alice", routes.UserEdit(revision=1, amount=None), actor)
    assert stale.value.status_code == 409


@pytest.mark.asyncio
async def test_preview_never_writes_native_policy_and_activation_stays_unavailable(monkeypatch, context):
    _, _, _, actor = context
    routes = router(monkeypatch)
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=organization_access.GLOBAL_SCOPE))
    write = AsyncMock()
    monkeypatch.setattr(routes.native, "write_amount", write)
    with pytest.raises(HTTPException) as unavailable:
        await routes.activate(routes.Activation(revision=0), actor)
    assert unavailable.value.status_code == 503
    write.assert_not_awaited()
    assert (await routes.budget_view(actor))["mode"] == "enforced"


@pytest.mark.asyncio
async def test_overcommitted_leaf_manual_amounts_are_accepted_and_flagged_in_scope_only(monkeypatch, context):
    *_, actor = context
    tree = OrganizationHierarchy.model_validate(
        {
            "levels": [
                {
                    "name": "Division",
                    "groups": [
                        {
                            "members": [
                                {"name": "Root", "litellmTeamId": "root", "budget": {"groupTotal": 100}},
                                {"name": "Other", "litellmTeamId": "other", "budget": {"groupTotal": 20}},
                            ]
                        }
                    ],
                },
                {
                    "name": "Team",
                    "groups": [
                        {"parent": "Root", "members": [{"name": "Child", "userIds": ["alice", "delegate"], "budget": {"groupTotal": 50}}]},
                        {"parent": "Other", "members": [{"name": "OtherChild", "budget": {"groupTotal": 50}}]},
                    ],
                },
            ]
        }
    )
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    root = next(node for node in tree.roots if node.member.name == "Root")
    child = next(node for node in tree.nodes.values() if node.parent_id == root.id)
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=organization_access.OrganizationScope(roots=(root.id,))))
    routes = router(monkeypatch)
    result = await routes.edit_override(child.id, "alice", routes.UserEdit(revision=0, amount=30), actor)
    assert result["revision"] == 1
    # 30 + 25 is more than the team's 50: accepted, flagged, and capped by spend instead.
    assert {row["id"] for row in result["groups"]} == {root.id, child.id}
    row = next(row for row in result["groups"] if row["id"] == child.id)
    assert row["overcommitted"] is True and row["allocated"] == 55 and row["remainder"] == -5
    assert {user["user_id"]: user["allocation"] for user in row["users"]} == {"alice": 30, "delegate": 25}
    assert next(row for row in result["groups"] if row["id"] == root.id)["overcommitted"] is False


@pytest.mark.asyncio
async def test_child_budgets_may_not_add_up_to_more_than_the_parent(monkeypatch, context):
    _, root, child, actor = context
    routes = router(monkeypatch)
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=organization_access.GLOBAL_SCOPE))

    async def edit(node, amount):
        revision = routes.store.read()["revision"]
        return await routes.edit_envelope(node.id, routes.EnvelopeEdit(revision=revision, amount=amount), actor)

    with pytest.raises(HTTPException) as raised:
        await edit(child, 150)
    assert raised.value.status_code == 422 and "$150.00" in raised.value.detail and "$100.00" in raised.value.detail
    await edit(child, 100)  # Exactly the parent's budget is fine.
    with pytest.raises(HTTPException) as lowered:  # Nor may the parent shrink below its children.
        await edit(root, 99)
    assert lowered.value.status_code == 422
    assert routes.store.read()["revision"] == 1
    with pytest.raises(HTTPException) as tiny:  # The two amounts never read as equal.
        await edit(child, "100.000001")
    assert "$100.000001" in tiny.value.detail and "$100.000000" in tiny.value.detail


@pytest.mark.asyncio
async def test_child_budgets_already_above_the_parent_are_shown_and_can_only_shrink(monkeypatch, context):
    _, root, child, actor = context
    routes = router(monkeypatch)
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=organization_access.GLOBAL_SCOPE))
    routes.store.edit(0, lambda state: state["envelopes"].update({child.id: 150_000_000}))
    rows = {row["id"]: row for row in (await routes.budget_view(actor))["groups"]}
    assert rows[root.id]["overcommitted"] is True and rows[root.id]["remainder"] == -50
    with pytest.raises(HTTPException):
        await routes.edit_envelope(child.id, routes.EnvelopeEdit(revision=1, amount=151), actor)
    await routes.edit_envelope(child.id, routes.EnvelopeEdit(revision=1, amount=120), actor)
    await routes.edit_envelope(root.id, routes.EnvelopeEdit(revision=2, amount=110), actor)


@pytest.mark.asyncio
async def test_parent_groups_have_no_per_user_rows(monkeypatch, context):
    _, root, child, actor = context
    routes = router(monkeypatch)
    view = await routes.budget_view(actor)
    rows = {row["id"]: row for row in view["groups"]}
    assert rows[root.id]["users"] == []
    assert {user["user_id"] for user in rows[child.id]["users"]} == {"alice", "delegate"}
    assert "allocation_error" not in rows[root.id]


@pytest.mark.asyncio
async def test_leaf_without_a_budget_keeps_per_user_for_people_without_an_override(monkeypatch, context):
    _, _, child, actor = context
    routes = router(monkeypatch)
    from app.services import budget_store

    budget_store.edit(0, lambda state: state["overrides"].update({"alice": 30_000_000}))
    view = await routes.budget_view(actor)
    row = next(row for row in view["groups"] if row["id"] == child.id)
    assert row["overcommitted"] is False and row["remainder"] is None
    assert {user["user_id"]: (user["allocation"], user["mode"]) for user in row["users"]} == {
        "alice": (30, "manual"),
        "delegate": (None, "fixed"),
    }


@pytest.mark.asyncio
async def test_one_person_may_not_get_more_than_the_whole_team_budget(monkeypatch, context):
    _, _, child, actor = context
    routes = router(monkeypatch)
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=organization_access.GLOBAL_SCOPE))
    limit = 100
    await routes.edit_envelope(child.id, routes.EnvelopeEdit(revision=0, amount=limit), actor)

    async def give(amount):
        revision = routes.store.read()["revision"]
        return await routes.edit_override(child.id, "alice", routes.UserEdit(revision=revision, amount=amount), actor)

    with pytest.raises(HTTPException) as refused:
        await give(limit + 1)
    assert refused.value.status_code == 422 and refused.value.detail.startswith("$101.00 is more than the whole budget of Child, which is $100.00.")
    assert routes.store.read()["overrides"] == {}
    await give(limit)
    # Saved before this rule: it may be lowered, also to an amount still above, but not raised.
    routes.store.edit(routes.store.read()["revision"], lambda state: state["overrides"].update(alice=150_000_000))
    await give(limit + 20)
    with pytest.raises(HTTPException):
        await give(limit + 30)
