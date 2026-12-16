"""Ownership is evidence of creation, and cleanup deletes only verified-empty managed teams."""

import asyncio
from importlib import import_module, util
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import litellm, local_users, organization_client as upstream
from app.services import organization_store as store
from app.services import organization_retirement  # Bind settings before configuration reload tests.
from tests.test_organization_config import example


# LiteLLM adds the account behind its master key to every team it creates.
ADMIN = {"user_id": "default_user_id", "user_email": None, "role": "admin"}
NO_KEYS = {"keys": [], "total_count": 0, "current_page": 1, "total_pages": 0}


@pytest.fixture
def retirement(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "retirement.db"))
    local_users.init_db()
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate(example()))
    monkeypatch.setattr(organization_retirement, "_reported", {})
    monkeypatch.setattr(litellm, "delete_team", AsyncMock())
    monkeypatch.setattr(
        upstream,
        "team_info",
        AsyncMock(return_value={"team_info": {"team_id": "removed", "members_with_roles": [ADMIN]}, "team_memberships": [], "keys": []}),
    )
    monkeypatch.setattr(upstream, "request", AsyncMock(return_value=NO_KEYS))


@pytest.mark.asyncio
async def test_unowned_adopted_team_never_becomes_cleanup_candidate(monkeypatch, retirement):
    assert util.find_spec("app.services.organization_retirement") is not None, "Owned team retirement service is required"
    service = import_module("app.services.organization_retirement")
    monkeypatch.setattr(litellm, "get_team", AsyncMock(return_value={"team_id": "engineering"}))
    await upstream.sync_root(settings.organization_hierarchy.roots[0])
    assert service.owned_teams() == []
    assert await service.retire_removed_teams() == []
    litellm.delete_team.assert_not_awaited()


@pytest.mark.asyncio
async def test_only_confirmed_creation_is_marked_owned(monkeypatch, retirement):
    service = import_module("app.services.organization_retirement")
    monkeypatch.setattr(litellm, "get_team", AsyncMock(return_value=None))

    async def create(payload):
        return payload

    monkeypatch.setattr(litellm, "create_team", create)
    await upstream.sync_root(settings.organization_hierarchy.roots[0])
    assert service.owned_teams() == ["engineering"]


@pytest.mark.asyncio
async def test_empty_owned_removed_team_is_deleted_and_forgotten(monkeypatch, retirement):
    service = import_module("app.services.organization_retirement")
    service.mark_managed(["removed"])
    result = await service.retire_removed_teams()
    assert result == [{"team_id": "removed", "status": "deleted"}]
    litellm.delete_team.assert_awaited_once_with("removed")
    assert service.owned_teams() == []
    with local_users.connect() as db:
        assert db.execute("SELECT count(*) FROM audit_events WHERE action='organization.team_deleted'").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_without_configured_groups_nothing_is_deleted(monkeypatch, retirement):
    service = import_module("app.services.organization_retirement")
    service.mark_managed(["removed"])
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy())
    result = await service.retire_removed_teams()
    assert result == [{"team_id": "removed", "status": "review_required", "reason": "empty"}]
    litellm.delete_team.assert_not_awaited()


@pytest.mark.asyncio
async def test_sso_mapped_team_reference_is_not_a_retirement_candidate(monkeypatch, retirement):
    service = import_module("app.services.organization_retirement")
    service.mark_managed(["removed"])
    monkeypatch.setattr(settings, "oidc_group_team_mapping", {"removed-group": "removed"})

    assert "removed-group" not in service.configured_team_ids()
    assert await service.retirement_reason("removed") == "configured_reference"
    assert await service.retire_removed_teams() == []
    assert "removed" not in [call.args[0] for call in upstream.team_info.await_args_list]
    litellm.delete_team.assert_not_awaited()
    with local_users.connect() as db:
        assert db.execute("SELECT count(*) FROM audit_events WHERE action='organization.retirement'").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_repeated_passes_audit_a_candidate_only_when_its_reason_changes(monkeypatch, retirement):
    service = import_module("app.services.organization_retirement")
    service.mark_managed(["removed"])

    def events():
        with local_users.connect() as db:
            return [row[0] for row in db.execute("SELECT details_json FROM audit_events WHERE action='organization.retirement' ORDER BY id")]

    keys = {"team_info": {"team_id": "removed", "members_with_roles": []}, "team_memberships": [], "keys": [{"token": "hash"}]}
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=keys))
    for _ in range(3):
        assert (await service.retire_removed_teams())[0]["reason"] == "keys_present"
    assert len(events()) == 1
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value={"team_info": {"members_with_roles": [{"user_id": "late"}]}}))
    await service.retire_removed_teams()
    await service.retire_removed_teams()
    assert len(events()) == 2
    assert "remote_check_incomplete" in events()[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "remote",
    [{}, {"team_info": {"members_with_roles": [{"user_id": "concurrent"}]}}, {"team_info": {"members_with_roles": []}, "keys": [{"token": "hash"}]}],
)
async def test_unknown_or_populated_remote_never_deletes(monkeypatch, retirement, remote):
    service = import_module("app.services.organization_retirement")
    service.mark_managed(["removed"])
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=remote))
    result = await service.retire_removed_teams()
    assert result[0]["status"] == "review_required"
    litellm.delete_team.assert_not_awaited()


@pytest.mark.asyncio
async def test_retirement_pass_starts_even_when_last_hierarchy_group_was_removed(monkeypatch):
    from app.main import app, lifespan
    from app.services import organization_sync

    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy())
    monkeypatch.setattr(settings, "analytics_enabled", False)
    monkeypatch.setattr(litellm, "start_client", AsyncMock())
    monkeypatch.setattr(litellm, "close_client", AsyncMock())
    sweep = AsyncMock()
    monkeypatch.setattr(organization_sync, "run_reconciliation", sweep)
    async with lifespan(app):
        await asyncio.sleep(0)
        sweep.assert_awaited_once_with(first=True)


@pytest.mark.asyncio
async def test_every_reconciliation_attempt_retires_removed_teams_without_a_flag(monkeypatch, retirement):
    from app.services import organization_sync

    monkeypatch.setattr(organization_sync, "reconcile", AsyncMock())
    retire = AsyncMock(return_value=[])
    monkeypatch.setattr(organization_retirement, "retire_removed_teams", retire)
    assert await organization_sync.reconciliation_attempt() is True
    retire.assert_awaited_once()


def populated(members: list, keys: list) -> dict:
    return {
        "team_info": {"team_id": "old-explicit", "members_with_roles": [ADMIN, *({"user_id": user, "role": "user"} for user in members)]},
        "team_memberships": [],
        "keys": keys,
    }


@pytest.mark.asyncio
async def test_removed_explicit_team_waits_for_its_last_member_and_key(monkeypatch, retirement):
    organization_retirement.mark_managed(["old-explicit"])
    for remote, reason in ((populated(["stays"], []), "members_present"), (populated([], [{"token": "hash"}]), "keys_present")):
        monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=remote))
        assert await organization_retirement.retire_removed_teams() == [{"team_id": "old-explicit", "status": "review_required", "reason": reason}]
    litellm.delete_team.assert_not_awaited()
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=populated([], [])))
    assert await organization_retirement.retire_removed_teams() == [{"team_id": "old-explicit", "status": "deleted"}]
    litellm.delete_team.assert_awaited_once_with("old-explicit")


@pytest.mark.asyncio
async def test_used_or_pinned_teams_in_helm_and_never_managed_teams_are_kept(monkeypatch, retirement):
    store.remember("alice", "", "sso", ["squad1"])
    store.remember("bob", "", "sso", ["squad2"])
    tree = settings.organization_hierarchy
    used = {tree.resolve("u", [group]).team_id for group in ("squad1", "squad2")}
    organization_retirement.mark_managed([*used, "marketing"])
    # "marketing" is pinned with litellmTeamId and has nobody. "unmanaged" exists in LiteLLM but LiteGate never created, adopted or synchronized it.
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=populated([], [])))
    assert await organization_retirement.retire_removed_teams() == []
    litellm.delete_team.assert_not_awaited()
    assert not used & {call.args[0] for call in upstream.team_info.await_args_list}


def removed(**changes) -> dict:
    info = populated([], [])
    return {**info, "team_info": {**info["team_info"], "team_id": "removed"}, **changes}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "members, memberships, people",
    [
        ([ADMIN], [{"user_id": "default_user_id", "litellm_budget_table": {"rpm_limit": 9}}], set()),
        ([{**ADMIN, "role": "user"}], [], {"default_user_id"}),
        ([], [{"user_id": "ann"}], set()),  # Left over from someone who already left.
        ([ADMIN, {**ADMIN, "user_id": "real-admin"}], [], {"real-admin"}),
        ([ADMIN, {"user_id": None, "user_email": "x@example.com", "role": "user"}], [], None),
    ],
)
async def test_only_litellms_built_in_admin_is_not_a_person(monkeypatch, retirement, members, memberships, people):
    info = removed(team_memberships=memberships)
    info["team_info"]["members_with_roles"] = members
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=info))
    assert organization_retirement.member_ids(info) == (people or set())
    assert await organization_retirement.retirement_reason("removed") == ("empty" if people == set() else "members_present")


@pytest.mark.asyncio
async def test_the_built_in_admin_counts_once_it_owns_a_key_in_the_team(monkeypatch, retirement):
    info = removed(keys=[{"token": "hash", "user_id": "default_user_id"}])
    assert organization_retirement.member_ids(info) == {"default_user_id"}
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=info))
    assert await organization_retirement.retirement_reason("removed") == "members_present"


@pytest.mark.asyncio
@pytest.mark.parametrize("total", [None, "0", False, 1, -1])
async def test_a_key_count_that_is_sent_must_be_zero(monkeypatch, retirement, total):
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=removed(total_keys=total)))
    assert await organization_retirement.retirement_reason("removed") == "remote_check_incomplete"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "listed, reason",
    [
        ({**NO_KEYS, "keys": [{"token": "expired"}], "total_count": 1}, "keys_present"),
        ({**NO_KEYS, "total_count": 1}, "remote_check_incomplete"),
        ({"keys": []}, "remote_check_incomplete"),
        ({}, "remote_check_incomplete"),
        (HTTPException(502), "remote_check_unavailable"),
    ],
)
async def test_the_key_list_must_confirm_there_are_no_keys(monkeypatch, retirement, listed, reason):
    organization_retirement.mark_managed(["removed"])
    monkeypatch.setattr(upstream, "request", AsyncMock(side_effect=[listed, listed]))
    assert (await organization_retirement.retire_removed_teams())[0]["reason"] == reason
    litellm.delete_team.assert_not_awaited()
