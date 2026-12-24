"""Large organizations: scoped budget passes, cached reads and configured per-user limits."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from app.config import settings
from app.main import app
from app.models import CurrentUser
from app.organization import OrganizationHierarchy
from app.routers import budgets
from app.routers.api_actor import ApiActor, get_api_actor
from app.routers.team_policy_context import decorate_team
from app.services import budget_enforcement, budget_pass, budget_store, litellm, litellm_client, organization_client as upstream
from app.services import organization_reports as reports, organization_store as store, organization_sync as sync
from tests.test_budget_enforcement import join, org  # noqa: F401 - fixture


def key(user, team):
    return {"token": f"key-{user}", "user_id": user, "team_id": team, "spend": 0, "max_budget": 0}


@pytest.fixture
def reads(monkeypatch):
    """Record whose keys a pass reads; ann, ben and cat are in eng, dan in sales."""
    teams = {"ann": "eng", "ben": "eng", "cat": "eng", "dan": "sales"}
    seen = []

    async def keys(user):
        seen.append(user)
        return [key(user, teams[user])] if user in teams else []

    monkeypatch.setattr(litellm, "list_user_keys", keys)
    monkeypatch.setattr(litellm, "update_key", AsyncMock())
    monkeypatch.setattr(litellm, "get_key_info", AsyncMock(return_value=None))
    return teams, seen


@pytest.mark.asyncio
async def test_an_operation_reads_only_the_members_of_its_groups(org, reads, monkeypatch):
    org()
    join("ann", "ben", "cat", "dan")
    teams, seen = reads
    budget_pass.mark_clean(budget_pass.generation())

    @budget_pass.serialized
    async def operation(user_id):
        return user_id

    assert await operation("dan") == "dan"
    assert set(seen) == {"dan"}
    # Until a full pass verified everyone, as after a restart, every member is read first.
    seen.clear()
    monkeypatch.setattr(budget_pass, "_generation", budget_pass.generation() + 1)
    await operation("dan")
    assert set(seen) == set(teams)


@pytest.mark.asyncio
async def test_a_key_left_in_another_group_brings_that_group_into_the_pass(org, reads, monkeypatch):
    org()
    join("ann", "ben", "cat", "dan")
    teams, seen = reads
    teams["dan"] = "eng"  # dan's key still sits in Engineering
    budget_pass.mark_clean(budget_pass.generation())

    @budget_pass.serialized
    async def operation(user_id):
        return user_id

    await operation("dan")
    assert {"ann", "ben", "cat", "dan"} <= set(seen)


@pytest.mark.asyncio
async def test_groups_run_in_parallel_but_one_group_runs_one_operation_at_a_time(org, reads):
    org()
    join("ann", "ben", "cat", "dan")
    budget_pass.mark_clean(budget_pass.generation())
    inside, release, order = asyncio.Event(), asyncio.Event(), []

    @budget_pass.serialized
    async def operation(user_id):
        order.append(user_id)
        if user_id == "ann":
            inside.set()
            await release.wait()
        return user_id

    first = asyncio.create_task(operation("ann"))
    await asyncio.wait_for(inside.wait(), 2)
    # Sales is independent of Engineering and finishes while ann's pass is open.
    assert await asyncio.wait_for(operation("dan"), 2) == "dan"
    same_group = asyncio.create_task(operation("ben"))
    await asyncio.sleep(0.05)
    assert "ben" not in order
    release.set()
    await asyncio.wait_for(asyncio.gather(first, same_group), 2)
    assert order == ["ann", "dan", "ben"]


@pytest.mark.asyncio
async def test_a_returning_member_signs_in_without_a_budget_pass(org, monkeypatch):
    org()
    join("ann", "ben")
    node = sync.resolve_identity(store.get("ann"))
    store.synced("ann", node.team_id, sync.policy(node))
    slow = AsyncMock(return_value=node)
    monkeypatch.setattr(sync, "_synchronize_user", slow)
    assert (await sync.synchronize_user("ann")).id == node.id
    slow.assert_not_awaited()
    # A new participant changes ann's share, so the next sign-in applies it.
    join("cat")
    await sync.synchronize_user("ann")
    slow.assert_awaited_once_with("ann")


@pytest.mark.asyncio
async def test_team_reads_are_shared_within_a_step_until_something_is_written(monkeypatch):
    calls = []

    def handle(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"team_info": {"team_id": "eng"}})

    pooled = httpx.AsyncClient(transport=httpx.MockTransport(handle), event_hooks={"request": [litellm_client._forget_on_write]})
    monkeypatch.setattr(litellm_client, "_shared_client", pooled)
    try:
        with litellm_client.team_cache():
            await upstream.team_info("eng")
            await upstream.team_info("eng")
            await upstream.request("POST", "/team/member_update", payload={})
            await upstream.team_info("eng")
        await upstream.team_info("eng")
    finally:
        await pooled.aclose()
    assert [call for call in calls if call[1] == "/team/info"] == [("GET", "/team/info")] * 3


@pytest.mark.asyncio
async def test_overview_reuses_team_status_for_a_minute(org, monkeypatch):
    org()
    info = AsyncMock(return_value={"team_info": {"max_budget": None, "budget_duration": None, "spend": 2}})
    monkeypatch.setattr(upstream, "team_info", info)
    await reports.overview()
    await reports.overview()
    assert info.await_count == len(settings.organization_hierarchy.nodes)


def nested(owner: str | None = None) -> OrganizationHierarchy:
    owners = [owner] if owner else []
    return OrganizationHierarchy.model_validate(
        {
            "levels": [
                {
                    "name": "Division",
                    "groups": [
                        {"members": [{"name": "Engineering", "litellmTeamId": "eng", "owners": owners, "budget": {"perUser": 50, "groupTotal": 500}}]}
                    ],
                },
                {
                    "name": "Team",
                    "groups": [{"parent": "Engineering", "members": [{"name": "Apps", "litellmTeamId": "apps", "userIds": ["alice", *owners]}]}],
                },
            ]
        }
    )


@pytest.fixture
def limits(monkeypatch):
    tree = nested()
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    monkeypatch.setattr(budgets.native, "capabilities", AsyncMock(return_value={"supported": False, "version": None, "reasons": []}))
    store.remember("alice", "alice@example.invalid", "explicit", [])
    ids = {node.team_id: node.id for node in tree.nodes.values()}
    actor = {"value": ApiActor(CurrentUser(user_id="root", email="root@example.invalid", role="admin", auth_source="sso"))}
    app.dependency_overrides[get_api_actor] = lambda: actor["value"]
    yield ids, actor
    app.dependency_overrides.pop(get_api_actor, None)


def per_user(user="alice"):
    return sync.resolve_identity(store.get(user)).per_user


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@pytest.mark.asyncio
async def test_per_user_applies_only_where_configured_and_cannot_be_changed_in_the_portal(limits):
    ids, _ = limits
    assert settings.organization_hierarchy.nodes[ids["eng"]].per_user == 50
    # Apps sets no perUser and no longer inherits Engineering's.
    assert settings.organization_hierarchy.nodes[ids["apps"]].per_user is None
    async with client() as http:
        removed = await http.patch(f"/api/v1/organization/groups/{ids['apps']}/per-user", json={"amount": "30"})
        assert removed.status_code in (404, 405)
        view = (await http.get("/api/v1/organization/budgets")).json()
    apps = next(group for group in view["groups"] if group["id"] == ids["apps"])
    assert apps["per_user"] is None
    assert not {"per_user_config", "per_user_override", "can_edit_per_user", "can_edit_envelope"} & apps.keys()
    team = decorate_team({"team_id": "apps"})
    assert (team["organization_node_id"], team["organization_per_user"]) == (ids["apps"], None)
    assert "organization_per_user_override" not in team


def test_startup_drops_budgets_and_limits_saved_in_the_portal(limits, caplog):
    ids, _ = limits
    budget_store.edit(
        budget_store.read()["revision"], lambda state: state.update(envelopes={ids["eng"]: 900_000_000}, per_user={ids["apps"]: 12_000_000})
    )
    with caplog.at_level("WARNING"):
        budget_enforcement.drop_portal_budgets()
    state = budget_store.read()
    assert state["envelopes"] == {} and "per_user" not in state  # The empty entry keeps a rollback working.
    assert "groupTotal of Engineering saved in the portal (900.0); the configured value applies: 500" in caplog.text
    assert "perUser of Engineering/Apps saved in the portal (12.0); the configured value applies: None" in caplog.text
    revision = state["revision"]
    budget_enforcement.drop_portal_budgets()  # Nothing left: no new revision.
    assert budget_store.read()["revision"] == revision


def test_startup_warns_about_a_per_user_limit_that_applies_to_nobody(limits, caplog):
    with caplog.at_level("WARNING"):
        budget_enforcement.warn_unused_limits()
    # Only Engineering: Apps has people, and sets no limit.
    assert [record.getMessage().split(" limits nobody")[0] for record in caplog.records] == ["The perUser of Engineering"]
