"""A renamed or new group whose ID is already used by another group's team."""

import pytest

from app.config import settings
from app.services import litellm, organization_bindings as bindings, organization_retirement as retirement
from app.services import organization_store as store, organization_sync as sync
from tests.test_organization_lowest_team import native  # noqa: F401 - fixture
from tests.test_organization_team_ids import audits, leaf, tree
from tests.test_organization_team_lifecycle import fresh  # noqa: F401 - fixture

TEAM = "litegate-org-engineering-platform-team"


@pytest.fixture
def occupied(fresh, monkeypatch):  # noqa: F811
    """Returns a function that switches "Platform Team" (Bob, restricted models) to another tree."""

    async def start():
        monkeypatch.setattr(settings, "organization_hierarchy", tree(("Platform Team", "Data")))
        await sync.remember("bob", "bob@example.com", "sso", ["Platform Team"])
        fresh["teams"][TEAM]["models"] = ["gpt-bob"]
        fresh["keys"]["bob-key"] = {"token": "bob-key", "user_id": "bob", "team_id": TEAM, "max_budget": None, "budget_duration": None, "spend": 3}

    def switch(leaves=("Platform-Team", "Data"), **pinned):
        monkeypatch.setattr(settings, "organization_hierarchy", tree(leaves, **pinned))
        return leaf(leaves[0])

    return fresh, start, switch


@pytest.mark.asyncio
async def test_a_rename_to_the_same_id_keeps_the_team_its_people_and_settings(occupied):
    state, start, switch = occupied
    await start()
    node = switch()
    assert node.team_id == TEAM
    store.remember("bob", "bob@example.com", "sso", ["Platform-Team"])
    for _ in range(2):
        assert await sync.reconciliation_attempt() is True
    assert state["teams"][TEAM]["models"] == ["gpt-bob"] and state["keys"]["bob-key"]["team_id"] == TEAM
    assert store.get("bob")["sync_error"] is None and bindings.issues() == []
    assert retirement.assigned(TEAM) == node.id and len(audits("organization.team_reassigned")) == 1
    assert not audits("organization.team_deleted")


@pytest.mark.asyncio
async def test_another_group_waits_until_the_former_people_left_and_starts_without_their_settings(occupied):
    state, start, switch = occupied
    await start()
    switch()
    store.remember("dana", "dana@example.com", "sso", ["Platform-Team"])
    assert await sync.reconciliation_attempt() is True
    assert (TEAM, "dana") not in state["members"] and store.get("dana")["sync_error"]
    assert state["teams"][TEAM]["models"] == ["gpt-bob"] and state["keys"]["bob-key"]["team_id"] == TEAM
    assert any('"bob"' in issue["error"] and "renamed or removed" in issue["error"] for issue in bindings.issues())

    await sync.remember("bob", "bob@example.com", "sso", ["Data"])
    assert await sync.reconciliation_attempt() is True
    assert store.get("dana")["sync_error"] is None and (TEAM, "dana") in state["members"]
    assert (TEAM, "bob") not in state["members"] and not state["teams"][TEAM].get("models")
    assert bindings.issues() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("left", ["member", "expired key"])
async def test_unknown_people_and_keys_also_keep_the_new_group_out(occupied, left):
    state, start, switch = occupied
    await start()
    await sync.remember("bob", "bob@example.com", "sso", ["Data"])
    if left == "member":
        state["members"][(TEAM, "stranger")] = {"max_budget": None}
    else:
        state["keys"]["old"] = {"token": "old", "user_id": None, "team_id": TEAM, "expired": True}
    switch()
    store.remember("dana", "dana@example.com", "sso", ["Platform-Team"])
    assert await sync.reconciliation_attempt() is True
    assert (TEAM, "dana") not in state["members"] and state["teams"][TEAM]["models"] == ["gpt-bob"]

    # The way out for an administrator who wants the team as it is.
    switch(**{"Platform-Team": TEAM})
    assert await sync.reconciliation_attempt() is True
    assert (TEAM, "dana") in state["members"] and state["teams"][TEAM]["models"] == ["gpt-bob"]


@pytest.mark.asyncio
async def test_an_unused_replacement_does_not_remember_the_former_groups_settings(occupied):
    state, start, switch = occupied
    await start()
    await sync.remember("bob", "bob@example.com", "sso", ["Data"])
    switch()
    assert await sync.reconciliation_attempt() is True
    assert TEAM not in state["teams"]
    await sync.remember("dana", "dana@example.com", "sso", ["Platform-Team"])
    assert not state["teams"][TEAM].get("models")


@pytest.mark.asyncio
async def test_a_group_that_gives_up_its_pinned_id_to_a_new_group_keeps_its_settings(occupied):
    """Platform was pinned to the ID that the new Platform Team generates."""
    state, _, switch = occupied
    switch(("Platform", "Data"), Platform=TEAM)
    await litellm.create_team({"team_id": TEAM, "models": ["gpt-bob"]})
    await sync.remember("bob", "bob@example.com", "sso", ["Platform"])
    for _ in range(2):
        assert await sync.reconciliation_attempt() is True
    platform = switch(("Platform", "Platform Team"))
    store.remember("dana", "dana@example.com", "sso", ["Platform Team"])
    for _ in range(3):
        assert await sync.reconciliation_attempt() is True
    assert state["teams"][platform.team_id]["models"] == ["gpt-bob"]
    assert (platform.team_id, "bob") in state["members"] and (TEAM, "bob") not in state["members"]
    assert (TEAM, "dana") in state["members"] and not state["teams"][TEAM].get("models")
