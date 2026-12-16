"""Budget splits, overcommit, spend floors, and durable concurrent edits."""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module, util

import pytest
from fastapi import HTTPException


@pytest.mark.parametrize("value", ["1e999999", "1e-999999999", "1.000000000000000000000000000000001"])
def test_decimal_extremes_cannot_overflow_or_round_into_an_allocation(value):
    from app.services import budget_allocations

    with pytest.raises(HTTPException) as invalid:
        budget_allocations.units(value)
    assert invalid.value.status_code == 422


from app.organization import OrganizationHierarchy


@pytest.fixture
def tree():
    return OrganizationHierarchy.model_validate(
        {
            "levels": [
                {"name": "Division", "groups": [{"members": [{"name": "Root", "litellmTeamId": "root"}]}]},
                {"name": "Team", "groups": [{"parent": "Root", "members": [{"name": "Child"}]}]},
            ]
        }
    )


def module(name):
    assert util.find_spec(f"app.services.{name}") is not None, f"{name} must be implemented"
    return import_module(f"app.services.{name}")


def test_parent_splits_among_children_and_leaf_splits_equally_with_manual_overrides(tree):
    allocation = module("budget_allocations")
    root, child = tree.nodes.values()
    result = allocation.allocate(
        tree,
        {root.id: 100, child.id: 90},
        {"manual": 10, "zero": 0},
        {"manual": child.id, "zero": child.id, "auto1": child.id, "auto2": child.id},
    )
    # Parents have no people; their budget is split among child groups.
    assert result[root.id]["users"] == {}
    assert result[root.id]["allocated"] == 90 and result[root.id]["remainder"] == 10
    # Unassigned people get envelope // participants, manual people their amount.
    assert result[child.id]["users"] == {"auto1": 22, "auto2": 22, "manual": 10, "zero": 0}
    assert result[child.id]["overcommitted"] is False


def test_overcommit_is_accepted_for_children_and_leaf_manual_amounts(tree):
    allocation = module("budget_allocations")
    root, child = tree.nodes.values()
    result = allocation.allocate(tree, {root.id: 100, child.id: 150}, {"a": 120}, {"a": child.id, "b": child.id})
    assert result[root.id]["overcommitted"] is True and result[root.id]["remainder"] == -50
    assert result[child.id]["users"] == {"a": 120, "b": 75}
    assert result[child.id]["overcommitted"] is True


def test_shares_never_fall_below_spend_and_subtree_spend_is_summed(tree):
    allocation = module("budget_allocations")
    root, child = tree.nodes.values()
    result = allocation.allocate(tree, {root.id: 100, child.id: 40}, {"a": 5}, {"a": child.id, "b": child.id}, spent={"a": 8, "b": 30})
    assert result[child.id]["users"] == {"a": 8, "b": 30}
    assert result[child.id]["spent"] == 38 and result[child.id]["unspent"] == 2
    assert result[root.id]["spent"] == 38 and result[root.id]["unspent"] == 62


def test_leaf_without_budget_keeps_per_user_for_unassigned_people(tree):
    allocation = module("budget_allocations")
    root, child = tree.nodes.values()
    result = allocation.allocate(tree, {}, {"a": 7}, {"a": child.id, "b": child.id})
    assert result[child.id]["users"] == {"a": 7, "b": None}
    assert result[child.id]["remainder"] is None and result[child.id]["unspent"] is None


def test_precision_and_nonfinite_amounts_are_rejected():
    allocation = module("budget_allocations")
    assert allocation.units("1.000001") == 1000001
    for value in ["0.0000001", "NaN", "Infinity", "-1", True]:
        with pytest.raises(HTTPException):
            allocation.units(value)


def test_concurrent_revision_allows_only_one_writer_and_preserves_restart():
    store = module("budget_store")

    def update(value):
        try:
            return store.edit(0, lambda state: state["envelopes"].update({"root": value}))["revision"]
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(update, [10, 20]))
    assert sorted(results) == [1, 409]
    assert store.read()["revision"] == 1
    assert store.read()["envelopes"]["root"] in {10, 20}


def test_spend_observation_survives_transfer_and_rejects_stale_period():
    store = module("budget_store")
    store.observe("period-a", [{"user_id": "alice", "node_id": "old", "spent": 30}])
    store.observe("period-a", [{"user_id": "alice", "node_id": "new", "spent": 5}])
    assert store.reservations("period-a", {"alice": "new"}) == {"old": 30}
    assert store.reservations("period-b", {"alice": "new"}) == {}
    store.observe("period-a", [{"user_id": "alice", "node_id": "old", "spent": 10}])
    assert store.reservations("period-a", {}) == {"old": 30, "new": 5}


def test_a_child_without_a_budget_counts_with_the_budgets_below_it():
    allocation = module("budget_allocations")
    levels = [
        {"name": "Company", "groups": [{"members": [{"name": "Top", "litellmTeamId": "top"}]}]},
        {"name": "Area", "groups": [{"parent": "Top", "members": [{"name": "Mid"}]}]},
        {"name": "Team", "groups": [{"parent": "Mid", "members": [{"name": "A"}, {"name": "B"}]}]},
    ]
    nested = OrganizationHierarchy.model_validate({"levels": levels})
    top, mid, a, b = nested.nodes.values()
    before = allocation.allocate(nested, {top.id: 100, a.id: 60, b.id: 40}, {}, {})
    after = allocation.allocate(nested, {top.id: 100, a.id: 60, b.id: 41}, {}, {})
    assert before[top.id]["allocated"] == 100 and after[top.id]["allocated"] == 101
    assert allocation.raised_overcommit(nested, before, after) == [top]
    assert allocation.raised_overcommit(nested, after, before) == []
