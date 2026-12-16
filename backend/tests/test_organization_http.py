"""Public authorization, login, and key contracts for managed organizations."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from app.config import settings
from app.main import app
from app.organization import OrganizationHierarchy
from app.rate_limit import _key_ops, _login_failures
from app.routers import auth
from app.services import litellm, local_users, oidc, organization_key_policy as key_policy
from app.services import organization_client as upstream, organization_store as store, organization_sync as sync
from tests.test_organization_config import example


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate(example()))
    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "organization.db"))
    monkeypatch.setattr(settings, "admin_emails", "")
    monkeypatch.setattr(settings, "admin_groups", "")
    monkeypatch.setattr(settings, "management_api_key", "test-management-key")
    monkeypatch.setattr(settings, "inherit_litellm_admin", False)
    sync._locks.clear()
    _key_ops.clear()
    _login_failures.clear()
    local_users.init_db()
    monkeypatch.setattr(litellm, "add_team_member", AsyncMock())
    # Stale-membership cleanup always runs after a policy change.
    monkeypatch.setattr(litellm, "list_user_team_ids", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        upstream,
        "team_info",
        AsyncMock(return_value={"team_info": {}, "team_memberships": [{"user_id": "u", "litellm_budget_table": {"max_budget": None}}]}),
    )
    monkeypatch.setattr(key_policy, "normalize_individual_caps", AsyncMock())


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def token(role="user", user_id="u"):
    return {"Authorization": "Bearer " + auth._make_jwt(user_id, "u@example.com", role)}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["", "/users", "/usage", "/children", "/groups/missing"])
async def test_organization_endpoints_reject_anonymous_users_and_key_identities(monkeypatch, path):
    monkeypatch.setattr(litellm, "get_key_info", AsyncMock(return_value={"user_id": "u"}))
    async with client() as browser:
        assert (await browser.get("/api/v1/organization" + path)).status_code == 401
        assert (await browser.get("/api/v1/organization" + path, headers=token())).status_code == 403
        assert (await browser.get("/api/v1/organization" + path, headers={"Authorization": "Bearer sk-proof"})).status_code == 403


@pytest.mark.asyncio
async def test_admin_reads_hierarchy_and_disabled_configuration(monkeypatch):
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value={"team_info": {"spend": 42}}))
    async with client() as browser:
        response = await browser.get("/api/v1/organization", headers={"X-API-Key": "test-management-key"})
        assert response.status_code == 200
        assert response.json()["levels"] == ["Division", "Business Unit", "Squad"]
        squad = next(group for group in response.json()["groups"] if group["name"] == "squad1")
        assert squad["per_user"] == 100
        assert squad["group_total"] is None
        monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy())
        disabled = await browser.get("/api/v1/organization", headers=token("admin"))
        assert disabled.json()["enabled"] is False


@pytest.mark.asyncio
async def test_sso_mapping_sets_budget_team_before_issuing_a_session(monkeypatch):
    monkeypatch.setattr(settings, "oidc_require_team_mapping", True)
    monkeypatch.setattr(settings, "oidc_group_team_mapping", {})
    monkeypatch.setattr(settings, "sso_default_team_id", "")
    monkeypatch.setattr(oidc, "exchange_code", AsyncMock(return_value={"id_token": "verified-token"}))
    monkeypatch.setattr(oidc, "verify_id_token", AsyncMock(return_value={"sub": "u", "email": "u@example.com", "groups": ["squad1"]}))
    monkeypatch.setattr(litellm, "ensure_user_exists", AsyncMock(return_value={}))
    monkeypatch.setattr(litellm, "sync_user_team_memberships", AsyncMock())
    monkeypatch.setattr(litellm, "list_user_keys", AsyncMock(return_value=[]))
    monkeypatch.setattr(upstream, "sync_root", AsyncMock(return_value={}))
    member = AsyncMock()
    monkeypatch.setattr(upstream, "sync_member", member)
    state = oidc.generate_state()
    async with client() as browser:
        browser.cookies.set("litegate_oidc_state", state, path="/api/auth")
        response = await browser.get("/api/auth/callback", params={"state": state, "code": "code"})
        assert response.status_code == 307
        me = await browser.get("/api/auth/me")
        assert me.json()["team_ids"] == [settings.organization_hierarchy.resolve("u", ["squad1"]).team_id]
        assert me.json()["role"] == "user"
    member.assert_not_awaited()  # No key exists yet, so no user budget is removed.
    assert store.get("u")["policy"]["per_user"] == 100


def login_error(response) -> str:
    """A rejected sign-in returns to the login page with only an error code."""
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith(f"{settings.root_url}/login?error=")
    return location.split("?error=", 1)[1]


@pytest.mark.asyncio
async def test_conflicting_sso_groups_never_issue_session(monkeypatch):
    monkeypatch.setattr(oidc, "exchange_code", AsyncMock(return_value={"id_token": "verified-token"}))
    monkeypatch.setattr(oidc, "verify_id_token", AsyncMock(return_value={"sub": "u", "groups": ["squad1", "squad2"]}))
    provision = AsyncMock()
    monkeypatch.setattr(litellm, "ensure_user_exists", provision)
    state = oidc.generate_state()
    async with client() as browser:
        browser.cookies.set("litegate_oidc_state", state, path="/api/auth")
        response = await browser.get("/api/auth/callback", params={"state": state, "code": "code"})
        assert login_error(response) == "organization_mapping_conflict"
        assert "litegate_session" not in browser.cookies
    provision.assert_not_awaited()


@pytest.mark.asyncio
async def test_local_user_id_mapping_and_legacy_session_are_resolved(monkeypatch):
    monkeypatch.setattr(litellm, "list_user_keys", AsyncMock(return_value=[]))
    monkeypatch.setattr(upstream, "sync_root", AsyncMock(return_value={}))
    monkeypatch.setattr(upstream, "sync_member", AsyncMock())
    generate = AsyncMock(return_value={"key": "sk-managed", "user_id": "local:alice"})
    monkeypatch.setattr(upstream, "generate_key", generate)
    async with client() as browser:
        response = await browser.post("/api/keys", headers=token(user_id="local:alice"))
        assert response.status_code == 201
    generate.assert_awaited_once_with(
        "local:alice", "u@example.com", settings.organization_hierarchy.resolve("local:alice", []).team_id, max_budget=50, budget_duration="30d"
    )
    assert store.get("local:alice")["policy"]["per_user"] == 50


@pytest.mark.asyncio
async def test_personal_key_display_uses_member_budget_and_cycle_spend(monkeypatch):
    monkeypatch.setattr(litellm, "get_key_info", AsyncMock(return_value={"user_id": "u", "spend": 42}))
    store.remember("u", "u@example.com", "sso", ["squad1"])
    monkeypatch.setattr(
        litellm,
        "list_user_keys",
        AsyncMock(
            return_value=[
                {
                    "token": "hash",
                    "team_id": settings.organization_hierarchy.resolve("u", ["squad1"]).team_id,
                    "spend": 42,
                    "max_budget": 100,
                    "budget_duration": "30d",
                }
            ]
        ),
    )
    monkeypatch.setattr(
        upstream,
        "team_info",
        AsyncMock(
            return_value={"team_memberships": [{"user_id": "u", "spend": 42, "litellm_budget_table": {"max_budget": 100, "budget_duration": "30d"}}]}
        ),
    )
    async with client() as browser:
        response = await browser.get("/api/keys", headers=token())
    key = response.json()["keys"][0]
    assert key["user_budget"] == 100
    assert key["user_spend"] == 42
    assert key["organization_path"] == ["Engineering", "Digital", "squad1"]


@pytest.mark.asyncio
async def test_multiple_key_cards_show_each_keys_own_budget_and_spend(monkeypatch):
    store.remember("u", "u@example.com", "sso", ["squad1"])
    team_id = settings.organization_hierarchy.resolve("u", ["squad1"]).team_id
    monkeypatch.setattr(
        litellm,
        "list_user_keys",
        AsyncMock(
            return_value=[
                {"token": "first", "team_id": team_id, "spend": 4, "max_budget": 100, "budget_duration": "30d"},
                {"token": "second", "team_id": team_id, "spend": 6, "max_budget": 200, "budget_duration": "30d"},
            ]
        ),
    )
    monkeypatch.setattr(litellm, "get_key_info", AsyncMock(side_effect=lambda key: {"user_id": "u", "spend": {"first": 4, "second": 6}[key]}))
    async with client() as browser:
        response = await browser.get("/api/keys", headers=token())
    assert [(key["user_spend"], key["user_budget"]) for key in response.json()["keys"]] == [(4, 100), (6, 200)]


@pytest.mark.asyncio
async def test_managed_team_mutations_are_blocked_before_upstream_requests(monkeypatch):
    update, delete, move = AsyncMock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(litellm, "update_team", update)
    monkeypatch.setattr(litellm, "delete_team", delete)
    monkeypatch.setattr(litellm, "get_team", move)
    async with client() as browser:
        assert (await browser.patch("/api/v1/teams/engineering", json={"max_budget": 999}, headers=token("admin"))).status_code == 409
        assert (await browser.delete("/api/v1/teams/engineering", headers=token("admin"))).status_code == 409
        assert (
            await browser.post(
                "/api/v1/teams/engineering/members/move",
                json={"user_id": "u", "destination_team_id": "other", "confirm_policy_change": True},
                headers=token("admin"),
            )
        ).status_code == 409
    update.assert_not_awaited()
    delete.assert_not_awaited()
    move.assert_not_awaited()


@pytest.mark.asyncio
async def test_bulk_policy_updates_report_managed_key_failure(monkeypatch):
    monkeypatch.setattr(litellm, "get_key_info", AsyncMock(return_value={"user_id": "u", "team_id": "engineering"}))
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_key", update)
    async with client() as browser:
        response = await browser.patch("/api/v1/keys/bulk", headers=token("admin"), json={"keys": ["hash"], "settings": {"max_budget": 999}})
    assert response.status_code == 200
    assert response.json()["failed"] == 1
    assert "organizationHierarchy" in response.json()["results"][0]["error"]
    update.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [None, {"key_alias": "renamed"}])
@pytest.mark.parametrize("owner", ["u", "local:alice"])
async def test_key_only_migration_cannot_bypass_pending_or_managed_organization_policy(monkeypatch, changes, owner):
    if owner == "u":
        store.remember(owner, "u@example.com", "sso", ["squad1"])
    monkeypatch.setattr(litellm, "get_key_info", AsyncMock(return_value={"user_id": owner, "team_id": "manual", "max_budget": 100}))
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_key", update)
    payload = {"keys": ["hash"], "use_key_budget_only": True}
    if changes is not None:
        payload["settings"] = changes
    async with client() as browser:
        response = await browser.patch("/api/v1/keys/bulk", headers=token("admin"), json=payload)
    assert response.json()["failed"] == 1
    assert "organizationHierarchy" in response.json()["results"][0]["error"]
    update.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("groups", [[], ["squad1", "squad2"]])
@pytest.mark.parametrize("require_mapping", [False, True])
@pytest.mark.parametrize("path", ["/api/keys", "/api/keys/regenerate", "/api/v1/keys"])
async def test_verified_membership_rejection_blocks_key_creation_with_an_existing_session(monkeypatch, groups, require_mapping, path):
    store.remember("u", "u@example.com", "sso", ["squad1"])
    store.synced("u", "engineering", {})
    monkeypatch.setattr(settings, "oidc_require_team_mapping", require_mapping)
    monkeypatch.setattr(oidc, "exchange_code", AsyncMock(return_value={"id_token": "verified-token"}))
    monkeypatch.setattr(oidc, "verify_id_token", AsyncMock(return_value={"sub": "u", "email": "u@example.com", "groups": groups}))
    monkeypatch.setattr(litellm, "list_user_keys", AsyncMock(return_value=[]))
    generate = AsyncMock(return_value={"key": "sk-forbidden"})
    monkeypatch.setattr(upstream, "generate_key", generate)
    state = oidc.generate_state()
    async with client() as browser:
        browser.cookies.set("litegate_session", auth._make_jwt("u", "u@example.com"), path="/api")
        browser.cookies.set("litegate_oidc_state", state, path="/api/auth")
        rejected = await browser.get("/api/auth/callback", params={"state": state, "code": "code"})
        assert login_error(rejected).startswith("organization_mapping_")
        assert store.get("u")["groups"] == groups
        assert store.get("u")["sync_error"]
        # Enforced budgets fail closed before the mapping check is reached.
        assert (await browser.post(path)).status_code == 409
    generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_older_inflight_login_cannot_restore_removed_verified_groups(monkeypatch):
    store.remember("u", "u@example.com", "sso", ["squad1"])
    store.synced("u", "engineering", {})
    entered, release = asyncio.Event(), asyncio.Event()

    async def provision(*args):
        entered.set()
        await release.wait()
        return {}

    monkeypatch.setattr(litellm, "ensure_user_exists", provision)
    monkeypatch.setattr(oidc, "exchange_code", AsyncMock(return_value={"id_token": "verified-token"}))
    monkeypatch.setattr(
        oidc,
        "verify_id_token",
        AsyncMock(
            side_effect=[
                {"sub": "u", "email": "u@example.com", "groups": ["squad1"]},
                {"sub": "u", "email": "u@example.com", "groups": []},
            ]
        ),
    )
    upstream_sync = AsyncMock(return_value={})
    monkeypatch.setattr(upstream, "sync_root", upstream_sync)
    first_state, second_state = oidc.generate_state(), oidc.generate_state()
    async with client() as first, client() as second:
        first.cookies.set("litegate_oidc_state", first_state, path="/api/auth")
        second.cookies.set("litegate_oidc_state", second_state, path="/api/auth")
        earlier = asyncio.create_task(first.get("/api/auth/callback", params={"state": first_state, "code": "earlier"}))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            rejected = await second.get("/api/auth/callback", params={"state": second_state, "code": "later"})
            assert login_error(rejected) == "organization_mapping_removed"
            release.set()
            # Enforced budgets refuse the stale login before the mapping check.
            assert login_error(await earlier)
            assert store.get("u")["groups"] == []
        finally:
            release.set()
            await earlier
    upstream_sync.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_reads_lazy_roots_children_and_only_selected_team(monkeypatch):
    fetch = AsyncMock(return_value={"team_info": {"spend": 12}})
    monkeypatch.setattr(upstream, "team_info", fetch)
    async with client() as browser:
        response = await browser.get("/api/v1/organization/children", headers=token("admin"))
        assert response.status_code == 200
        roots = response.json()["groups"]
        assert roots and all(group["parent_id"] is None for group in roots)
        fetch.assert_not_awaited()
        root = roots[0]
        response = await browser.get("/api/v1/organization/children", params={"parent": root["id"]}, headers=token("admin"))
        assert response.status_code == 200
        assert all(group["parent_id"] == root["id"] for group in response.json()["groups"])
        fetch.assert_not_awaited()
        response = await browser.get("/api/v1/organization/groups/" + root["id"], headers=token("admin"))
        assert response.status_code == 200
        assert response.json()["spend_scope"] == "team"
        assert response.json()["group_spend"] == 12
        fetch.assert_awaited_once_with(root["team_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("ready", [True, False])
async def test_settings_naming_a_parent_team_add_people_below_it_at_sign_in(monkeypatch, ready):
    tree = settings.organization_hierarchy
    own = tree.resolve("u", ["squad1"])
    parent = tree.lineage(own)[0].team_id
    other = next(node.team_id for node in tree.nodes.values() if node.id not in {item.id for item in tree.lineage(own)})
    monkeypatch.setattr(settings, "oidc_group_team_mapping", {"squad1": [parent, other]})
    monkeypatch.setattr(settings, "sso_default_team_id", parent)
    monkeypatch.setattr(oidc, "exchange_code", AsyncMock(return_value={"id_token": "verified-token"}))
    monkeypatch.setattr(oidc, "verify_id_token", AsyncMock(return_value={"sub": "u", "email": "u@example.com", "groups": ["squad1"]}))
    monkeypatch.setattr(litellm, "ensure_user_exists", AsyncMock(return_value={}))
    joined = AsyncMock()
    monkeypatch.setattr(litellm, "sync_user_team_memberships", joined)
    monkeypatch.setattr(litellm, "list_user_keys", AsyncMock(return_value=[]))

    async def prepare(node):
        if node.team_id == parent and not ready:
            raise HTTPException(502, "LiteLLM is unreachable")
        return {}

    monkeypatch.setattr(upstream, "sync_root", prepare)
    monkeypatch.setattr(upstream, "sync_member", AsyncMock())
    monkeypatch.setattr(litellm, "list_user_team_ids", AsyncMock(return_value=[]))
    state = oidc.generate_state()
    async with client() as browser:
        browser.cookies.set("litegate_oidc_state", state, path="/api/auth")
        response = await browser.get("/api/auth/callback", params={"state": state, "code": "code"})
    assert response.status_code == 307 and "error" not in response.headers["location"]
    assert joined.await_args.args[2] == ([own.team_id, parent] if ready else [own.team_id])
