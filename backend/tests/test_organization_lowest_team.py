"""Real team ownership and per-key allowance contracts for the combined hierarchy."""

import json

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import litellm, litellm_client, organization_reports as reports, organization_retirement
from app.services import organization_store as store, organization_sync as sync
from tests.test_organization_config import example


@pytest_asyncio.fixture
async def native(monkeypatch, tmp_path):
    tree = OrganizationHierarchy.model_validate(example())
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "native.db"))
    from app.services import database as database_service

    database_service.initialize()
    sync._locks.clear()
    state = {
        "teams": {"engineering": {"team_id": "engineering", "max_budget": 5000, "budget_duration": "30d", "spend": 5}},
        "keys": {
            "key-old": {"token": "key-old", "user_id": "alice", "team_id": "engineering", "max_budget": None, "budget_duration": None, "spend": 42}
        },
        "members": {},
        "user_budget": 25,
        "calls": [],
        "ignore_key_budget": False,
    }

    def handle(request):
        path = request.url.path
        data = json.loads(request.content) if request.content else {}
        state["calls"].append((request.method, path, data))
        team_id = data.get("team_id") or request.url.params.get("team_id")
        if path == "/v2/team/list":
            team = state["teams"].get(team_id)
            return httpx.Response(200, json={"teams": [team] if team else [], "total": int(team is not None), "total_pages": 1})
        if path == "/team/new":
            state["teams"][team_id] = {**data, "spend": 0}
            return httpx.Response(200, json=data)
        if path == "/team/update":
            state["teams"][team_id].update(data)
            return httpx.Response(200, json=state["teams"][team_id])
        if path == "/team/member_add":
            state["members"].setdefault((team_id, data["member"]["user_id"]), {"max_budget": 30, "rpm_limit": 10})
            return httpx.Response(200, json={})
        if path == "/team/member_update":
            limits = {field: data[field] for field in ("rpm_limit", "tpm_limit", "allowed_models") if field in data}
            state["members"].setdefault((team_id, data["user_id"]), {}).update(max_budget=data["max_budget_in_team"], **limits)
            return httpx.Response(200, json=data)
        if path == "/team/list":
            owner = request.url.params.get("user_id")
            return httpx.Response(200, json=[{"team_id": tid} for tid, member in state["members"] if member == owner])
        if path == "/team/info":
            if team_id not in state["teams"]:
                return httpx.Response(404, json={"detail": "Team not found"})
            members = [
                {"user_id": owner, "spend": 42, "litellm_budget_table": budget} for (tid, owner), budget in state["members"].items() if tid == team_id
            ]
            if state.get("bad_member_record") and members:
                members = [{"user_id": "alice", **state["bad_member_record"]}]
            return httpx.Response(
                200,
                json={
                    "team_info": {
                        **state["teams"][team_id],
                        "members_with_roles": [{"user_id": "default_user_id", "user_email": None, "role": "admin"}]
                        + [{"user_id": item["user_id"], "role": "user"} for item in members]
                        + state.get("roster_only", {}).get(team_id, []),
                    },
                    "team_memberships": members,
                    # As in LiteLLM: no count, and expired keys are left out.
                    "keys": [key for key in state["keys"].values() if key["team_id"] == team_id and not key.get("expired")][:1],
                },
            )
        if path == "/team/member_delete":
            state["members"].pop((team_id, data["user_id"]), None)
            return httpx.Response(200, json={})
        if path == "/team/delete":
            for deleted in data["team_ids"]:
                state["teams"].pop(deleted)
            return httpx.Response(200, json={})
        if path == "/user/info":
            owner = request.url.params.get("user_id")
            return httpx.Response(
                200,
                json={
                    "user_id": owner,
                    "user_info": {"max_budget": state["user_budget"]},
                    "keys": [key for key in state["keys"].values() if key["user_id"] == owner],
                },
            )
        if path == "/user/update":
            state["user_budget"] = data["max_budget"]
            return httpx.Response(200, json=data)
        if path == "/key/info":
            return httpx.Response(200, json={"info": state["keys"].get(request.url.params["key"])})
        if path == "/key/update":
            changes = {key: value for key, value in data.items() if key != "key" and not (key == "max_budget" and state["ignore_key_budget"])}
            state["keys"][data["key"]].update(changes)
            if data["key"] == "key-new" and state.get("corrupt_new_owner"):
                state["keys"]["key-new"]["user_id"] = "another-owner"
            return httpx.Response(200, json=state["keys"][data["key"]])
        if path == "/key/list":
            owner = request.url.params.get("user_id")
            keys = [key for key in state["keys"].values() if (not team_id or key["team_id"] == team_id) and (not owner or key["user_id"] == owner)]
            return httpx.Response(200, json={"keys": keys, "total_count": len(keys), "current_page": 1, "total_pages": 1})
        if path == "/key/generate":
            state["keys"]["key-new"] = {"token": "key-new", "spend": data.get("spend", 0), **data}
            if state.get("corrupt_new_owner"):
                state["keys"]["key-new"]["max_budget"] = 5
            return httpx.Response(200, json={"key": "key-new", "user_id": data["user_id"]})
        if path == "/key/delete":
            for key in data["keys"]:
                state["keys"].pop(key, None)
            return httpx.Response(200, json={})
        raise AssertionError(f"Unexpected upstream path: {path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        monkeypatch.setattr(litellm_client, "_shared_client", client)
        yield tree, state


def test_each_level_has_a_distinct_stable_team_and_deepest_match_owns_the_key():
    tree = OrganizationHierarchy.model_validate(example())
    leaf = tree.resolve("alice", ["squad1"])
    middle = tree.nodes[leaf.parent_id]
    root = tree.nodes[middle.parent_id]
    assert len({root.team_id, middle.team_id, leaf.team_id}) == 3
    assert all(tree.is_managed_team(node.team_id) for node in tree.nodes.values())


@pytest.mark.asyncio
async def test_ancestor_key_migrates_to_lowest_team_without_resetting_spend(native):
    tree, state = native
    node = await sync.remember("alice", "alice@example.com", "sso", ["engineers", "digital", "squad1"])
    key = state["keys"]["key-old"]
    assert key["team_id"] == tree.resolve("alice", ["squad1"]).team_id == node.team_id
    assert key["max_budget"] == 100
    assert key["budget_duration"] == "30d"
    assert key["spend"] == 42
    assert state["user_budget"] is None
    assert state["members"][(node.team_id, "alice")]["max_budget"] is None
    assert state["members"][(node.team_id, "alice")]["rpm_limit"] == 10
    await sync.reconcile()
    assert state["teams"]["engineering"]["max_budget"] is None
    assert state["teams"]["engineering"]["spend"] == 5


@pytest.mark.asyncio
async def test_key_budget_must_be_verified_before_individual_user_caps_are_removed(native):
    _, state = native
    state["ignore_key_budget"] = True
    with pytest.raises(HTTPException):
        await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    assert state["user_budget"] == 25
    assert not any(path == "/user/update" for _, path, _ in state["calls"])


@pytest.mark.asyncio
async def test_unmanaged_sibling_credential_is_protected_before_allowance_removal(native):
    _, state = native
    state["teams"]["manual"] = {"team_id": "manual", "max_budget": None}
    state["keys"]["foreign"] = {"token": "foreign", "user_id": "alice", "team_id": "manual", "max_budget": None, "spend": 0}
    # Enforced budgets support one key, so a second credential fails closed.
    with pytest.raises(HTTPException) as error:
        await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    assert error.value.status_code == 409
    assert (state["keys"]["foreign"]["team_id"], state["keys"]["key-old"]["team_id"]) == ("manual", "engineering")
    assert state["keys"]["key-old"]["spend"] == 42
    assert state["user_budget"] == 25


@pytest.mark.asyncio
async def test_new_key_and_rotation_use_lowest_team_and_carry_key_spend(native):
    tree, state = native
    await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    state["keys"].clear()  # An enforced budget supports one key at a time.
    result = await sync.generate_key("alice", "alice@example.com", "engineering", initial_spend=42)
    new = state["keys"][result["key"]]
    assert new["team_id"] == tree.resolve("alice", ["squad1"]).team_id
    assert new["max_budget"] == 100
    assert new["spend"] == 42


@pytest.mark.asyncio
async def test_parent_spend_sums_each_descendant_team_once(native):
    tree, state = native
    await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    leaf = tree.resolve("alice", ["squad1"])
    middle = tree.nodes[leaf.parent_id]
    # A parent team left by an earlier version, until it is empty and deleted.
    state["teams"][middle.team_id] = {"team_id": middle.team_id, "max_budget": None, "budget_duration": None, "spend": 7}
    organization_retirement.mark_created(middle.team_id, middle.id)
    state["teams"][leaf.team_id]["spend"] = 11
    # Provision unrelated zero-spend groups without introducing duplicate spends.
    await sync.reconcile()
    groups = {tuple(group["path"]): group for group in (await reports.overview())["groups"]}
    assert groups[("Engineering",)]["group_spend"] == 23
    assert groups[("Engineering", "Digital")]["group_spend"] == 18
    assert groups[("Engineering", "Digital", "squad1")]["group_spend"] == 11
    assert groups[("Engineering",)]["group_total"] == 5000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "record", [{"budget_id": "hidden", "litellm_budget_table": None}, {"litellm_budget_table": {}}, {"litellm_budget_table": []}]
)
async def test_incomplete_member_budget_verification_keeps_the_personal_cap(native, record):
    _, state = native
    state["bad_member_record"] = record
    with pytest.raises(HTTPException):
        await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    assert state["user_budget"] == 25
    assert store.get("alice")["sync_error"]


@pytest.mark.asyncio
# Engineering's groupTotal (5000) stops spend on every key below it, even an unlimited perUser.
@pytest.mark.parametrize("group, allowance", [("squad1", 100), ("squad2", 50), ("unlimited", 5000), ("blocked", 0)])
async def test_inherited_null_and_zero_allowances_are_applied_to_keys(native, group, allowance):
    tree, state = native
    await sync.remember("alice", "alice@example.com", "sso", [group])
    assert state["keys"]["key-old"]["max_budget"] == allowance
    assert state["keys"]["key-old"]["team_id"] == tree.resolve("alice", [group]).team_id


@pytest.mark.asyncio
async def test_unknown_root_credential_prevents_removal_of_its_existing_shared_cap(native):
    _, state = native
    state["keys"]["unknown"] = {
        "token": "unknown",
        "user_id": "external-owner",
        "team_id": "engineering",
        "max_budget": None,
        "budget_duration": None,
        "spend": 3,
    }
    await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    await sync.reconcile()
    assert state["teams"]["engineering"]["max_budget"] == 5000
    assert state["keys"]["unknown"]["max_budget"] is None


@pytest.mark.asyncio
async def test_allowance_only_edits_preserve_key_spend_and_reset_window(native):
    tree, state = native
    node = tree.resolve("alice", ["squad1"])
    state["keys"]["key-old"].update(team_id=node.team_id, max_budget=50, budget_duration="30d", budget_reset_at="2026-11-01T00:00:00Z")
    await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    updates = [data for _, path, data in state["calls"] if path == "/key/update"]
    assert updates == [{"key": "key-old", "max_budget": 100}]
    assert state["keys"]["key-old"]["budget_reset_at"] == "2026-11-01T00:00:00Z"
    assert state["keys"]["key-old"]["spend"] == 42


@pytest.mark.asyncio
async def test_wrong_owner_after_upstream_default_correction_revokes_the_undelivered_key(native):
    _, state = native
    await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    state["corrupt_new_owner"] = True
    with pytest.raises(HTTPException):
        await sync.generate_key("alice", "alice@example.com", None, initial_spend=42)
    assert "key-new" not in state["keys"]
    assert "key-old" in state["keys"]


@pytest.mark.asyncio
async def test_concurrent_creation_does_not_issue_two_unique_keys(native):
    import asyncio

    _, state = native
    state["keys"].clear()
    await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    results = await asyncio.gather(*(sync.generate_key("alice", "alice@example.com", None) for _ in range(2)), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert sum(isinstance(result, HTTPException) and result.status_code == 409 for result in results) == 1
    assert sum(path == "/key/generate" for _, path, _ in state["calls"]) == 1


def moved_events() -> list[dict]:
    from app.services import local_users

    with local_users.connect() as db:
        rows = db.execute("SELECT target, details_json FROM audit_events WHERE action='organization.key_moved'").fetchall()
    return [{"target": row["target"], **json.loads(row["details_json"])} for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize("restriction", [{"models": ["approved-model"]}, {"blocked": True}, {"rpm_limit": 10}, {"tpm_limit": 100}])
async def test_keys_leave_a_managed_team_with_restrictions_and_the_move_is_audited(native, restriction):
    tree, state = native
    state["teams"]["engineering"].update(restriction)
    state["keys"]["key-old"]["key_alias"] = "laptop"
    node = await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    assert state["keys"]["key-old"]["team_id"] == node.team_id
    (event,) = moved_events()
    assert event == {
        "target": "alice",
        "key_alias": "laptop",
        "from_team": "engineering",
        "to_team": node.team_id,
        "path": list(node.path),
        "settings_no_longer_applied": sorted(restriction),
    }
    assert "key-old" not in json.dumps(event)


@pytest.mark.asyncio
@pytest.mark.parametrize("restriction", [{"models": ["approved-model"]}, {"blocked": True}, {"rpm_limit": 10}, {"tpm_limit": 100}])
async def test_unmanaged_source_restrictions_block_the_move_with_the_exact_settings(native, restriction):
    _, state = native
    state["teams"]["legacy"] = {"team_id": "legacy", "team_alias": "Legacy", "max_budget": None, "spend": 0, **restriction}
    state["keys"]["key-old"]["team_id"] = "legacy"
    with pytest.raises(HTTPException) as error:
        await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    assert error.value.status_code == 409
    detail = error.value.detail
    assert '"Legacy" (legacy) is not managed by LiteGate' in detail and f"sets {next(iter(restriction))}," in detail
    assert "should remove these settings from team" in detail
    assert store.get("alice")["sync_error"] == detail
    assert state["keys"]["key-old"]["team_id"] == "legacy"
    assert state["user_budget"] == 25
    assert not any(path == "/key/update" and "team_id" in data for _, path, data in state["calls"])
    assert moved_events() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("restriction", [{"allowed_models": ["approved-model"]}, {"rpm_limit": 0}, {"budget_id": "linked"}])
async def test_source_member_restrictions_must_be_verified_before_moving_a_key(native, restriction):
    tree, state = native
    state["members"][("engineering", "alice")] = {"max_budget": 25}
    state["bad_member_record"] = {"litellm_budget_table": {"max_budget": 25}, **restriction}
    if "budget_id" in restriction:
        state["bad_member_record"]["litellm_budget_table"] = None
        with pytest.raises(HTTPException):
            await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
        assert state["keys"]["key-old"]["team_id"] == "engineering"
        assert state["user_budget"] == 25
        return
    # A verified member control in a managed team is reported, not a blocker.
    from app.services import organization_key_policy as key_policy

    (move,) = await key_policy.guard_ancestor_restrictions(tree.resolve("alice", ["squad1"]), "alice", [state["keys"]["key-old"]])
    assert (move["from_team"], move["dropped"]) == ("engineering", sorted(restriction))


@pytest.mark.asyncio
async def test_uncapped_roster_only_source_member_can_migrate_to_the_lowest_team(native):
    tree, state = native
    state["roster_only"] = {"engineering": [{"user_id": "alice", "role": "user"}]}
    await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    assert state["keys"]["key-old"]["team_id"] == tree.resolve("alice", ["squad1"]).team_id


@pytest.mark.asyncio
@pytest.mark.parametrize("rpm", [0, 120])
async def test_roster_only_source_default_member_rate_limits(native, rpm):
    tree, state = native
    state["roster_only"] = {"engineering": [{"user_id": "alice", "role": "user"}]}
    state["teams"]["engineering"]["team_member_budget_table"] = {"max_budget": None, "rpm_limit": rpm}
    await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    assert state["keys"]["key-old"]["team_id"] == tree.resolve("alice", ["squad1"]).team_id
    assert moved_events()[0]["settings_no_longer_applied"] == ["rpm_limit"]


@pytest.mark.asyncio
async def test_a_team_removed_from_helm_is_deleted_once_its_moved_member_left(native):
    from app.services import organization_retirement as retirement

    _, state = native
    # "legacy" was an explicit litellmTeamId group before Helm moved alice to squad1.
    retirement.mark_managed(["legacy"])
    state["teams"]["legacy"] = {"team_id": "legacy", "max_budget": None, "spend": 0, "models": ["old-model"]}
    state["members"][("legacy", "alice")] = {"max_budget": None}
    state["keys"]["key-old"]["team_id"] = "legacy"
    store.remember("alice", "alice@example.com", "sso", ["squad1"])
    store.synced("alice", "legacy", {})
    assert await retirement.retirement_reason("legacy") == "local_identity_reference"

    node = await sync.remember("alice", "alice@example.com", "sso", ["squad1"])
    assert store.get("alice")["team_id"] == node.team_id and store.get("alice")["sync_error"] is None
    assert ("legacy", "alice") not in state["members"]
    assert moved_events()[0]["settings_no_longer_applied"] == ["models"]
    assert {"team_id": "legacy", "status": "deleted"} in await retirement.retire_removed_teams()
    assert "legacy" not in state["teams"]


@pytest.mark.asyncio
async def test_reconciliation_remembers_explicit_hierarchy_teams_for_later_cleanup(native):
    from app.services import organization_retirement as retirement

    await sync.reconcile()
    assert "engineering" in retirement.owned_teams()
    assert await retirement.retire_removed_teams() == []
    assert "engineering" in native[1]["teams"]
