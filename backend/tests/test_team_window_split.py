"""Team leaders split each budget window among members; LiteGate moves member budgets."""

import copy
from datetime import datetime
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from app.budget_windows import BudgetWindows
from app.config import settings
from app.models import CurrentUser
from app.routers import api_v1_window_split as routes
from app.routers.api_actor import ApiActor
from app.services import litellm, local_users, organization_client as upstream, team_budget_window_sync as sync
from app.services import team_budget_windows as windows, team_window_split as split_state

BERLIN = ZoneInfo("Europe/Berlin")
MONDAY_9 = datetime(2026, 11, 30, 9, 0, tzinfo=BERLIN)
MONDAY_20 = datetime(2026, 11, 30, 20, 0, tzinfo=BERLIN)
OPENED = "2026-11-30T08:00:00+01:00"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]
SCHEDULE = {
    "timezone": "Europe/Berlin",
    "windows": [
        {"id": "morning", "days": WEEKDAYS, "start": "08:00", "end": "13:00", "default_team_budget": 100},
        {"id": "afternoon", "days": WEEKDAYS, "start": "13:00", "end": "18:00", "default_team_budget": 50},
        {"id": "night", "days": WEEKDAYS, "start": "18:00", "end": "23:00"},
    ],
}
CAPS = {"morning": 100.0, "afternoon": 50.0, "night": None}
MEMBERS = ["a", "b", "leader"]


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "team_budget_windows", BudgetWindows.model_validate(SCHEDULE))
    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "split.db"))
    monkeypatch.setattr(split_state, "_split_teams", set())
    local_users.init_db()


def percent(default=None, **per_window):
    return {"mode": "percent", "default": default or {}, "windows": per_window}


def test_allowances_follow_the_window_mode_and_equal_share():
    saved = percent({"a": 60, "b": 60}, afternoon={"a": 10})
    result = split_state.allowances(saved, CAPS, MEMBERS)
    assert result["morning"] == {"a": 60.0, "b": 60.0, "leader": pytest.approx(100 / 3)}
    # A window's own split replaces the default; others get an equal share.
    assert result["afternoon"] == {"a": 5.0, "b": pytest.approx(50 / 3), "leader": pytest.approx(50 / 3)}
    assert result["night"] == {"a": None, "b": None, "leader": None}
    dollars = split_state.allowances({"mode": "dollars", "default": {"a": 80}, "windows": {}}, CAPS, MEMBERS)
    assert dollars["afternoon"]["a"] == 80.0  # Larger than the window: the team cap stops it.
    assert split_state.allowances(None, CAPS, MEMBERS)["morning"] == {"a": None, "b": None, "leader": None}


@pytest.mark.parametrize(
    "raw",
    [{"mode": "share"}, percent({"a": 101}), percent({"a": -1}), {"mode": "percent", "default": {}, "windows": {"lunch": {}}}],
)
def test_malformed_splits_are_refused(raw):
    with pytest.raises(HTTPException) as refused:
        split_state.validate(raw)
    assert refused.value.status_code == 422


def info(spends=None, limits=None, metadata=None):
    spends, limits = spends or {}, limits or {}
    return {
        "team_info": {
            "team_id": "t",
            "spend": sum(spends.values()),
            "max_budget": None,
            "budget_duration": None,
            "metadata": metadata or {},
            "members_with_roles": [{"user_id": "leader", "role": "admin"}, {"user_id": "a", "role": "user"}, {"user_id": "b", "role": "user"}],
        },
        "team_memberships": [
            {"user_id": user, "spend": spends.get(user, 0), "litellm_budget_table": {"max_budget": limits.get(user)}} for user in MEMBERS
        ],
    }


def test_targets_record_each_members_window_start_and_keep_it():
    saved = percent({"a": 60})
    wanted, record = split_state.targets(info({"a": 7, "b": 2}), MONDAY_9, saved, CAPS)
    assert record == {"window": "morning", "opened_at": OPENED, "start": {"a": 7.0, "b": 2.0, "leader": 0.0}}
    assert wanted == {"a": 67.0, "b": pytest.approx(2 + 100 / 3), "leader": pytest.approx(100 / 3)}
    # Later in the same window the recorded start is kept, so nothing refills.
    again, _ = split_state.targets(info({"a": 30, "b": 2}, metadata={split_state.MEMBERS: record}), MONDAY_9, saved, CAPS)
    assert again["a"] == 67.0
    assert split_state.targets(info(), MONDAY_20, saved, CAPS)[0] == {"a": None, "b": None, "leader": None}


def test_own_raise_compares_every_window():
    lowered = percent({"leader": 10})
    assert split_state.own_raised(None, lowered, CAPS, MEMBERS, "leader") is False
    assert split_state.own_raised(lowered, percent(), CAPS, MEMBERS, "leader") is True
    assert split_state.own_raised(percent(), percent({"a": 90}), CAPS, MEMBERS, "leader") is False


class FakeLiteLLM:
    def __init__(self, monkeypatch, record):
        self.record = record
        self.member_writes = []
        monkeypatch.setattr(upstream, "team_info", AsyncMock(side_effect=self.team_info))
        monkeypatch.setattr(upstream, "request", AsyncMock(side_effect=self.request))
        monkeypatch.setattr(litellm, "update_team", AsyncMock(side_effect=self.update_team))
        monkeypatch.setattr(litellm, "list_user_team_ids", AsyncMock(return_value=["t"]))
        monkeypatch.setattr(
            litellm, "list_teams", AsyncMock(side_effect=lambda **_: {"teams": [copy.deepcopy(record["team_info"])], "total_pages": 1})
        )

    async def team_info(self, team_id):
        return copy.deepcopy(self.record)

    async def update_team(self, team_id, changes):
        self.record["team_info"].update(copy.deepcopy(changes))

    async def request(self, method, path, payload=None, **_):
        assert path == "/team/member_update"
        self.member_writes.append((payload["user_id"], payload["max_budget_in_team"]))
        row = next(row for row in self.record["team_memberships"] if row["user_id"] == payload["user_id"])
        row["litellm_budget_table"]["max_budget"] = payload["max_budget_in_team"]
        return {}

    def limits(self):
        return split_state.limits(self.record)


@pytest.mark.asyncio
async def test_the_window_pass_records_starts_then_moves_member_budgets(monkeypatch):
    fake = FakeLiteLLM(monkeypatch, info({"a": 5}, metadata={split_state.SPLIT: percent({"a": 60})}))
    assert await sync.apply_all(MONDAY_9) == []
    assert fake.record["team_info"]["metadata"][split_state.MEMBERS]["start"]["a"] == 5.0
    assert fake.limits()["a"] == 65.0
    assert split_state.replaces_key_caps("t")
    fake.member_writes.clear()
    assert await sync.apply_all(MONDAY_9) == []
    assert fake.member_writes == []  # Already right: nothing is written twice.
    assert await sync.apply_all(MONDAY_20) == []  # Unlimited window: no member limits.
    assert fake.limits() == {"a": None, "b": None, "leader": None}


@pytest.mark.asyncio
async def test_teams_without_a_split_keep_their_member_budgets_untouched(monkeypatch):
    fake = FakeLiteLLM(monkeypatch, info(limits={"a": 3}))
    await sync.apply_all(MONDAY_9)
    assert fake.member_writes == []
    assert not split_state.replaces_key_caps("t")


@pytest.mark.asyncio
async def test_a_removed_split_clears_the_limits_it_set(monkeypatch):
    record = {"window": "morning", "opened_at": OPENED, "start": {"a": 0, "b": 0, "leader": 0}}
    fake = FakeLiteLLM(monkeypatch, info(limits={"a": 60}, metadata={split_state.MEMBERS: record}))
    await sync.apply_all(MONDAY_9)
    assert fake.limits()["a"] is None
    assert split_state.MEMBERS not in fake.record["team_info"]["metadata"]


@pytest.mark.asyncio
async def test_a_member_budget_litellm_ignores_fails_the_team(monkeypatch):
    fake = FakeLiteLLM(monkeypatch, info(metadata={split_state.SPLIT: percent({"a": 60})}))
    fake.request = AsyncMock(return_value={})
    monkeypatch.setattr(upstream, "request", fake.request)
    assert await sync.apply_all(MONDAY_9) == ["t"]


def actor(user_id="leader", role="user"):
    return ApiActor(CurrentUser(user_id=user_id, email=f"{user_id}@example.test", role=role, auth_source="sso"))


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(windows, "clock", lambda: MONDAY_9)
    monkeypatch.setattr(routes, "clock", lambda: MONDAY_9)
    monkeypatch.setattr(routes, "record_audit", AsyncMock())
    return FakeLiteLLM(monkeypatch, info({"a": 1}))


@pytest.mark.asyncio
async def test_a_team_admin_overcommits_a_member_and_limits_apply_now(api):
    view = await routes.put_split("t", routes.SplitRequest(mode="percent", default={"a": 100, "b": 60}), actor())
    assert view["split"]["default"] == {"a": 100.0, "b": 60.0}
    assert view["allowances"]["morning"] == {"a": 100.0, "b": 60.0, "leader": pytest.approx(100 / 3)}
    assert view["open_window"] == "morning"
    assert api.limits()["a"] == 101.0  # Spend at window start + allowance.
    routes.record_audit.assert_awaited_once()
    assert routes.record_audit.await_args.args[1] == "team.window_split_updated"


@pytest.mark.asyncio
async def test_only_team_admins_and_litegate_admins_manage_a_split(api):
    with pytest.raises(HTTPException) as denied:
        await routes.get_split("t", actor("a"))
    assert denied.value.status_code == 403
    assert (await routes.get_split("t", actor("root", role="admin")))["split"] is None
    assert (await routes.my_split_teams(actor()))["teams"] == [
        {"team_id": "t", "team_alias": None, "path": ["t"], "members": 3, "open_window": "morning", "open_cap": 100, "has_split": False}
    ]
    assert (await routes.my_split_teams(actor("a")))["teams"] == []


@pytest.mark.asyncio
async def test_a_team_admin_cannot_raise_their_own_budget(api):
    # From no limit to $1 is a decrease and allowed; raising it back is not.
    await routes.put_split("t", routes.SplitRequest(mode="dollars", default={"leader": 1}), actor())
    with pytest.raises(HTTPException) as raised:
        await routes.put_split("t", routes.SplitRequest(mode="dollars", default={"leader": 90}), actor())
    assert raised.value.status_code == 403
    with pytest.raises(HTTPException) as reset:
        await routes.reset_split("t", actor())
    assert reset.value.status_code == 403
    # A LiteGate administrator may.
    view = await routes.reset_split("t", actor("root", role="admin"))
    assert view["split"] == {"mode": "dollars", "default": {}, "windows": {}}


@pytest.mark.asyncio
async def test_strangers_cannot_be_given_a_budget(api):
    with pytest.raises(HTTPException) as refused:
        await routes.put_split("t", routes.SplitRequest(mode="percent", default={"zed": 10}), actor())
    assert refused.value.status_code == 422


@pytest.mark.asyncio
async def test_reset_returns_everyone_to_an_equal_share(api):
    await routes.put_split("t", routes.SplitRequest(mode="percent", default={"a": 100}, windows={"afternoon": {"b": 1}}), actor())
    view = await routes.reset_split("t", actor())
    assert view["split"] == {"mode": "percent", "default": {}, "windows": {}}
    assert list(view["allowances"]["morning"].values()) == pytest.approx([100 / 3] * 3)
    assert routes.record_audit.await_args.args[1] == "team.window_split_reset"


def test_a_split_team_drops_hierarchy_key_caps():
    from app.organization import OrganizationHierarchy
    from app.services import organization_key_policy as key_policy

    tree = OrganizationHierarchy.model_validate(
        {"levels": [{"name": "Team", "groups": [{"members": [{"name": "T", "litellmTeamId": "t", "budget": {"perUser": 20, "duration": "30d"}}]}]}]}
    )
    (node,) = tree.nodes.values()
    assert key_policy.key_policy(node) == {"team_id": "t", "max_budget": 20, "budget_duration": "30d"}
    split_state.remember("t", percent())
    assert key_policy.key_policy(node) == {"team_id": "t", "max_budget": None, "budget_duration": None}


@pytest.fixture
def owner_tree(monkeypatch):
    from app.organization import OrganizationHierarchy
    from app.services import organization_access

    tree = OrganizationHierarchy.model_validate(
        {
            "levels": [
                {"name": "Division", "groups": [{"members": [{"name": "Eng", "litellmTeamId": "eng"}]}]},
                {"name": "Team", "groups": [{"parent": "Eng", "members": [{"name": "Platform", "litellmTeamId": "t"}]}]},
            ]
        }
    )
    monkeypatch.setattr(settings, "organization_hierarchy", tree)
    eng = next(node for node in tree.nodes.values() if node.team_id == "eng")
    scope = organization_access.OrganizationScope(roots=(eng.id,))
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=scope))
    return tree


@pytest.mark.asyncio
async def test_a_team_owner_splits_every_team_in_their_scope(api, owner_tree, monkeypatch):
    # The owner is not an admin of the sub-team in LiteLLM, nor even a member.
    monkeypatch.setattr(litellm, "list_user_team_ids", AsyncMock(return_value=[]))
    owner = actor("owner")
    teams = (await routes.my_split_teams(owner))["teams"]
    assert [(team["team_id"], team["path"]) for team in teams] == [("eng", ["Eng"]), ("t", ["Eng", "Platform"])]
    view = await routes.put_split("t", routes.SplitRequest(mode="percent", default={"a": 100}), owner)
    assert view["allowances"]["morning"]["a"] == 100.0


@pytest.mark.asyncio
async def test_the_organization_page_defers_member_budgets_to_the_window_split(monkeypatch, owner_tree):
    from app.routers import budgets
    from app.services import organization_access

    monkeypatch.setattr(settings, "hierarchical_budgets_enabled", True)
    monkeypatch.setattr(budgets.native, "capabilities", AsyncMock(return_value={"supported": False, "version": None, "reasons": []}))
    owner = actor("owner")
    view = await budgets.budget_view(owner)
    assert {group["member_budgets_in"] for group in view["groups"]} == {"my-teams"}
    with pytest.raises(HTTPException) as refused:
        await budgets.edit_override(view["groups"][1]["id"], "a", budgets.UserEdit(revision=0, amount=5), owner)
    assert refused.value.status_code == 409
    monkeypatch.setattr(organization_access, "resolve_scope", AsyncMock(return_value=organization_access.GLOBAL_SCOPE))
    assert {group["member_budgets_in"] for group in (await budgets.budget_view(actor("root", role="admin")))["groups"]} == {"member-split"}
    monkeypatch.setattr(settings, "team_budget_windows", None)
    assert {group["member_budgets_in"] for group in (await budgets.budget_view(owner))["groups"]} == {None}
