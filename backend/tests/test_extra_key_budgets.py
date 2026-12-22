"""Blocked extra keys in budgets, key replacement and what people and administrators see."""

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.models import CurrentUser
from app.organization import OrganizationHierarchy
from app.routers import keys as keys_router
from app.services import budget_enforcement as enforcement, key_rotation_freeze as freeze
from app.services import litellm, organization_key_policy as key_policy, organization_personal
from app.services import organization_reports as reports, organization_store as store, organization_sync as sync, person_keys
from app.services.organization_access import GLOBAL_SCOPE, OrganizationScope
from tests.test_extra_keys import PAST, SOON, proxy  # noqa: F401 - shared fixture


# Budgets


@pytest.fixture
def team(proxy, monkeypatch):
    member = {"name": "Eng", "litellmTeamId": "eng", "userIds": ["ann", "ben"], "budget": {"groupTotal": 100, "duration": "30d"}}
    hierarchy = OrganizationHierarchy.model_validate({"levels": [{"name": "Team", "groups": [{"members": [member]}]}]})
    monkeypatch.setattr(settings, "organization_hierarchy", hierarchy)
    for name, value in {"_spent": {}, "_primed": False, "_snapshot": None, "_marked": set()}.items():
        monkeypatch.setattr(enforcement, name, value)
    for user in ("ann", "ben"):
        store.remember(user, f"{user}@example.invalid", "explicit", [])
        enforcement.mark_participant(user)
    info = {"team_info": {"team_id": "eng", "max_budget": None, "budget_duration": "30d"}, "team_memberships": []}
    monkeypatch.setattr(sync.upstream, "team_info", AsyncMock(return_value=info))
    monkeypatch.setattr(sync.upstream, "membership", lambda *_: {"user_id": "x"})
    monkeypatch.setattr(sync.upstream, "sync_root", AsyncMock(return_value=info))
    monkeypatch.setattr(sync.upstream, "sync_member", AsyncMock())
    monkeypatch.setattr(sync.discovery, "refresh", AsyncMock(return_value=set()))
    monkeypatch.setattr(litellm, "list_user_team_ids", AsyncMock(return_value=[]))
    return next(iter(hierarchy.nodes.values()))


def managed(proxy, token, user="ann", **fields):
    proxy.add(token, user, **{"team_id": "eng", "budget_duration": "30d", "max_budget": 50.0, **fields})


@pytest.mark.asyncio
async def test_one_person_with_two_keys_does_not_stop_the_team(team, proxy, monkeypatch):
    managed(proxy, "ann-1", spend=30.0)
    managed(proxy, "ann-2", spend=60.0)
    managed(proxy, "ben-1", "ben", spend=1.0)
    proxy.broken.add("ann-1")  # Blocking ann's extra key fails, so she still has two.
    proxy.keys["ann-1"]["last_active"], proxy.keys["ann-2"]["last_active"] = PAST, SOON
    await sync.reconcile()
    # Ann's caps are untouched and her 90 still counts against the team's 100.
    assert proxy.keys["ann-1"]["max_budget"] == proxy.keys["ann-2"]["max_budget"] == 50
    assert proxy.keys["ben-1"]["max_budget"] == 10
    assert store.get("ann")["sync_error"].startswith("Multiple keys require aggregate") and not store.get("ben")["sync_error"]


@pytest.mark.asyncio
async def test_the_persons_own_operation_still_refuses_two_working_keys(team, proxy):
    managed(proxy, "ann-1")
    managed(proxy, "ann-2")
    with pytest.raises(HTTPException) as error:
        await sync._synchronize_user("ann")
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_spend_on_a_blocked_extra_lowers_the_working_keys_cap(team, proxy):
    managed(proxy, "kept", spend=5.0, last_active=SOON)
    proxy.add("extra", spend=12.5)  # Made in LiteLLM: no team, no budget.
    managed(proxy, "ben-1", "ben")
    await sync.reconcile()
    assert proxy.working() == ["kept"]
    assert store.get("ann")["sync_error"] is None
    assert proxy.keys["kept"]["max_budget"] == 37.5  # Their 50 share minus 12.50.
    assert (proxy.keys["extra"]["budget_duration"], proxy.keys["extra"]["max_budget"]) == ("30d", 50)
    assert enforcement.spent()["ann"] == 17_500_000
    # A second pass has nothing left to change.
    before = copy.deepcopy(proxy.keys)
    await sync.reconcile()
    assert proxy.keys == before
    policy = await organization_personal.personal_policy(CurrentUser(user_id="ann", email="ann@example.invalid"), proxy.owned("ann"))
    assert policy["sync_error"] is None and policy["per_user"] == 37.5


def test_an_expired_keys_earlier_period_is_not_counted_again():
    old = {"spend": 5, "expires": PAST, "budget_reset_at": PAST}
    assert person_keys.period_spend([old, {"spend": 2}]) == 2
    assert person_keys.period_spend([{**old, "budget_reset_at": SOON}, {"spend": 2}]) == 7
    assert person_keys.remaining(3, [{"spend": 7}]) == 0 and person_keys.remaining(None, [{"spend": 7}]) is None


def test_a_used_up_allowance_never_leaves_the_working_key_room():
    # Together the keys spent $25.0000001 of $25; rounding to nearest gave the working key a $15 cap.
    assert person_keys.remaining(25, [{"spend": 10.0000004}]) <= 14.9999997
    assert person_keys.remaining(50, [{"spend": 12.5}]) == 37.5


@pytest.mark.asyncio
async def test_a_blocked_extra_in_a_restricted_outside_team_does_not_stop_sync(team, proxy, monkeypatch):
    monkeypatch.setattr(key_policy, "_restrictions", lambda info, user: ["models"])
    kept, extra = {"token": "kept", "team_id": "eng"}, {"token": "extra", "team_id": "outside", "blocked": True}
    assert await key_policy.guard_ancestor_restrictions(team, "ann", [kept, extra]) == []
    with pytest.raises(HTTPException, match="409"):
        await key_policy.guard_ancestor_restrictions(team, "ann", [{"token": "kept", "team_id": "outside"}])


# Replacing and creating keys


@pytest.mark.asyncio
async def test_regenerate_replaces_the_working_key_and_leaves_blocked_extras(team, proxy, monkeypatch):
    monkeypatch.setattr(settings, "key_rotation_settle_seconds", 0)
    monkeypatch.setattr(freeze, "active", set())
    managed(proxy, "kept", spend=5.0, max_budget=37.5, key_alias="old name")
    managed(proxy, "extra", spend=12.5, blocked=True, key_alias="ann's key")
    managed(proxy, "ben-1", "ben")
    extra = copy.deepcopy(proxy.keys["extra"])

    async def generate(user_id, email, team_id, *, initial_spend, key_alias, max_budget, budget_duration):
        assert key_alias not in {key["key_alias"] for key in proxy.keys.values()}  # LiteLLM aliases are unique.
        managed(proxy, "new", spend=initial_spend, max_budget=max_budget, key_alias=key_alias, created_by="default_user_id", blocked=False)
        return {"key": "new"}

    monkeypatch.setattr(sync.upstream, "generate_key", generate)
    result = await sync.rotate_key("ann", "ann@example.invalid", None, key_alias="ann's key")
    assert result["key"] == "new" and "kept" not in proxy.keys
    assert proxy.keys["extra"] == extra
    assert (proxy.keys["new"]["spend"], proxy.keys["new"]["max_budget"]) == (5, 37.5)
    assert proxy.working() == ["new"]


@pytest.mark.asyncio
async def test_a_person_with_only_blocked_keys_gets_no_fresh_key(team, proxy, monkeypatch):
    managed(proxy, "one", blocked=True)
    managed(proxy, "two", blocked=True)
    monkeypatch.setattr(sync.upstream, "generate_key", lambda *a, **k: pytest.fail("must not create a key"))
    monkeypatch.setattr(keys_router, "check_key_rate_limit", lambda user: None)
    user = CurrentUser(user_id="ann", email="ann@example.invalid")
    before = copy.deepcopy(proxy.keys)
    for attempt in (keys_router.regenerate_key, keys_router.create_key):
        with pytest.raises(HTTPException) as error:
            await attempt(user)
        assert error.value.status_code == 409
    with pytest.raises(HTTPException, match="409"):
        await sync.generate_key("ann", "ann@example.invalid", None)
    assert proxy.keys == before


@pytest.mark.asyncio
async def test_replacing_an_only_key_that_is_blocked_keeps_the_block(proxy, monkeypatch):
    proxy.add("mine", blocked=True)

    async def generate(user_id, email, team_id, **options):
        proxy.add("new", created_by="default_user_id", blocked=False)
        return {"key": "new"}

    monkeypatch.setattr(litellm, "generate_key", generate)
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy())
    await sync.rotate_key("ann", "ann@example.invalid", None, key_alias="ann's key")
    assert list(proxy.keys) == ["new"] and proxy.working() == []


# What people and administrators see


@pytest.mark.asyncio
async def test_my_key_marks_only_the_persons_own_blocked_extras(proxy):
    proxy.add("kept")
    proxy.add("extra", blocked=True)
    proxy.add("bens", "ben", blocked=True)
    body = await keys_router.list_keys(CurrentUser(user_id="ann", email="ann@example.invalid"))
    assert {key["token"]: key.get("blocked_extra", False) for key in body["keys"]} == {"kept": False, "extra": True}


@pytest.mark.asyncio
async def test_only_system_administrators_see_blocked_extra_keys(team, proxy):
    managed(proxy, "kept", last_active=SOON)
    managed(proxy, "extra")
    managed(proxy, "ben-1", "ben")
    await sync.reconcile()
    owner = OrganizationScope(roots=(team.id,))
    for report in (reports.children, reports.overview):
        assert (await report(None, GLOBAL_SCOPE) if report is reports.children else await report(GLOBAL_SCOPE))["blocked_extra_keys"] == [
            {"user_id": "ann", "keys": ["extra"]}
        ]
        assert (await report(None, owner) if report is reports.children else await report(owner))["blocked_extra_keys"] == []
    rows = (await reports.users(None, 1, 25, GLOBAL_SCOPE))["users"]
    assert [row["blocked_extra_keys"] for row in rows] == [["extra"], []]
    assert all(row["blocked_extra_keys"] == [] for row in (await reports.users(None, 1, 25, owner))["users"])


@pytest.mark.asyncio
async def test_blocking_or_unblocking_a_key_wakes_the_next_pass(proxy, monkeypatch):
    from app.routers import api_v1

    wake = AsyncMock()
    monkeypatch.setattr(sync, "request_reconciliation", lambda: wake.mock_calls.append("woken"))
    monkeypatch.setattr(api_v1, "check_key_rate_limit", lambda user: None)
    monkeypatch.setattr(api_v1.policy_schemas, "merge_settings", AsyncMock(return_value={"blocked": False}))
    proxy.add("extra", blocked=True)
    actor = api_v1.ApiActor(CurrentUser(user_id="root", email="", role="admin"))
    await api_v1.bulk_update_keys(SimpleNamespace(settings=None, keys=["extra"]), actor)
    assert wake.mock_calls == ["woken"] and proxy.working() == ["extra"]
