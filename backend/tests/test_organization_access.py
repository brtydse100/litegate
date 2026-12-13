"""Owner access is configured per group and never reveals other subtrees."""

from datetime import datetime, timezone
from importlib import import_module, util
from unittest.mock import AsyncMock

from fastapi import HTTPException
import pytest

from app.config import settings
from app.models import CurrentUser
from app.organization import OrganizationHierarchy
from app.routers.api_actor import ApiActor
from app.services import local_users, organization_client as upstream, organization_reports as reports, organization_store as store
from tests.test_organization_config import example


def owned_tree(**owners: list[str]) -> OrganizationHierarchy:
    """The example hierarchy with the delegate on a leaf team and the given group owners."""
    data = example()
    for level in data["levels"]:
        for bundle in level["groups"]:
            for member in bundle["members"]:
                if member["name"] == "squad2":
                    member["userIds"] = [*member["userIds"], "delegate", "delegate@example.com"]
                if member["name"] in owners:
                    member["owners"] = owners[member["name"]]
    return OrganizationHierarchy.model_validate(data)


@pytest.fixture
def scoped(monkeypatch, tmp_path):
    tree = owned_tree(Digital=["delegate"])
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "scope.db"))
    local_users.init_db()
    root = next(node for node in tree.nodes.values() if node.member.name == "Digital")
    store.remember("alice", "alice@example.com", "sso", ["squad1"])
    store.remember("outsider", "outside@example.com", "sso", [])
    store.remember("broken", "broken@example.com", "sso", ["squad1", "squad2"])
    monkeypatch.setattr("app.services.litellm.list_user_keys", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        upstream, "team_info", AsyncMock(return_value={"team_info": {"members_with_roles": [{"user_id": "delegate", "role": "admin"}], "spend": 0}})
    )
    return tree, root, ApiActor(CurrentUser(user_id="delegate", email="delegate@example.com", role="user", auth_source="sso"))


@pytest.mark.asyncio
async def test_owner_by_user_id_needs_no_litellm_lookup(monkeypatch, scoped):
    _, root, actor = scoped
    access = import_module("app.services.organization_access")
    monkeypatch.setattr(upstream, "team_info", AsyncMock(side_effect=HTTPException(403, "Native team-admin license unavailable")))
    scope = await access.resolve_scope(actor)
    assert scope.roots == (root.id,)
    assert not scope.global_admin
    upstream.team_info.assert_not_awaited()
    monkeypatch.setattr(settings, "organization_hierarchy", owned_tree())
    with pytest.raises(HTTPException) as denied:
        await access.resolve_scope(actor)
    assert denied.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_source, allowed", [("sso", True), ("local", False)])
async def test_owner_by_email_matches_verified_sso_identities_case_insensitively(monkeypatch, scoped, auth_source, allowed):
    _, root, _ = scoped
    access = import_module("app.services.organization_access")
    monkeypatch.setattr(settings, "organization_hierarchy", owned_tree(Digital=["Delegate@Example.com"]))
    actor = ApiActor(CurrentUser(user_id="subject-1", email="delegate@EXAMPLE.com", role="user", auth_source=auth_source))
    if allowed:
        assert (await access.resolve_scope(actor)).roots == (root.id,)
    else:
        with pytest.raises(HTTPException) as denied:
            await access.resolve_scope(actor)
        assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_keys_cannot_claim_global_or_delegated_capabilities(scoped):
    _, _, actor = scoped
    access = import_module("app.services.organization_access")
    actor.user.role = "admin"
    actor.proof_key = "proof"
    with pytest.raises(HTTPException) as denied:
        await access.resolve_scope(actor)
    assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_reports_hide_parent_paths_issues_and_never_fetch_other_teams(monkeypatch, scoped):
    tree, root, actor = scoped
    access = import_module("app.services.organization_access")
    scope = await access.resolve_scope(actor)
    upstream.team_info.reset_mock()
    result = await reports.overview(scope)
    assert {group["id"] for group in result["groups"]} == {node.id for node in tree.nodes.values() if node.path[:2] == root.path}
    root_row = next(group for group in result["groups"] if group["id"] == root.id)
    assert root_row["path"] == ["Digital"]
    assert root_row["parent_id"] is None
    assert result["levels"] == ["Business Unit", "Squad"]
    assert root_row["level"] == 0
    assert result["issues"] == []
    assert result["total_users"] == 1
    assert all(
        scope.allows(next(node for node in tree.nodes.values() if node.team_id == call.args[0])) for call in upstream.team_info.await_args_list
    )
    children = await reports.children(None, scope)
    assert [group["id"] for group in children["groups"]] == [root.id]
    users = await reports.users(None, 1, 25, scope)
    assert users["total"] == 1
    assert users["users"][0]["path"] == ["Digital", "squad1"]
    with pytest.raises(HTTPException) as hidden:
        await reports.group_detail(tree.roots[0].id, scope)
    assert hidden.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("authority", ["unowned", "native_team_admin"])
async def test_unknown_or_insufficient_authority_fails_closed(monkeypatch, scoped, authority):
    _, root, actor = scoped
    access = import_module("app.services.organization_access")
    monkeypatch.setattr(settings, "organization_hierarchy", owned_tree())
    if authority == "native_team_admin":
        # A LiteLLM team admin no longer receives LiteGate organization access.
        monkeypatch.setattr(
            upstream,
            "team_info",
            AsyncMock(return_value={"team_info": {"team_id": root.team_id, "members_with_roles": [{"user_id": "delegate", "role": "admin"}]}}),
        )
    with pytest.raises(HTTPException) as denied:
        await access.resolve_scope(actor)
    assert denied.value.status_code == 403
    assert await access.capabilities(actor) == {"organization": False, "global_admin": False, "roots": []}


@pytest.mark.asyncio
async def test_multiple_owned_roots_include_descendants_without_descendant_owners(monkeypatch, scoped):
    _, root, actor = scoped
    tree = owned_tree(Digital=["delegate"], Campaigns=["delegate"], squad1=["delegate"])
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    other = next(node for node in tree.nodes.values() if node.member.name == "Campaigns")
    access = import_module("app.services.organization_access")
    scope = await access.resolve_scope(actor)
    assert scope.roots == (root.id, other.id)
    assert scope.allows(tree.resolve("alice", ["squad1"]))
    assert not scope.allows(tree.roots[0])


@pytest.mark.asyncio
async def test_http_scope_and_navigation_capability(scoped):
    import httpx
    from app.main import app
    from app.routers.api_actor import get_api_actor

    tree, root, actor = scoped
    app.dependency_overrides[get_api_actor] = lambda: actor
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as browser:
            access = await browser.get("/api/v1/organization/access")
            assert access.json() == {"organization": True, "global_admin": False, "roots": [root.id]}
            assert (await browser.get("/api/v1/organization")).status_code == 200
            hidden = tree.roots[0].id
            for path in (f"/groups/{hidden}", f"/children?parent={hidden}", f"/users?node={hidden}", f"/usage?node={hidden}"):
                assert (await browser.get("/api/v1/organization" + path)).status_code == 404
            actor.proof_key = "proof"
            assert (await browser.get("/api/v1/organization/access")).json()["organization"] is False
    finally:
        app.dependency_overrides.pop(get_api_actor, None)


@pytest.mark.asyncio
async def test_omitted_usage_scope_groups_by_authorized_roots(monkeypatch, scoped):
    _, root, actor = scoped
    access = import_module("app.services.organization_access")
    scope = await access.resolve_scope(actor)
    monkeypatch.setattr(upstream, "team_daily_usage", AsyncMock(return_value=[]))
    reports._usage_cache.clear()
    today = datetime.now(timezone.utc).date()
    result = await reports.usage(None, today, today, scope)
    assert result["users"] == 1
    assert [group["id"] for group in result["by_group"]] == [root.id]
    assert result["issues"] == []


@pytest.mark.asyncio
async def test_owners_see_sync_errors_without_teams_outside_their_scope(scoped):
    from app.organization import MembershipConflict
    from app.services import organization_access as access, organization_messages as messages

    tree, _, actor = scoped
    conflict = MembershipConflict([("Engineering", "Digital", "squad1"), ("Marketing", "Campaigns")], ['ssoGroups "grp-a"', 'ssoGroups "grp-b"'])
    blocked = messages.move_blocked('"Legacy" (legacy-team)', ["models"], ("Engineering", "Digital", "squad1"))
    store.failed("alice", f"{conflict}. {blocked}")
    owner = (await reports.users(None, 1, 25, await access.resolve_scope(actor)))["users"][0]["sync_error"]
    assert "Digital / squad1 and a team outside your scope" in owner
    assert "current LiteLLM team (outside your scope) is not managed" in owner
    assert "settings from team (outside your scope) in LiteLLM" in owner
    assert 'ssoGroups "grp-a", ssoGroups "grp-b"' in owner
    for hidden in ("Engineering", "Marketing", "Campaigns", "Legacy", "legacy-team"):
        assert hidden not in owner
    admin = (await reports.users(None, 1, 25))["users"]
    assert next(user for user in admin if user["user_id"] == "alice")["sync_error"] == f"{conflict}. {blocked}"[:1000]
