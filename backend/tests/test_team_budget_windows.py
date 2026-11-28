"""TEAM_BUDGET_WINDOWS: one shared schedule, a per-team amount per window."""

from datetime import datetime
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.budget_windows import BudgetWindows
from app.config import Settings, settings
from app.main import app
from app.organization import OrganizationHierarchy
from app.rate_limit import _key_ops
from app.routers import auth
from app.services import litellm, local_users, organization_client as upstream, team_budget_windows as windows
from app.services.team_window_state import STATE

MORNING = "sched:Europe/Berlin:mon,tue,wed,thu,fri:08:00-13:00"
AFTERNOON = "sched:Europe/Berlin:mon,tue,wed,thu,fri:13:00-18:00"
SCHEDULE = {
    "timezone": "Europe/Berlin",
    "windows": [
        {"id": "morning", "days": ["mon", "tue", "wed", "thu", "fri"], "start": "08:00", "end": "13:00"},
        {"id": "afternoon", "days": ["fri", "thu", "wed", "tue", "mon"], "start": "13:00", "end": "18:00"},
    ],
}


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "team_budget_windows", BudgetWindows.model_validate(SCHEDULE))
    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy())
    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "windows.db"))
    monkeypatch.setattr(settings, "admin_emails", "")
    monkeypatch.setattr(settings, "admin_groups", "")
    monkeypatch.setattr(settings, "inherit_litellm_admin", False)
    _key_ops.clear()
    local_users.init_db()


def admin():
    return {"Authorization": "Bearer " + auth._make_jwt("a", "a@example.com", "admin")}


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


BERLIN = ZoneInfo("Europe/Berlin")
MONDAY_9 = datetime(2026, 11, 30, 9, 0, tzinfo=BERLIN)
OPENED = "2026-11-30T08:00:00+01:00"


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    monkeypatch.setattr(windows, "clock", lambda: MONDAY_9)


def team(spend=0, **info):
    return {"team_info": {"team_id": "t1", "spend": spend, **info}}


def configured(value):
    return Settings(litellm_master_key="sk-test", jwt_secret="x" * 32, team_budget_windows=value)


def test_labels_match_litellm_and_blank_disables():
    config = configured(SCHEDULE).team_budget_windows
    assert [window["label"] for window in config.public()["windows"]] == [MORNING, AFTERNOON]
    assert configured("").team_budget_windows is None


@pytest.mark.parametrize(
    "change",
    [
        {"timezone": "Mars/Base"},
        {"windows": [{"id": "a", "start": "08:00", "end": "13:00"}, {"id": "b", "start": "12:00", "end": "14:00"}]},
        {"windows": [{"id": "a", "days": [], "start": "08:00", "end": "09:00"}]},
        {"windows": [{"id": "a", "start": "8:00", "end": "09:00"}]},
        {"windows": [{"id": "a", "start": "08:00", "end": "09:00"}, {"id": "a", "start": "10:00", "end": "11:00"}]},
        {"windows": [{"id": "Morning Shift", "start": "08:00", "end": "09:00"}]},
        {"windows": [{"start": "08:00", "end": "09:00"}]},
        {"team_budget_overrides": {"product": {"evening": 5}}},
        {"team_budget_overrides": {"product": {"morning": -1}}},
        {"team_budget_overrides": {"": {"morning": 1}}},
        {
            "windows": [
                {"id": "a", "days": ["sun"], "start": "22:00", "end": "06:00"},
                {"id": "b", "days": ["mon"], "start": "05:00", "end": "07:00"},
            ]
        },
    ],
)
def test_invalid_schedules_fail_at_startup(change):
    with pytest.raises(ValidationError):
        configured({**SCHEDULE, **change})


def with_defaults(monkeypatch, morning, afternoon, teams=None):
    schedule = {
        **SCHEDULE,
        "windows": [{**SCHEDULE["windows"][0], "default_team_budget": morning}, {**SCHEDULE["windows"][1], "default_team_budget": afternoon}],
        "team_budget_overrides": teams or {},
    }
    monkeypatch.setattr(settings, "team_budget_windows", BudgetWindows.model_validate(schedule))


@pytest.mark.asyncio
async def test_configured_team_caps_win_and_are_locked(monkeypatch):
    with_defaults(monkeypatch, 40, 10, {"t1": {"morning": 15}, "research": {"morning": None}})
    custom = {"team_id": "t1", "metadata": {windows.OVERRIDES: {"morning": 2, "afternoon": 3}}}
    assert windows.caps(windows.overrides(custom), "t1") == {"morning": 15, "afternoon": 3}
    assert windows.caps({}, "research") == {"morning": None, "afternoon": 10}
    assert windows.decorate(custom) == {"window_budgets": {"afternoon": 3}, "window_config": {"morning": 15}}
    with pytest.raises(HTTPException) as locked:
        windows.choose(custom, {"morning": 5})
    assert locked.value.status_code == 409
    assert windows.choose(custom, {"morning": "config"}) == {"afternoon": 3}
    # Configuration also applies to a team created with a configured ID, and is hidden publicly.
    created = await windows.apply(None, {"team_id": "research"}, None)
    assert created["max_budget"] is None and "budget_limits" not in created
    assert "team_budget_overrides" not in settings.team_budget_windows.public()


def test_teams_follow_defaults_unless_they_override(monkeypatch):
    with_defaults(monkeypatch, 40, 10)
    marked = {"metadata": {"owner": "ops", windows.OVERRIDES: {"afternoon": None, "gone": 3}}}
    assert windows.overrides(marked) == {"afternoon": None}
    assert windows.caps(windows.overrides(marked)) == {"morning": 40, "afternoon": None}
    assert windows.choose(marked, {"morning": 2, "afternoon": "config"}) == {"morning": 2}
    with pytest.raises(HTTPException) as unknown:
        windows.choose(marked, {"Evening": 1})
    assert unknown.value.status_code == 422


def test_utc_offsets_become_fixed_iana_zones():
    config = configured({**SCHEDULE, "timezone": "UTC+2"}).team_budget_windows
    assert config.public()["timezone"] == "UTC+2" and config.public()["zone"] == "Etc/GMT-2"
    assert config.label(config.windows[0]) == "sched:Etc/GMT-2:mon,tue,wed,thu,fri:08:00-13:00"
    assert config.schedule(config.windows[0])["timezone"] == "Etc/GMT-2"
    assert configured({**SCHEDULE, "timezone": "UTC-5"}).team_budget_windows.zone == "Etc/GMT+5"
    assert configured({**SCHEDULE, "timezone": "UTC+0"}).team_budget_windows.zone == "UTC"
    for invalid in ("UTC+15", "UTC-13", "UTC+5:30"):
        with pytest.raises(ValidationError):
            configured({**SCHEDULE, "timezone": invalid})


@pytest.mark.asyncio
async def test_portal_config_exposes_the_schedule(monkeypatch):
    async with client() as browser:
        enabled = (await browser.get("/api/portal-config")).json()["team_budget_windows"]
        monkeypatch.setattr(settings, "team_budget_windows", None)
        disabled = (await browser.get("/api/portal-config")).json()["team_budget_windows"]
    assert [window["id"] for window in enabled["windows"]] == ["morning", "afternoon"]
    assert disabled is None


@pytest.mark.asyncio
async def test_default_caps_are_admin_only(monkeypatch):
    with_defaults(monkeypatch, 40, None)
    user = {"Authorization": "Bearer " + auth._make_jwt("u", "u@example.com")}
    async with client() as browser:
        public = (await browser.get("/api/portal-config")).json()["team_budget_windows"]
        schedule = await browser.get("/api/v1/budget-windows", headers=admin())
        denied = await browser.get("/api/v1/budget-windows", headers=user)
    assert all("default_team_budget" not in window for window in public["windows"])
    assert [window["default_team_budget"] for window in schedule.json()["windows"]] == [40, None]
    assert "key_budget_duration" not in schedule.json() and denied.status_code == 403


def test_weekend_and_single_day_windows_and_team_overrides_by_id():
    config = configured(
        {
            "timezone": "UTC",
            "windows": [
                {"id": "weekend", "days": ["sat", "sun"], "start": "00:00", "end": "00:00", "default_team_budget": 10},
                {"id": "nights", "days": ["mon", "tue", "wed", "thu"], "start": "22:00", "end": "06:00"},
                {"id": "friday", "days": ["fri"], "start": "09:00", "end": "17:00", "default_team_budget": 5},
            ],
            "team_budget_overrides": {"product": {"friday": 20}, "research": {"weekend": None}},
        }
    ).team_budget_windows
    assert [window.id for window in config.windows] == ["weekend", "nights", "friday"]
    assert config.team_budget_overrides == {"product": {"friday": 20}, "research": {"weekend": None}}


@pytest.mark.asyncio
async def test_create_and_update_set_the_open_windows_cap(monkeypatch):
    with_defaults(monkeypatch, None, 6)
    create = AsyncMock(return_value={"team_id": "t1"})
    update = AsyncMock(return_value={"team_id": "t1"})
    monkeypatch.setattr(litellm, "create_team", create)
    monkeypatch.setattr(litellm, "update_team", update)
    state = {"window": "morning", "opened_at": OPENED, "start_spend": 10, "cap": None}
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=team(spend=25, metadata={STATE: state})))
    async with client() as browser:
        created = await browser.post("/api/v1/teams", json={"team_alias": "T", "window_budgets": {"morning": 2}}, headers=admin())
        bare = await browser.post("/api/v1/teams", json={"team_alias": "U"}, headers=admin())
        capped = await browser.patch("/api/v1/teams/t1", json={"window_budgets": {"morning": 30}}, headers=admin())
        renamed = await browser.patch("/api/v1/teams/t1", json={"team_alias": "V"}, headers=admin())
    assert {created.status_code, bare.status_code} == {201} and {capped.status_code, renamed.status_code} == {200}
    first, second = (call.args[0] for call in create.await_args_list)
    assert (first["max_budget"], first["budget_duration"], "budget_limits" in first) == (2, None, False)
    assert first["metadata"][STATE] == {"window": "morning", "opened_at": OPENED, "start_spend": 0.0, "cap": 2}
    assert second["max_budget"] is None and second["metadata"][windows.OVERRIDES] == {}
    # The window's spend so far (25 - 10) counts against the new cap: no refill.
    sent = update.await_args_list[0].args[1]
    assert sent["max_budget"] == 40 and sent["metadata"][STATE]["start_spend"] == 10
    assert update.await_args_list[1].args[1] == {"team_alias": "V"}


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["max_budget", "budget_duration"])
async def test_own_budget_fields_are_rejected(monkeypatch, field):
    value = {"max_budget": 9, "budget_duration": "30d", "budget_limits": []}[field]
    monkeypatch.setattr(litellm, "create_team", AsyncMock())
    monkeypatch.setattr(litellm, "update_team", AsyncMock())
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=team()))
    async with client() as browser:
        created = await browser.post("/api/v1/teams", json={"team_alias": "T", field: value}, headers=admin())
        updated = await browser.patch("/api/v1/teams/t1", json={field: value}, headers=admin())
    for response in (created, updated):
        assert response.status_code == 422
        assert f"{field} is managed by the budget windows" in response.text
    assert litellm.create_team.await_count == 0 and litellm.update_team.await_count == 0


@pytest.mark.asyncio
async def test_raw_budget_limits_are_rejected():
    for team_id in (None, "t1"):
        with pytest.raises(HTTPException) as raw:
            await windows.apply(team_id, {"budget_limits": []}, None)
        assert raw.value.status_code == 422 and "budget_limits is managed by the budget windows" in raw.value.detail


@pytest.mark.asyncio
async def test_unconfigured_windows_are_rejected_and_fields_pass_through(monkeypatch):
    monkeypatch.setattr(settings, "team_budget_windows", None)
    with pytest.raises(HTTPException) as off:
        await windows.apply(None, {}, {"morning": 1})
    assert off.value.status_code == 422
    assert await windows.apply(None, {"max_budget": 5}, None) == {"max_budget": 5}


@pytest.mark.asyncio
async def test_managed_teams_get_window_caps_but_not_plain_budget_edits(monkeypatch):
    from tests.test_organization_config import example

    monkeypatch.setattr(settings, "organization_hierarchy", OrganizationHierarchy.model_validate(example()))
    update = AsyncMock(return_value={"team_id": "engineering"})
    monkeypatch.setattr(litellm, "update_team", update)
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=team()))
    async with client() as browser:
        caps = await browser.patch("/api/v1/teams/engineering", json={"window_budgets": {"morning": 4}}, headers=admin())
        plain = await browser.patch("/api/v1/teams/engineering", json={"max_budget": 4}, headers=admin())
    assert caps.status_code == 200 and update.await_args.args[1]["max_budget"] == 4
    assert plain.status_code in (409, 422)
    assert update.await_count == 1


@pytest.mark.asyncio
async def test_usage_reports_each_window_from_litegate_state(monkeypatch):
    with_defaults(monkeypatch, 40, None)
    state = {"window": "morning", "opened_at": OPENED, "start_spend": 150, "cap": 40}
    info = team(spend=182.6, metadata={STATE: state, windows.OVERRIDES: {"afternoon": 5}})
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value=info))
    async with client() as browser:
        response = await browser.get("/api/v1/teams/t1/budget-windows", headers=admin())
        denied = await browser.get("/api/v1/teams/t1/budget-windows", headers={"Authorization": "Bearer " + auth._make_jwt("u", "u@example.com")})
    assert denied.status_code == 403
    morning, afternoon = response.json()["windows"]
    assert (morning["max_budget"], morning["active"], morning["source"]) == (40, True, "config")
    assert morning["current_spend"] == pytest.approx(32.6)
    assert (afternoon["max_budget"], afternoon["current_spend"], afternoon["active"], afternoon["source"]) == (5, 0, False, "custom")
    assert afternoon["next_start"] == "2026-11-30T13:00:00+01:00"
    assert morning["next_start"] == "2026-12-01T08:00:00+01:00"


@pytest.mark.asyncio
async def test_advanced_update_keeps_window_state(monkeypatch):
    from app.services import policy_team_update

    with_defaults(monkeypatch, 40, 10)
    stale = {"window": None, "opened_at": None, "start_spend": None, "cap": None}
    current = {"team_id": "t1", "spend": 3, "metadata": {"owner": "ops", windows.OVERRIDES: {"morning": 5}, STATE: stale}}
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value={"team_info": current}))
    update = AsyncMock(return_value={"team_id": "t1"})
    monkeypatch.setattr(litellm, "update_team", update)
    changes = await windows.apply("t1", {"team_alias": "T"}, {"morning": None})
    await policy_team_update.update("t1", changes)
    sent = update.await_args.args[1]
    # Other metadata is still the server's copy; window choices and state are the new ones.
    assert sent["metadata"]["owner"] == "ops"
    assert sent["metadata"][windows.OVERRIDES] == {"morning": None}
    assert sent["metadata"][STATE] == {"window": "morning", "opened_at": OPENED, "start_spend": 3, "cap": None}
    assert sent["max_budget"] is None and "budget_limits" not in sent
