"""Leaving parent and earlier teams never costs a key and never stops the pass."""

import pytest
from fastapi import HTTPException

from app.config import settings
from app.services import litellm, organization_key_policy as key_policy, organization_retirement
from app.services import organization_store as store, organization_sync as sync
from tests.test_unchanged_sync import PEOPLE, gateway, settle, tree  # noqa: F401


@pytest.mark.asyncio
async def test_one_failed_removal_does_not_stop_the_others_or_the_pass(gateway, monkeypatch):
    await settle(gateway)
    gateway.roster["dept"] = list(PEOPLE)
    remove = litellm.remove_team_member

    async def flaky(team_id, user_id):
        if user_id == "ann":  # Removed by a sign-in at the same moment.
            raise HTTPException(502, "LiteLLM team operation returned 400: User not found in team")
        if user_id == "ben":
            raise HTTPException(502, "LiteLLM team operation returned 500")
        return await remove(team_id, user_id)

    monkeypatch.setattr(litellm, "remove_team_member", flaky)
    assert await sync.reconciliation_attempt() is True
    assert gateway.roster["dept"] == ["ann", "ben"]


@pytest.mark.asyncio
async def test_a_leftover_limit_record_in_a_parent_team_is_left_alone(gateway):
    """LiteLLM answers "not found" for it every time, so it is not a membership to remove."""
    await settle(gateway)
    gateway.caps["dept", "ann"] = 5
    assert await sync.reconciliation_attempt() is True
    assert gateway.writes() == []


@pytest.mark.asyncio
async def test_people_with_a_synchronization_error_leave_a_parent_team_unless_their_key_is_there(gateway):
    await settle(gateway)
    gateway.roster["dept"] = ["ann", "ben"]
    gateway.keys["ben-second"] = gateway.key("ben", "dept", token="ben-second")
    for user in ("ann", "ben"):
        store.failed(user, "Multiple keys require aggregate enforcement")
    await organization_retirement.empty_parent_teams()
    assert gateway.roster["dept"] == ["ben"] and "ben-second" in gateway.keys


@pytest.mark.asyncio
async def test_a_key_created_in_an_old_team_during_the_pass_is_kept_and_moved_by_the_next(gateway, monkeypatch):
    await settle(gateway)
    gateway.roster["dept"].append("ann")
    monkeypatch.setattr(settings, "organization_hierarchy", tree({"groupTotal": 100, "perUser": 40}))
    normalize = key_policy.normalize_individual_caps

    async def create_meanwhile(node, user_id, keys):
        await normalize(node, user_id, keys)
        if user_id == "ann" and "ann-late" not in gateway.keys:
            gateway.keys["ann-late"] = gateway.key("ann", "dept", token="ann-late", spend=2.0)

    monkeypatch.setattr(key_policy, "normalize_individual_caps", create_meanwhile)
    await sync.reconcile()
    assert "ann" in gateway.roster["dept"] and gateway.keys["ann-late"]["spend"] == 2.0
    assert sync.settled(store.get("ann")) is None  # Tried again by the next pass.
    for _ in range(2):
        await sync.reconcile()
    assert "ann" not in gateway.roster["dept"]
    assert gateway.keys["ann-late"]["team_id"] == "eng" and gateway.keys["ann-late"]["spend"] == 2.0
    assert sync.settled(store.get("ann")) is not None


@pytest.mark.asyncio
async def test_people_leave_a_pinned_parent_team_but_unknown_members_and_kept_keys_stay(gateway):
    """Earlier versions put everyone in every team above theirs."""
    await settle(gateway)
    gateway.roster["dept"] = [*PEOPLE, "stranger"]
    gateway.keys["cat-second"] = gateway.key("cat", "dept", token="cat-second")
    await organization_retirement.empty_parent_teams()
    # LiteLLM deletes a removed member's keys in that team, so cat stays until the key has moved.
    assert gateway.roster == {"dept": ["cat", "stranger"], "eng": ["ann", "ben"], "ops": ["cat", "dan"]}
    del gateway.keys["cat-second"]
    await organization_retirement.empty_parent_teams()
    assert gateway.roster["dept"] == ["stranger"]
    assert {path for path, _ in gateway.writes()} == {"/team/member_delete"}
    assert [key["max_budget"] for key in gateway.keys.values()] == [50] * 4


@pytest.mark.asyncio
async def test_a_parent_team_that_sign_in_settings_name_keeps_its_people(gateway, monkeypatch):
    await settle(gateway)
    gateway.roster["dept"] = list(PEOPLE)
    monkeypatch.setattr(settings, "sso_default_team_id", "dept")
    await organization_retirement.empty_parent_teams()
    assert gateway.roster["dept"] == list(PEOPLE)


@pytest.mark.asyncio
async def test_someone_who_could_not_leave_yet_still_names_their_group(gateway):
    """Their stored group is how a replaced team's limits and a removed group's spend are found."""
    await settle(gateway)
    gateway.roster["ops"].append("ann")
    store.synced("ann", "ops", {"node_id": "before"})
    gateway.fail.add("/team/member_delete")
    await sync.reconcile()
    identity = store.get("ann")
    assert "ann" in gateway.roster["ops"] and sync.settled(identity) is None
    assert {key: identity["policy"][key] for key in ("node_id", "parent_id")} == {
        key: sync.policy(sync.resolve_identity(identity))[key] for key in ("node_id", "parent_id")
    }
    gateway.fail.clear()
    await sync.reconcile()
    assert "ann" not in gateway.roster["ops"] and sync.settled(store.get("ann")) is not None


def test_a_leftover_limit_record_does_not_keep_an_empty_team():
    info = {"team_info": {"team_id": "t", "members_with_roles": []}, "team_memberships": [{"user_id": "ann"}], "keys": []}
    assert organization_retirement._remote_reason("t", info) == "empty"


def test_teams_named_with_surrounding_spaces_are_still_protected(monkeypatch):
    monkeypatch.setattr(settings, "sso_default_team_id", " root ")
    monkeypatch.setattr(settings, "key_team_id", None)
    monkeypatch.setattr(settings, "oidc_group_team_mapping", {"a": ["mapped "]})
    assert organization_retirement.external_team_ids() == {"root", "mapped"}
