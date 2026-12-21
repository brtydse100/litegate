"""Key caps stop spend at every budgeted team on a person's path."""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import budget_enforcement as enforcement, budget_pass, budget_store, litellm, organization_store as store, organization_sync as sync


@pytest.fixture
def org(monkeypatch):
    tree = OrganizationHierarchy.model_validate(
        {
            "levels": [
                {"name": "Division", "groups": [{"members": [{"name": "Root", "litellmTeamId": "root", "budget": {"groupTotal": 100}}]}]},
                {
                    "name": "Team",
                    "groups": [
                        {
                            "parent": "Root",
                            "members": [
                                {"name": "LeafA", "litellmTeamId": "a", "userIds": ["ann", "ben"], "ssoGroups": ["a"], "budget": {"groupTotal": 80}},
                                {"name": "LeafB", "litellmTeamId": "b", "userIds": ["cat"], "ssoGroups": ["b"]},
                            ],
                        }
                    ],
                },
            ]
        }
    )
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    monkeypatch.setattr(enforcement, "_spent", {})
    monkeypatch.setattr(enforcement, "_primed", True)
    monkeypatch.setattr(enforcement, "_snapshot", None)
    monkeypatch.setattr(enforcement, "_marked", set())
    for user in ("ann", "ben", "cat"):
        store.remember(user, f"{user}@example.invalid", "explicit", [])
        enforcement.mark_participant(user)
    return tree


def caps(**spend) -> tuple:
    for user, value in spend.items():
        enforcement.observe_spend(user, value)
    enforcement.refresh()
    return tuple(sync.resolve_identity(store.get(user)).per_user for user in ("ann", "ben", "cat"))


def test_unbudgeted_leaf_is_capped_by_its_budgeted_parent(org):
    # LeafA splits 80 equally; LeafB has no budget but stops at Root's 100.
    assert caps() == (40, 40, 100)


def test_cap_stops_at_the_leaf_remaining(org):
    # ann spent 70 of LeafA's 80: ben may only spend the 10 that is left.
    assert caps(ann=70) == (70, 10, 30)


def test_cap_stops_at_an_ancestor_remaining(org):
    # cat spent 85 of Root's 100: LeafA still has 80 but Root only 15 left.
    assert caps(cat=85) == (15, 15, 100)


def test_cap_never_falls_below_spend(org):
    # Root is overspent between passes: nobody may spend more, nobody is cut below spend.
    assert caps(ann=30, cat=90) == (30, 0, 90)


def test_an_exhausted_budget_never_reopens_a_key_by_rounding(org):
    # Spend finer than a micro-dollar: a cap above it would admit one more request every pass.
    assert caps(cat=100.0000001)[2] <= 100.0000001


def test_an_exhausted_per_user_limit_never_reopens_a_key_by_rounding(org, monkeypatch):
    leaf = next(node for node in org.nodes.values() if node.team_id == "b")
    monkeypatch.setitem(org.nodes, leaf.id, replace(leaf, per_user=25))
    assert caps(cat=25.0000001)[2] == 25


@pytest.mark.asyncio
async def test_a_member_with_conflicting_mappings_does_not_fail_the_pass(org, monkeypatch):
    store.remember("eve", "eve@example.invalid", "sso", ["a", "b"])  # Two leaves: a conflict.
    keys = {
        user: {"token": f"{user}-key", "user_id": user, "team_id": team, "spend": 0, "max_budget": 100}
        for user, team in (("ann", "a"), ("ben", "a"), ("cat", "b"), ("eve", "a"))
    }
    listing = AsyncMock(side_effect=lambda user: [keys[user]])
    update = AsyncMock(side_effect=lambda token, changes: keys[token.removesuffix("-key")].update(changes))
    monkeypatch.setattr(litellm, "list_user_keys", listing)
    monkeypatch.setattr(litellm, "update_key", update)
    monkeypatch.setattr(litellm, "get_key_info", AsyncMock(side_effect=lambda token: keys[token.removesuffix("-key")]))
    operation = AsyncMock(return_value="done")
    assert await budget_pass.full_pass(operation) == "done"
    # Everyone else's caps were lowered; eve's key was neither read nor changed.
    assert [keys[user]["max_budget"] for user in ("ann", "ben", "cat", "eve")] == [40, 40, 100, 100]
    assert "eve" not in [call.args[0] for call in listing.await_args_list]


def unlist_ann(monkeypatch, org):
    store.synced("ann", "a", {})
    data = org.model_dump()
    data["levels"][1]["groups"][0]["members"][0]["userIds"] = ["ben"]
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate(data))


def others() -> tuple:
    enforcement.refresh()
    return tuple(sync.resolve_identity(store.get(user)).per_user for user in ("ben", "cat"))


def test_removing_a_person_raises_nobody_elses_cap(org, monkeypatch):
    assert caps(ann=40, ben=10)[1:] == (40, 50)
    unlist_ann(monkeypatch, org)
    assert others() == (40, 50)


def test_conflicting_groups_raise_nobody_elses_cap(org):
    assert caps(ann=40, ben=10)[1:] == (40, 50)
    store.synced("ann", "a", {})
    data = settings.organization_hierarchy.model_dump()
    data["levels"][1]["groups"][0]["members"][0]["userIds"] = ["ben"]
    settings.organization_hierarchy = OrganizationHierarchy.model_validate(data)
    store.remember("ann", "ann@example.invalid", "sso", ["a", "b"])
    assert others() == (40, 50)


@pytest.mark.asyncio
async def test_a_removed_person_counts_until_their_key_stops_and_their_spend_resets(org, monkeypatch):
    caps(ann=40, ben=10)
    unlist_ann(monkeypatch, org)
    key = {"token": "k", "user_id": "ann", "team_id": "a", "spend": 45, "max_budget": 40, "blocked": False}
    monkeypatch.setattr(litellm, "list_user_keys", AsyncMock(side_effect=lambda user: [dict(key)]))
    await budget_pass.observe_unplaced(store.list_identities())
    assert others() == (35, 45)
    key["blocked"] = True
    await budget_pass.observe_unplaced(store.list_identities())
    assert others() == (35, 45)
    key["spend"] = 0
    await budget_pass.observe_unplaced(store.list_identities())
    assert others() == (80, 90)


def test_a_person_removed_together_with_their_team_still_counts_above_it(org, monkeypatch):
    caps(ann=40, ben=10)
    store.synced("ann", "a", sync.policy(sync.resolve_identity(store.get("ann"))))
    data = org.model_dump()
    members = data["levels"][1]["groups"][0]["members"]
    members[1]["userIds"] = ["cat", "ben"]
    members.pop(0)
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate(data))
    assert others() == (60, 50)


def test_people_share_a_team_budget_until_it_is_used_up(org):
    """Amounts may add up to more than the team's budget, so others can use an absent person's part."""
    store.remember("dan", "dan@example.invalid", "sso", ["a"])
    enforcement.mark_participant("dan")
    budget_store.edit(0, lambda state: state.update(overrides=dict.fromkeys(("ann", "ben", "dan"), 56_000_000)))

    def team(**spend):
        caps(**spend)
        return tuple(sync.resolve_identity(store.get(user)).per_user for user in ("ann", "ben", "dan"))

    assert team() == (56, 56, 56)
    assert team(ann=40, ben=40) == (40, 40, 0)  # LeafA's configured 80 used: dan waits for the reset.
    assert team(ann=0, ben=0) == (56, 56, 56)
