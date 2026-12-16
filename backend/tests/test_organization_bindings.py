"""Same-named LiteLLM teams are never adopted; teams earlier versions used stay recognized."""

from unittest.mock import AsyncMock

import pytest

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import litellm, local_users, organization_limits, organization_reports, organization_retirement
from app.services import organization_bindings as bindings
from app.services import organization_client as upstream
from app.services.organization_access import OrganizationScope


def tree(children: dict[str, list[str]]) -> OrganizationHierarchy:
    roots = [{"name": name, "litellmTeamId": name.lower()} for name in children]
    groups = [{"parent": parent, "members": [{"name": name} for name in names]} for parent, names in children.items() if names]
    return OrganizationHierarchy.model_validate(
        {"levels": [{"name": "Division", "groups": [{"members": roots}]}, {"name": "Team", "groups": groups}]}
    )


def node(hierarchy: OrganizationHierarchy, name: str):
    return next(item for item in hierarchy.nodes.values() if item.member.name == name)


def audits(action: str) -> list[str]:
    with local_users.connect() as db:
        return [row[0] for row in db.execute("SELECT details_json FROM audit_events WHERE action=? ORDER BY id", (action,))]


def adopt(group, team_id: str) -> None:
    """What version 2.23 stored when it reused a team by name."""
    with local_users.connect() as db:
        db.execute("INSERT INTO organization_team_bindings VALUES (?, ?, ?, '[]', '2026-01-01')", (group.id, team_id, group.member.name))


@pytest.mark.asyncio
async def test_unmanaged_same_named_team_is_left_alone_and_shown_to_administrators_only(monkeypatch):
    hierarchy = tree({"Eng": ["B"], "Ops": []})
    monkeypatch.setattr(settings, "organization_hierarchy", hierarchy)
    derived = f"litegate-org-{node(hierarchy, 'B').id}"
    listed = {"eng": "Eng", "manual": "B", "manual-ops": "Ops", derived: "B"}
    monkeypatch.setattr(
        bindings.litellm_snapshot,
        "load_teams",
        AsyncMock(return_value={team: {"team_id": team, "team_alias": alias} for team, alias in listed.items()}),
    )

    await bindings.inspect()
    await bindings.inspect()  # Repeated passes do not repeat the audit.

    assert settings.organization_hierarchy.nodes[node(hierarchy, "B").id].team_id == "litegate-eng-b"
    assert bindings.rows() == {}
    # A team derived from the group's path is claimed even without a creation record.
    assert organization_retirement.owned_teams() == [derived]
    issues = (await organization_reports.children(None))["team_issues"]
    assert [issue["team_id"] for issue in issues] == ["manual"]
    assert "litellmTeamId" in issues[0]["error"]
    assert len(audits("organization.same_named_team")) == 1
    owner = OrganizationScope(roots=(node(hierarchy, "Eng").id,))
    assert (await organization_reports.children(None, owner))["team_issues"] == []


@pytest.mark.asyncio
async def test_earlier_adoptions_stay_recognized_after_restart_and_limit_overrides(monkeypatch):
    hierarchy = tree({"Eng": ["B"], "Ops": []})
    b = node(hierarchy, "B")
    adopt(b, "old-b")
    monkeypatch.setattr(settings, "organization_hierarchy", hierarchy)
    bindings.load()
    organization_limits.save(b.id, 1_000_000)

    current = settings.organization_hierarchy
    assert current.nodes[b.id].team_id == "litegate-eng-b"
    assert current.nodes[b.id].per_user == 1
    assert current.is_managed_team("old-b") and current.is_managed_team(f"litegate-org-{b.id}")
    assert current.team_nodes["old-b"].id == b.id
    assert "old-b" in current.usage_team_ids


def test_adopted_teams_become_managed_when_the_database_is_upgraded(tmp_path, monkeypatch):
    from app.services import database

    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "v2.db"))
    with monkeypatch.context() as patch:
        patch.setattr(database, "MIGRATIONS", database.MIGRATIONS[:6])
        database.initialize()
        adopt(node(tree({"Eng": ["B"]}), "B"), "old-b")
    database.initialize()
    assert organization_retirement.owned_teams() == ["old-b"]
    assert list(bindings.rows().values()) == ["old-b"]


@pytest.mark.asyncio
async def test_moving_member_leaves_old_managed_team_but_not_other_teams(monkeypatch):
    hierarchy = tree({"Eng": ["B", "C"], "Ops": []})
    monkeypatch.setattr(settings, "organization_hierarchy", hierarchy)
    monkeypatch.setattr(settings, "sso_default_team_id", "everyone")
    b, c = node(hierarchy, "B"), node(hierarchy, "C")
    monkeypatch.setattr(litellm, "list_user_team_ids", AsyncMock(return_value=["eng", b.team_id, c.team_id, "everyone", "unrelated"]))
    monkeypatch.setattr(litellm, "list_user_keys", AsyncMock(return_value=[]))
    monkeypatch.setattr(litellm, "remove_team_member", AsyncMock())

    await organization_retirement.remove_stale_memberships("dana", c)

    assert sorted(call.args for call in litellm.remove_team_member.await_args_list) == sorted([("eng", "dana"), (b.team_id, "dana")])


@pytest.mark.asyncio
async def test_moved_member_stays_in_the_old_team_while_a_key_is_still_there(monkeypatch):
    """LiteLLM deletes a removed member's keys in that team."""
    from app.services import organization_store as store

    hierarchy = tree({"Eng": ["B"], "Ops": []})
    monkeypatch.setattr(settings, "organization_hierarchy", hierarchy)
    organization_retirement.mark_managed(["removed"])
    store.remember("carol", "", "explicit", [])
    store.synced("carol", "litegate-eng-b", {})
    info = {"team_info": {"team_id": "removed", "members_with_roles": [{"user_id": "carol"}]}, "team_memberships": [], "keys": []}
    empty = {"team_info": {}, "team_memberships": [], "keys": []}
    monkeypatch.setattr(upstream, "team_info", AsyncMock(side_effect=lambda team_id: info if team_id == "removed" else empty))
    monkeypatch.setattr(litellm, "list_user_keys", AsyncMock(return_value=[{"token": "k", "team_id": "removed"}]))
    monkeypatch.setattr(litellm, "remove_team_member", AsyncMock())
    monkeypatch.setattr(litellm, "delete_team", AsyncMock())

    result = await organization_retirement.retire_removed_teams()

    assert result[0]["reason"] == "members_present"
    litellm.remove_team_member.assert_not_awaited()
    litellm.delete_team.assert_not_awaited()
