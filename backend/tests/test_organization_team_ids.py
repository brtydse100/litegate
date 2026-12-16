"""Readable team IDs, the automatic move onto them, and teams that exist only while needed."""

import asyncio
import json
import re

import pytest

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import litellm, organization_bindings as bindings, organization_reports as reports
from app.services import organization_retirement as retirement, organization_store as store, organization_sync as sync, organization_teams as teams
from app.services.organization_access import OrganizationScope
from tests.test_organization_bindings import adopt, audits
from tests.test_organization_lowest_team import native  # noqa: F401 - fixture

POLICY = {
    "models": ["gpt-a", "gpt-b"],
    "rpm_limit": 0,
    "blocked": True,
    "metadata": {"guardrails": ["pii"], "model_rpm_limit": {"gpt-a": 3}, "litegate_creation": "old"},
    "model_id": "m1",
    "litellm_model_table": {"model_aliases": {"fast": "gpt-a"}},
    "object_permission_id": "p1",
    "object_permission": {"object_permission_id": "p1", "mcp_servers": ["s1"], "vector_stores": []},
}


def tree(leaves=("Platform", "Data"), **pinned) -> OrganizationHierarchy:
    members = [{"name": name, "ssoGroups": [name], **({"litellmTeamId": pinned[name]} if name in pinned else {})} for name in leaves]
    levels = [
        {"name": "Company", "groups": [{"members": [{"name": "Org", "litellmTeamId": "engineering"}]}]},
        {"name": "Area", "groups": [{"parent": "Org", "members": [{"name": "Engineering"}]}]},
        {"name": "Team", "groups": [{"parent": "Engineering", "members": members}]},
    ]
    return OrganizationHierarchy.model_validate({"levels": levels})


def leaf(name: str):
    return next(node for node in settings.organization_hierarchy.nodes.values() if node.member.name == name)


@pytest.fixture
def upgrade(native, monkeypatch):  # noqa: F811
    """Alice's key and memberships as an earlier version left them, in teams named by path hash."""
    state = native[1]
    state["teams"].pop("marketing", None)
    monkeypatch.setattr(settings, "organization_hierarchy", tree())
    platform, area = leaf("Platform"), leaf("Engineering")
    old, old_area = f"litegate-org-{platform.id}", f"litegate-org-{area.id}"
    for team_id, alias, extra in ((old, "Platform", POLICY), (old_area, "Engineering", {})):
        state["teams"][team_id] = {"team_id": team_id, "team_alias": alias, "max_budget": None, "budget_duration": None, "spend": 9, **extra}
    for team_id in (old, old_area, "engineering"):
        state["members"][(team_id, "alice")] = {"max_budget": None}
    state["members"][(old, "alice")]["tpm_limit"] = 7
    state["keys"]["key-old"]["team_id"] = old
    retirement.mark_managed([old, old_area, "engineering"])
    store.remember("alice", "alice@example.com", "sso", ["Platform"])
    store.synced("alice", old, sync.policy(platform))
    return state, old, old_area


def settled(state, old, old_area) -> None:
    assert state["keys"]["key-old"]["team_id"] == "litegate-org-engineering-platform"
    assert state["keys"]["key-old"]["spend"] == 42
    assert {team for team, user in state["members"] if user == "alice"} == {
        "engineering",
        "litegate-org-engineering",
        "litegate-org-engineering-platform",
    }
    assert set(state["teams"]) == {"engineering", "litegate-org-engineering", "litegate-org-engineering-platform"}
    identity = store.get("alice")
    assert identity["team_id"] == "litegate-org-engineering-platform" and identity["sync_error"] is None


def calls(state, path: str) -> list[dict]:
    return [data for _, called, data in state["calls"] if called == path]


def team_id(*path: str) -> str:
    """The generated ID of a path below a pinned root."""
    levels = [{"name": "0", "groups": [{"members": [{"name": path[0], "litellmTeamId": "root"}]}]}]
    levels += [{"name": str(depth), "groups": [{"parent": path[depth - 1], "members": [{"name": path[depth]}]}]} for depth in range(1, len(path))]
    return next(node for node in OrganizationHierarchy.model_validate({"levels": levels}).nodes.values() if node.path == path).team_id


def test_ids_are_readable_and_hashed_only_when_part_of_a_name_is_lost():
    assert team_id("Engineering", "Platform") == "litegate-engineering-platform"
    assert team_id("Engineering", "Platform Team") == "litegate-engineering-platform-team"
    assert team_id("R&D", "Dev_Ops (EU) - 1/2!") == "litegate-r-d-dev-ops-eu-1-2"
    assert team_id("Org", "Cafe\u0301") == team_id("Org", "Caf\u00e9") == "litegate-org-cafe"
    hebrew, other = team_id("Org", "מחקר"), team_id("Org", "פיתוח")
    assert hebrew != other and hebrew.startswith("litegate-org-") and hebrew.isascii()
    assert team_id("חברה", "מחקר").startswith("litegate-")
    for lost in ("Straße", "Core \u2192 Edge", "Team \U0001f680"):
        assert re.fullmatch(r"litegate-org-[a-z-]+-[0-9a-f]{10}", team_id("Org", lost))
    assert team_id("!", "?").startswith("litegate-")
    long = team_id(*[f"{letter * 120}" for letter in "ABC"])
    assert len(long) <= 128 and long != team_id(*[f"{letter * 120}" for letter in "ABD"])


def test_pinning_one_of_two_names_with_the_same_id_is_accepted():
    assert len(tree(("Platform Team", "Platform-Team"), **{"Platform-Team": "pinned"}).nodes) == 4


@pytest.mark.parametrize("names", [("Dev", "dev"), ("Platform Team", "Platform-Team"), ("Café", "Cafe")])
def test_names_with_the_same_id_are_refused_with_the_way_out(names):
    with pytest.raises(ValueError, match=f"Org/Engineering/{names[1]}.*litellmTeamId"):
        assert tree(names).nodes


@pytest.mark.asyncio
async def test_upgrade_moves_people_keys_and_settings_then_deletes_the_old_teams(upgrade):
    state, old, _ = upgrade
    assert await sync.reconciliation_attempt() is True
    settled(*upgrade)
    new = state["teams"]["litegate-org-engineering-platform"]
    assert (new["models"], new["rpm_limit"], new["blocked"]) == (["gpt-a", "gpt-b"], 0, True)
    assert new["model_aliases"] == {"fast": "gpt-a"} and new["object_permission"] == {"mcp_servers": ["s1"]}
    assert new["metadata"]["guardrails"] == ["pii"] and new["metadata"]["litegate_creation"] != "old"
    assert state["members"][("litegate-org-engineering-platform", "alice")]["tpm_limit"] == 7
    replaced = [json.loads(item) for item in audits("organization.team_replaced")]
    assert [old] in [item["from_teams"] for item in replaced]
    assert bindings.issues() == []

    # A later pass changes nothing, and keeps what an administrator edits on the new team.
    new["models"] = ["gpt-c"]
    state["calls"].clear()
    assert await sync.reconciliation_attempt() is True
    settled(*upgrade)
    assert new["models"] == ["gpt-c"]
    assert not any(calls(state, path) for path in ("/team/new", "/team/update", "/team/delete", "/key/update", "/team/member_add"))


@pytest.mark.asyncio
async def test_sign_in_right_after_the_upgrade_also_copies_settings_first(upgrade):
    state, old, _ = upgrade
    await sync.remember("alice", "alice@example.com", "sso", ["Platform"])
    assert state["keys"]["key-old"]["team_id"] == "litegate-org-engineering-platform"
    assert state["teams"]["litegate-org-engineering-platform"]["models"] == ["gpt-a", "gpt-b"]
    assert (old, "alice") not in state["members"]


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["unreadable aliases", "setting dropped", "member limit"])
async def test_nobody_moves_until_the_copy_is_verified(upgrade, monkeypatch, broken):
    state, old, _ = upgrade
    create, update = litellm.create_team, litellm.update_team
    if broken == "unreadable aliases":
        aliases = state["teams"][old].pop("litellm_model_table")
    elif broken == "member limit":
        state["members"][(old, "alice")]["max_parallel_requests"] = 2
    else:
        monkeypatch.setattr(litellm, "create_team", lambda team: create({key: value for key, value in team.items() if key != "models"}))
        monkeypatch.setattr(litellm, "update_team", lambda team, changes: update(team, {k: v for k, v in changes.items() if k != "models"}))

    for _ in range(2):
        assert await sync.reconciliation_attempt() is True
        assert state["keys"]["key-old"]["team_id"] == old
        assert (old, "alice") in state["members"] and old in state["teams"]
        assert "administrator" in store.get("alice")["sync_error"] and old not in store.get("alice")["sync_error"]
        shown = (await reports.children(None))["team_issues"]
        assert any("Nobody was moved" in issue["error"] and old in issue["error"] for issue in shown)

    if broken == "unreadable aliases":
        state["teams"][old]["litellm_model_table"] = aliases
    elif broken == "member limit":
        del state["members"][(old, "alice")]["max_parallel_requests"]
    else:
        monkeypatch.setattr(litellm, "create_team", create)
        monkeypatch.setattr(litellm, "update_team", update)
    assert await sync.reconciliation_attempt() is True
    settled(*upgrade)
    assert state["teams"]["litegate-org-engineering-platform"]["models"] == ["gpt-a", "gpt-b"]
    assert bindings.issues() == []


class Crash(BaseException):
    """The process stops: nothing after this point runs."""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "step", ["create_team", "update_key", "add_team_member", "remove_team_member", "delete_team", "bind_team", "synced", "teams_save"]
)
@pytest.mark.parametrize("after", [False, True])
async def test_migration_resumes_after_a_crash_at_any_write(upgrade, monkeypatch, step, after):
    owner, name = {"bind_team": (store, "bind_team"), "synced": (store, "synced"), "teams_save": (teams, "_save")}.get(step, (litellm, step))
    original = getattr(owner, name)

    async def crash_async(*args, **kwargs):
        if after:
            await original(*args, **kwargs)
        raise Crash

    def crash(*args, **kwargs):
        if after:
            original(*args, **kwargs)
        raise Crash

    monkeypatch.setattr(owner, name, crash_async if owner is litellm else crash)
    with pytest.raises(BaseException) as stopped:
        await sync.reconciliation_attempt()
    assert "Crash" in repr(stopped.value)
    # A stopped process takes its other operations with it.
    leftover = asyncio.all_tasks() - {asyncio.current_task()}
    for task in leftover:
        task.cancel()
    await asyncio.gather(*leftover, return_exceptions=True)
    monkeypatch.setattr(owner, name, original)
    sync._locks.clear()
    assert await sync.reconciliation_attempt() is True
    settled(*upgrade)
    assert upgrade[0]["teams"]["litegate-org-engineering-platform"]["models"] == ["gpt-a", "gpt-b"]
    assert upgrade[0]["members"][("litegate-org-engineering-platform", "alice")]["tpm_limit"] == 7


@pytest.mark.asyncio
async def test_a_rejoined_group_gets_its_latest_settings_not_the_leftover_old_teams(upgrade):
    state, old, _ = upgrade
    state["members"][(old, "stranger")] = {"max_budget": None}
    assert await sync.reconciliation_attempt() is True
    state["teams"]["litegate-org-engineering-platform"]["models"] = ["gpt-c"]
    await sync.remember("alice", "alice@example.com", "sso", ["Data"])
    assert await sync.reconciliation_attempt() is True
    assert old in state["teams"] and "litegate-org-engineering-platform" not in state["teams"]
    await sync.remember("alice", "alice@example.com", "sso", ["Platform"])
    assert state["teams"]["litegate-org-engineering-platform"]["models"] == ["gpt-c"]


@pytest.mark.asyncio
async def test_team_adopted_by_name_migrates_too(upgrade):
    state, old, old_area = upgrade
    state["teams"]["random-uuid"] = {**state["teams"].pop(old), "team_id": "random-uuid"}
    state["members"][("random-uuid", "alice")] = state["members"].pop((old, "alice"))
    state["keys"]["key-old"]["team_id"] = "random-uuid"
    store.synced("alice", "random-uuid", sync.policy(leaf("Platform")))
    adopt(leaf("Platform"), "random-uuid")
    retirement.mark_managed(["random-uuid"])
    bindings.load()
    assert await sync.reconciliation_attempt() is True
    settled(state, old, old_area)
    assert state["teams"]["litegate-org-engineering-platform"]["models"] == ["gpt-a", "gpt-b"]


@pytest.mark.asyncio
async def test_removing_litellm_team_id_from_helm_keeps_the_pinned_teams_settings(upgrade):
    state, old, old_area = upgrade
    state["teams"]["pinned"] = {**state["teams"].pop(old), "team_id": "pinned"}
    state["members"][("pinned", "alice")] = state["members"].pop((old, "alice"))
    state["keys"]["key-old"]["team_id"] = "pinned"
    store.synced("alice", "pinned", sync.policy(leaf("Platform")))
    retirement.mark_managed(["pinned"])
    assert await sync.reconciliation_attempt() is True
    settled(state, old, old_area)
    assert state["teams"]["litegate-org-engineering-platform"]["models"] == ["gpt-a", "gpt-b"]


@pytest.mark.asyncio
async def test_pinning_and_unpinning_after_the_upgrade_copies_the_pinned_team(upgrade, monkeypatch):
    state, old, old_area = upgrade
    assert await sync.reconciliation_attempt() is True
    state["teams"]["pinned"] = {"team_id": "pinned", "max_budget": None, "spend": 0, "models": ["gpt-p"]}
    monkeypatch.setattr(settings, "organization_hierarchy", tree(Platform="pinned"))
    assert await sync.reconciliation_attempt() is True
    assert state["keys"]["key-old"]["team_id"] == "pinned" and state["teams"]["pinned"]["models"] == ["gpt-p"]
    monkeypatch.setattr(settings, "organization_hierarchy", tree())
    assert await sync.reconciliation_attempt() is True
    settled(state, old, old_area)
    assert state["teams"]["litegate-org-engineering-platform"]["models"] == ["gpt-p"]


@pytest.mark.asyncio
async def test_a_team_litegate_did_not_create_is_never_taken_over_by_its_id(upgrade):
    state, old, _ = upgrade
    state["teams"]["litegate-org-engineering-platform"] = {"team_id": "litegate-org-engineering-platform", "max_budget": None, "models": []}
    assert await sync.reconciliation_attempt() is True
    assert state["keys"]["key-old"]["team_id"] == old
    assert any("did not create" in issue["error"] for issue in bindings.issues())
    assert state["teams"]["litegate-org-engineering-platform"]["models"] == []


@pytest.mark.asyncio
async def test_rename_in_helm_ends_with_the_old_team_gone(upgrade, monkeypatch):
    state = upgrade[0]
    assert await sync.reconciliation_attempt() is True
    monkeypatch.setattr(settings, "organization_hierarchy", tree(("Core", "Data")))
    store.remember("alice", "alice@example.com", "sso", ["Core"])
    assert await sync.reconciliation_attempt() is True
    assert set(state["teams"]) == {"engineering", "litegate-org-engineering", "litegate-org-engineering-core"}
    assert state["keys"]["key-old"]["team_id"] == "litegate-org-engineering-core"
    assert state["keys"]["key-old"]["spend"] == 42


@pytest.mark.asyncio
async def test_undeletable_team_is_explained_to_administrators_only(upgrade):
    state, old, _ = upgrade
    state["members"][(old, "stranger")] = {"max_budget": None}
    assert await sync.reconciliation_attempt() is True
    assert old in state["teams"]
    issue = next(item for item in (await reports.overview())["team_issues"] if item["team_id"] == old)
    assert issue["name"] == "Org / Engineering / Platform"
    assert '"stranger"' in issue["error"] and "remove the others" in issue["error"]
    owner = OrganizationScope(roots=(leaf("Engineering").id,))
    scoped = await reports.overview(owner)
    assert scoped["team_issues"] == [] and "stranger" not in str(scoped)
    # The readable ID spells out the company above this owner's scope.
    assert {group["team_id"] for group in scoped["groups"]} == {None}

    del state["members"][(old, "stranger")]
    state["keys"]["foreign"] = {"token": "foreign", "user_id": None, "team_id": old}
    assert await sync.reconciliation_attempt() is True
    assert "keys LiteGate does not know" in bindings.issues()[0]["error"]
    del state["keys"]["foreign"]
    assert await sync.reconciliation_attempt() is True
    assert old not in state["teams"] and bindings.issues() == []


def test_owners_of_several_groups_see_a_team_id_only_below_a_top_level_group(monkeypatch):
    levels = [
        {"name": "Division", "groups": [{"members": [{"name": "Open", "litellmTeamId": "open"}, {"name": "Secret", "litellmTeamId": "secret"}]}]},
        {"name": "Team", "groups": [{"parent": "Open", "members": [{"name": "Apps"}]}, {"parent": "Secret", "members": [{"name": "Merger"}]}]},
    ]
    tree = OrganizationHierarchy.model_validate({"levels": levels})
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    nodes = {node.member.name: node for node in tree.nodes.values()}
    scope = OrganizationScope(roots=(nodes["Open"].id, nodes["Merger"].id))
    assert scope.metadata(nodes["Merger"])["team_id"] is None
    assert scope.metadata(nodes["Apps"])["team_id"] == nodes["Apps"].team_id


def test_why_a_team_is_not_ready_is_logged_once(upgrade, monkeypatch, caplog):
    monkeypatch.setattr(teams, "_issues", {})
    node = leaf("Platform")
    for _ in range(2):
        assert "two earlier teams" not in teams._blocked(node, "two earlier teams differ").detail
    assert caplog.text.count("two earlier teams differ") == 1
