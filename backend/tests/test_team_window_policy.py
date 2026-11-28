"""Organization teams under budget windows: the window owns max_budget, no reset period."""

from unittest.mock import AsyncMock

import pytest

from app.budget_windows import BudgetWindows
from app.config import settings
from app.organization import OrganizationHierarchy
from app.services import litellm, organization_bindings, organization_client as upstream, organization_key_policy as key_policy
from app.services import organization_reports as reports
from app.services.team_window_policy import policy_mismatch, team_policy
from tests.test_budget_enforcement import org  # noqa: F401 - fixture
from tests.test_litellm_snapshot import team_page, use_bulk_listings
from tests.test_organization_config import example

SCHEDULE = {"timezone": "UTC", "windows": [{"id": "day", "start": "08:00", "end": "18:00", "default_team_budget": 40}]}


@pytest.fixture
def windows_on(monkeypatch):
    monkeypatch.setattr(settings, "team_budget_windows", BudgetWindows.model_validate(SCHEDULE))


def test_policy_without_windows_is_unchanged(monkeypatch):
    monkeypatch.setattr(settings, "team_budget_windows", None)
    assert team_policy("30d") == {"max_budget": None, "budget_duration": "30d"}
    assert policy_mismatch({"max_budget": 222.6, "budget_duration": None}, "30d") is True
    assert policy_mismatch({"max_budget": None, "budget_duration": "30d"}, "30d") is False


def test_policy_with_windows_leaves_the_cap_to_the_timer(windows_on):
    assert team_policy("30d") == {"budget_duration": None}
    assert policy_mismatch({"max_budget": 222.6, "budget_duration": None}, "30d") is False
    assert policy_mismatch({"max_budget": None, "budget_duration": "30d"}, "30d") is True


@pytest.mark.asyncio
async def test_new_root_team_is_created_without_a_reset_period(windows_on, monkeypatch):
    root = OrganizationHierarchy.model_validate(example()).roots[0]
    create = AsyncMock(return_value={"team_id": root.team_id})
    monkeypatch.setattr(litellm, "get_team", AsyncMock(return_value=None))
    monkeypatch.setattr(litellm, "create_team", create)
    monkeypatch.setattr(organization_bindings, "require", AsyncMock())
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value={"team_info": {}}))
    await upstream.sync_root(root)
    sent = create.await_args.args[0]
    assert sent["budget_duration"] is None and "max_budget" not in sent


@pytest.mark.asyncio
async def test_finish_team_keeps_the_window_cap_and_clears_the_reset(windows_on, monkeypatch):
    root = OrganizationHierarchy.model_validate(example()).roots[0]
    team = {"max_budget": 222.6, "budget_duration": "30d", "metadata": {}}
    verified = {"team_info": {**team, "budget_duration": None}}
    update = AsyncMock()
    keys = AsyncMock(side_effect=AssertionError("no key scan: the shared cap is not being removed"))
    monkeypatch.setattr(upstream, "team_info", AsyncMock(side_effect=[{"team_info": team}, verified]))
    monkeypatch.setattr(litellm, "update_team", update)
    monkeypatch.setattr(litellm, "list_keys", keys)
    assert await key_policy.finish_team(root) == verified
    update.assert_awaited_once_with(root.team_id, {"budget_duration": None})


@pytest.mark.asyncio
async def test_finish_team_without_windows_still_clears_the_shared_cap(monkeypatch):
    monkeypatch.setattr(settings, "team_budget_windows", None)
    root = OrganizationHierarchy.model_validate(example()).roots[0]
    team = {"max_budget": None, "budget_duration": None, "metadata": {}}
    verified = {"team_info": {**team, "budget_duration": root.duration}}
    update = AsyncMock()
    monkeypatch.setattr(upstream, "team_info", AsyncMock(side_effect=[{"team_info": team}, verified]))
    monkeypatch.setattr(litellm, "update_team", update)
    await key_policy.finish_team(root)
    update.assert_awaited_once_with(root.team_id, {"budget_duration": root.duration})


@pytest.mark.asyncio
async def test_reports_accept_window_capped_teams(org, windows_on, monkeypatch):  # noqa: F811 - fixture
    hierarchy = org()
    use_bulk_listings(monkeypatch)
    listed = [{"team_id": node.team_id, "spend": 3, "max_budget": 43, "budget_duration": None} for node in hierarchy.nodes.values()]
    monkeypatch.setattr(litellm, "list_teams", AsyncMock(return_value=team_page(listed)))
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value={"team_info": listed[0]}))
    overview = await reports.overview()
    assert all(group["sync_error"] is None for group in overview["groups"])
    node = next(iter(hierarchy.nodes.values()))
    assert (await reports.group_detail(node.id))["sync_error"] is None
