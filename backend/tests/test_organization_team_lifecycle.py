"""A group's LiteLLM team exists only while someone needs it."""

import pytest

from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import litellm, local_users, organization_reports as reports
from app.services import organization_retirement as retirement, organization_store as store, organization_sync as sync
from tests.test_organization_lowest_team import native  # noqa: F401 - fixture
from tests.test_organization_team_ids import calls, leaf, tree


@pytest.fixture
def fresh(native, monkeypatch):  # noqa: F811
    state = native[1]
    monkeypatch.setattr(settings, "organization_hierarchy", tree())
    state["keys"].clear()
    return state


@pytest.mark.asyncio
async def test_no_team_is_created_before_someone_needs_it_and_pages_show_zero(fresh):
    assert await sync.reconciliation_attempt() is True
    assert set(fresh["teams"]) == {"engineering"}
    overview = await reports.overview()
    assert overview["team_issues"] == []
    rows = {group["name"]: group for group in overview["groups"]}
    assert (rows["Platform"]["group_spend"], rows["Platform"]["members"], rows["Platform"]["sync_error"]) == (0, 0, None)
    assert rows["Org"]["group_spend"] == 5
    detail = await reports.group_detail(leaf("Platform").id)
    assert (detail["group_spend"], detail["sync_error"]) == (0, None)


@pytest.mark.asyncio
async def test_first_sign_in_creates_the_team_and_its_ancestors_in_one_go(fresh):
    node = await sync.remember("bob", "bob@example.com", "sso", ["Platform"])
    assert node.team_id == "litegate-org-engineering-platform"
    assert set(fresh["teams"]) == {"engineering", "litegate-org-engineering", "litegate-org-engineering-platform"}
    assert {team for team, user in fresh["members"] if user == "bob"} == set(fresh["teams"])
    assert await sync.reconciliation_attempt() is True
    assert "litegate-org-engineering-data" not in fresh["teams"]


@pytest.mark.asyncio
async def test_a_configured_person_who_exists_in_litellm_is_enough(fresh, monkeypatch):
    async def get_user(user_id):
        return {"user_id": user_id, "user_info": {"user_id": user_id, "max_budget": None}}

    monkeypatch.setattr(litellm, "get_user", get_user)
    value = tree().model_dump(exclude_unset=True)
    value["levels"][2]["groups"][0]["members"][0]["userIds"] = ["carol"]
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate(value))
    assert await sync.reconciliation_attempt() is True
    assert ("litegate-org-engineering-platform", "carol") in fresh["members"]


async def emptied(state) -> None:
    """Bob joined Platform, an administrator set its models, and Bob moved to Data."""
    await sync.remember("bob", "bob@example.com", "sso", ["Platform"])
    state["teams"]["litegate-org-engineering-platform"]["models"] = ["gpt-a"]
    await sync.remember("bob", "bob@example.com", "sso", ["Data"])


@pytest.mark.asyncio
async def test_empty_team_in_helm_is_deleted_and_returns_with_its_settings(fresh):
    await emptied(fresh)
    assert await sync.reconciliation_attempt() is True
    assert set(fresh["teams"]) == {"engineering", "litegate-org-engineering", "litegate-org-engineering-data"}
    fresh["calls"].clear()
    assert await sync.reconciliation_attempt() is True  # No create/delete flapping.
    assert not calls(fresh, "/team/new") and not calls(fresh, "/team/delete")

    await sync.remember("dana", "dana@example.com", "sso", ["Platform"])
    assert fresh["teams"]["litegate-org-engineering-platform"]["models"] == ["gpt-a"]


@pytest.mark.asyncio
async def test_empty_teams_that_configuration_names_by_id_are_kept(fresh, monkeypatch):
    await emptied(fresh)
    monkeypatch.setattr(settings, "sso_default_team_id", "litegate-org-engineering-platform")
    assert await sync.reconciliation_attempt() is True
    assert "litegate-org-engineering-platform" in fresh["teams"]
    monkeypatch.setattr(settings, "sso_default_team_id", "")
    monkeypatch.setattr(settings, "organization_hierarchy", tree(Platform="litegate-org-engineering-platform"))
    assert await sync.reconciliation_attempt() is True
    assert "litegate-org-engineering-platform" in fresh["teams"]


@pytest.mark.asyncio
async def test_empty_hierarchy_or_unreadable_litellm_deletes_nothing(fresh, monkeypatch):
    await emptied(fresh)
    before = set(fresh["teams"])
    with monkeypatch.context() as patch:
        patch.setattr(settings, "organization_hierarchy", OrganizationHierarchy())
        assert await sync.reconciliation_attempt() is True
    with monkeypatch.context() as patch:
        patch.setattr(settings, "litellm_url", "http://unreachable.invalid/prefix")
        await sync.reconciliation_attempt()
    assert set(fresh["teams"]) == before


@pytest.mark.asyncio
async def test_a_sign_in_in_progress_keeps_the_empty_team(fresh, monkeypatch):
    await emptied(fresh)
    team = "litegate-org-engineering-platform"
    inspect = retirement._inspect

    async def inspect_then_sign_in(team_id):
        result = await inspect(team_id)
        if team_id == team:  # Recorded after the pass started, before the team is used.
            store.remember("dana", "dana@example.com", "sso", ["Platform"])
        return result

    monkeypatch.setattr(retirement, "_inspect", inspect_then_sign_in)
    await retirement.retire_removed_teams()
    assert team in fresh["teams"]


@pytest.mark.asyncio
async def test_team_deleted_by_hand_in_litellm_is_forgotten(fresh):
    retirement.mark_managed(["gone"])
    assert await retirement.retire_removed_teams() == []
    assert "gone" not in retirement.owned_teams()
    with local_users.connect() as db:
        assert db.execute("SELECT count(*) FROM audit_events WHERE action='organization.retirement'").fetchone()[0] == 0
