"""Bulk-read organization passes against a real LiteLLM: same key facts as per-person reads, and drift is still repaired."""

import asyncio
import os
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import budget_enforcement, extra_keys, key_listing, litellm, litellm_client, litellm_snapshot
from app.services import organization_bindings, organization_client as upstream, organization_retirement
from app.services import organization_store as store, organization_sync as sync

pytestmark = pytest.mark.skipif(os.environ.get("RUN_LITELLM_INTEGRATION") != "1", reason="requires the opt-in LiteLLM integration stack")

# Kept before the autouse fixture turns bulk reads off.
OWNED_KEYS, LOAD_TEAMS = key_listing.owned_keys, litellm_snapshot.load_teams
PEOPLE = 6


@pytest_asyncio.fixture
async def organization(monkeypatch):
    """Six synthetic people with one key each, settled in one team below a parent team."""
    prefix = f"bulk-{uuid4().hex[:10]}"
    people, parent, team = [f"{prefix}-{number}" for number in range(PEOPLE)], f"{prefix}-parent", f"{prefix}-team"
    root = {"name": parent, "litellmTeamId": parent, "budget": {"duration": "30d"}}
    leaf = {"name": team, "litellmTeamId": team, "userIds": people, "budget": {"groupTotal": 60}}
    levels = [{"name": "Parent", "groups": [{"members": [root]}]}, {"name": "Team", "groups": [{"parent": parent, "members": [leaf]}]}]
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate({"levels": levels}))
    monkeypatch.setattr(key_listing, "owned_keys", OWNED_KEYS)
    monkeypatch.setattr(extra_keys, "key_listing", key_listing)
    monkeypatch.setattr(organization_bindings, "litellm_snapshot", litellm_snapshot)
    monkeypatch.setattr(litellm_snapshot, "load_teams", LOAD_TEAMS)
    for attribute, value in {"_spent": {}, "_snapshot": None, "_marked": set()}.items():
        monkeypatch.setattr(budget_enforcement, attribute, value)
    sent = []

    async def record(request: httpx.Request):
        sent.append((request.method, request.url.path, dict(request.url.params)))

    await litellm_client.start_client()
    litellm_client._shared_client.event_hooks["request"].append(record)
    tokens = {}
    try:
        await litellm.create_team({"team_id": parent, "team_alias": parent})
        for user_id in people:
            await litellm.create_user(user_id, f"{user_id}@example.invalid")
            created = await litellm.generate_key(user_id, initial_spend=0.5)
            tokens[user_id] = (await litellm.list_user_keys(user_id))[0]["token"] if created else None
            store.remember(user_id, f"{user_id}@example.invalid", "explicit", [])
        await sync.reconcile()
        await sync.reconcile()
        assert {store.get(user_id)["sync_error"] for user_id in people} == {None}
        sent.clear()
        yield people, parent, team, tokens, sent
    finally:
        for user_id in people:
            for key in await litellm.list_user_keys(user_id):
                await litellm.delete_key(key["token"])
        async with litellm_client.client() as client:
            await client.post("/user/delete", json={"user_ids": people})  # Answers with a bare count.
        for team_id in (team, parent):
            if await litellm.get_team(team_id):
                await litellm.delete_team(team_id)
        await litellm_client.close_client()


@pytest.mark.asyncio
async def test_an_unchanged_pass_writes_nothing_and_reads_nobody_individually(organization):
    people, _, _, tokens, sent = organization
    await litellm.update_key(tokens[people[0]], {"spend": 3.25})
    sent.clear()
    await sync.reconcile()
    assert [request for request in sent if request[0] != "GET"] == []
    assert [request for request in sent if request[2].get("user_id") in people] == []
    assert budget_enforcement.spent()[people[0]] == 3_250_000


@pytest.mark.asyncio
async def test_the_bulk_listing_agrees_with_per_person_reads(organization):
    people, _, team, tokens, _ = organization
    await litellm.update_key(tokens[people[0]], {"blocked": True, "spend": 4.5, "metadata": {"note": "kept"}})
    await litellm.update_key(tokens[people[1]], {"duration": "1s"})
    await asyncio.sleep(3)  # Expired by the time it is listed.
    listing = await key_listing.owned_keys(1000)
    fields = ("token", "user_id", "team_id", "key_alias", "spend", "max_budget", "budget_duration", "blocked", "metadata", "created_by")
    for user_id in people:
        single = await litellm.list_user_keys(user_id)
        bulk = listing[user_id]
        assert [{field: key[field] for field in fields} for key in bulk] == [{field: key[field] for field in fields} for key in single]
        for field in ("expires", "budget_reset_at"):
            assert [extra_keys.person_keys.parsed(key[field]) for key in bulk] == [extra_keys.person_keys.parsed(key[field]) for key in single]


@pytest.mark.asyncio
async def test_manual_litellm_changes_are_repaired_by_the_next_pass(organization):
    people, parent, team, tokens, _ = organization
    raised, moved, left, in_parent, personal, member = people
    await litellm.update_key(tokens[raised], {"max_budget": 999})
    for user_id in (moved, in_parent):  # As versions up to 3.0 left people.
        await litellm.add_team_member(parent, user_id)
    await litellm.update_key(tokens[moved], {"team_id": parent})
    await upstream.request("POST", "/user/update", payload={"user_id": personal, "max_budget": 5})
    await upstream.request("POST", "/team/member_update", payload={"team_id": team, "user_id": member, "max_budget_in_team": 5})
    await litellm.update_team(team, {"max_budget": 5})
    await sync.reconcile()
    await organization_retirement.empty_parent_teams()
    info = await upstream.team_info(team)
    assert info["team_info"]["max_budget"] is None and upstream.member_budget(info, member)["per_user"] is None
    assert not organization_retirement.member_ids(await upstream.team_info(parent))
    assert (await litellm.list_user_keys(in_parent))[0]["token"] == tokens[in_parent]  # Leaving a parent keeps the key.
    assert (await litellm.get_user(personal))["user_info"]["max_budget"] is None
    for user_id in (raised, moved):
        key = await litellm.get_key_info(tokens[user_id])
        assert (key["team_id"], key["max_budget"]) == (team, 10)
    # LiteLLM deletes a person's team keys with the membership; only the membership comes back.
    await litellm.remove_team_member(team, left)
    await sync.reconcile()
    assert upstream.is_member(await upstream.team_info(team), left)
