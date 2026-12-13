"""Native scheduled team budgets: detection, payloads, switch-over and the window timer."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from app.budget_windows import BudgetWindows
from app.config import settings
from app.services import litellm, local_users, organization_client as upstream, team_budget_window_sync as sync
from app.services import team_budget_windows as windows, team_window_native as native, team_window_split as split_state
from app.services.team_window_state import STATE
from tests.test_team_window_split import FakeLiteLLM, info, percent

BERLIN = ZoneInfo("Europe/Berlin")
MONDAY_9 = datetime(2026, 11, 30, 9, 0, tzinfo=BERLIN)
MONDAY_13 = datetime(2026, 11, 30, 13, 0, tzinfo=BERLIN)
MONDAY_LATE = datetime(2026, 11, 30, 23, 30, tzinfo=BERLIN)
OPENED = "2026-11-30T08:00:00+01:00"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]
MORNING = "sched:Europe/Berlin:mon,tue,wed,thu,fri:08:00-13:00"
MORNING_SCHEDULE = {"timezone": "Europe/Berlin", "days": WEEKDAYS, "start": "08:00", "end": "13:00"}
SCHEDULE = {
    "timezone": "Europe/Berlin",
    "windows": [
        {"id": "morning", "days": WEEKDAYS, "start": "08:00", "end": "13:00", "default_team_budget": 100},
        {"id": "afternoon", "days": WEEKDAYS, "start": "13:00", "end": "18:00", "default_team_budget": 50},
        {"id": "night", "days": WEEKDAYS, "start": "18:00", "end": "23:00"},
    ],
}
AFTERNOON_SCHEDULE = {"timezone": "Europe/Berlin", "days": WEEKDAYS, "start": "13:00", "end": "18:00"}
NATIVE_LIMITS = [{"max_budget": 100, "schedule": MORNING_SCHEDULE}, {"max_budget": 50, "schedule": AFTERNOON_SCHEDULE}]
COUNTED = {"window": "morning", "opened_at": OPENED, "start_spend": 10, "cap": 100}


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "team_budget_windows", BudgetWindows.model_validate(SCHEDULE))
    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "native.db"))
    monkeypatch.setattr(split_state, "_split_teams", set())
    monkeypatch.setattr(native, "_native", True)
    local_users.init_db()


def native_team(**fields):
    """A team LiteLLM already enforces natively, as LiteLLM echoes it."""
    limits = [
        {"max_budget": 100, "schedule": MORNING_SCHEDULE, "budget_duration": MORNING, "window_start": OPENED, "reset_at": None},
        {"max_budget": 50, "schedule": AFTERNOON_SCHEDULE, "budget_duration": MORNING.replace("08:00-13:00", "13:00-18:00")},
    ]
    return {
        "team_id": "t",
        "spend": 30,
        "max_budget": None,
        "budget_duration": None,
        "budget_limits": limits,
        "metadata": {STATE: native.NATIVE, windows.OVERRIDES: {}},
        **fields,
    }


def probe(monkeypatch, created=None, readback=None):
    create = AsyncMock(side_effect=created) if isinstance(created, Exception) else AsyncMock(return_value=created or {})
    delete = AsyncMock()
    monkeypatch.setattr(native, "_native", None)
    monkeypatch.setattr(litellm, "create_team", create)
    monkeypatch.setattr(litellm, "delete_team", delete)
    monkeypatch.setattr(upstream, "request", AsyncMock(return_value={"team_info": readback or {}}))
    return create, delete


@pytest.mark.asyncio
async def test_detects_native_support_from_the_echoed_schedule_once(monkeypatch, caplog):
    caplog.set_level("INFO")
    echoed = {"budget_limits": [{"max_budget": 0, "schedule": MORNING_SCHEDULE, "budget_duration": MORNING}]}
    create, delete = probe(monkeypatch, readback=echoed)
    assert await native.detect() is True
    (entry,) = create.await_args.args[0]["budget_limits"]
    # Written without budget_duration: LiteLLM derives it from the schedule.
    assert entry == {"max_budget": 0, "schedule": MORNING_SCHEDULE}
    delete.assert_awaited_once_with(create.await_args.args[0]["team_id"])
    assert await native.detect() is True and create.await_count == 1
    assert "enforces them natively" in caplog.text


@pytest.mark.asyncio
async def test_a_rejected_schedule_keeps_litegate_enforcement(monkeypatch, caplog):
    caplog.set_level("INFO")
    probe(monkeypatch, created=HTTPException(502, "LiteLLM team operation returned 422: budget_duration required"))
    assert await native.detect() is False
    assert native.mode() is False and "LiteGate enforces them" in caplog.text


@pytest.mark.asyncio
async def test_a_silently_dropped_schedule_keeps_litegate_enforcement(monkeypatch):
    _, delete = probe(monkeypatch, readback={"budget_limits": []})
    assert await native.detect() is False
    delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_unreachable_litellm_is_asked_again_later(monkeypatch):
    probe(monkeypatch, created=HTTPException(503, "LiteLLM is unavailable"))
    assert await native.detect() is None
    assert native.mode() is None


def test_native_payload_has_schedules_only_for_capped_windows_and_keeps_plain_entries():
    plain = {"budget_duration": "7d", "max_budget": 9, "window_start": "2026-11-28T00:00:00+00:00", "reset_at": None}
    team = {"team_id": "t", "spend": 30, "max_budget": 130, "budget_limits": [plain], "metadata": {"owner": "ops"}}
    update = native.plan(team, MONDAY_LATE)
    assert update == {
        "max_budget": None,
        "budget_duration": None,
        # The unlimited night window has no entry; the plain entry is passed back as read.
        "budget_limits": [{key: value for key, value in plain.items() if value is not None}, *NATIVE_LIMITS],
        "metadata": {"owner": "ops", STATE: native.NATIVE, windows.OVERRIDES: {}},
    }
    assert all("budget_duration" not in entry for entry in update["budget_limits"][1:])


def test_a_native_team_that_is_right_needs_nothing_and_custom_caps_rewrite_it():
    assert native.plan(native_team(), MONDAY_9) == {}
    update = native.plan(native_team(), MONDAY_9, {"morning": 5, "afternoon": None})
    assert update["budget_limits"] == [{"max_budget": 5, "schedule": MORNING_SCHEDULE}]
    assert update["metadata"][windows.OVERRIDES] == {"morning": 5, "afternoon": None}


def test_switching_on_waits_while_litegate_counts_the_open_window():
    team = {"team_id": "t", "spend": 30, "max_budget": 110, "budget_duration": None, "metadata": {STATE: COUNTED, windows.OVERRIDES: {}}}
    # Mid-window LiteGate keeps its own cap, so the morning cap is not given twice.
    assert native.plan(team, MONDAY_9) == {}
    # At the next window's edge, and outside every window, the team switches.
    assert native.plan(team, MONDAY_13)["budget_limits"] == NATIVE_LIMITS
    assert native.plan(team, MONDAY_LATE)["metadata"][STATE] == native.NATIVE
    # A new team has spent nothing, so it starts native at once.
    assert native.plan({"team_id": "new", "spend": 0}, MONDAY_9, {}, created=True)["budget_limits"] == NATIVE_LIMITS


def test_a_downgrade_mid_window_holds_the_team_at_its_spend_until_the_window_ends(monkeypatch):
    monkeypatch.setattr(native, "_native", False)
    update = native.plan(native_team(), MONDAY_9)
    hold = {"mode": native.HOLD, "window": "morning", "opened_at": OPENED, "spend": 30.0}
    assert update["max_budget"] == 30 and update["budget_duration"] is None
    assert update["metadata"][STATE] == hold and update["budget_limits"] == []
    # Recorded, so a later pass (or a restart) keeps the same hold as spend creeps up.
    held = {**native_team(), "spend": 31, "max_budget": 30, "budget_limits": [], "metadata": update["metadata"]}
    assert native.plan(held, MONDAY_9.replace(hour=12)) == {}
    # Even a later answer that LiteLLM is native again does not reopen this window.
    monkeypatch.setattr(native, "_native", True)
    assert native.plan(held, MONDAY_9.replace(hour=12)) == {}
    # The next window is LiteGate's own (or native, once supported): start from the spend then.
    monkeypatch.setattr(native, "_native", False)
    nxt = native.plan(held, MONDAY_13)
    assert nxt["max_budget"] == 31 + 50 and nxt["metadata"][STATE]["window"] == "afternoon"


def test_a_downgrade_outside_windows_switches_straight_to_litegate(monkeypatch):
    monkeypatch.setattr(native, "_native", False)
    update = native.plan(native_team(), MONDAY_LATE)
    assert update["budget_limits"] == [] and update["max_budget"] is None
    assert update["metadata"][STATE]["window"] is None


def test_a_schedule_change_waits_for_the_window_to_end_but_caps_apply_now(monkeypatch):
    changed = {**SCHEDULE, "windows": [{**SCHEDULE["windows"][0], "default_team_budget": 80}, *SCHEDULE["windows"][1:]]}
    changed["windows"][1] = {**changed["windows"][1], "end": "17:00"}
    monkeypatch.setattr(settings, "team_budget_windows", BudgetWindows.model_validate(changed))
    team = native_team()
    # Mid-window: the morning cap moves now under its unchanged label; the old afternoon entry stays.
    update = native.plan(team, MONDAY_9)
    assert update["budget_limits"] == [{"max_budget": 80, "schedule": MORNING_SCHEDULE}, NATIVE_LIMITS[1]]
    # Outside every window the new schedule is written.
    later = native.plan(team, MONDAY_LATE)
    assert later["budget_limits"][1] == {"max_budget": 50, "schedule": {**AFTERNOON_SCHEDULE, "end": "17:00"}}


def test_a_cap_only_change_applies_mid_window():
    update = native.plan(native_team(), MONDAY_9, {"morning": 5})
    assert update["budget_limits"] == [{"max_budget": 5, "schedule": MORNING_SCHEDULE}, NATIVE_LIMITS[1]]


def test_unknown_mode_keeps_each_team_as_it_is(monkeypatch):
    monkeypatch.setattr(native, "_native", None)
    assert native.plan(native_team(), MONDAY_LATE) == {}
    created = native.plan({"team_id": "t", "spend": 0}, datetime(2026, 11, 30, 20, 0, tzinfo=BERLIN), created=True)
    assert "budget_limits" not in created and created["metadata"][STATE]["window"] == "night"


@pytest.mark.asyncio
async def test_usage_reads_the_open_period_from_budget_limits_usage(monkeypatch):
    monkeypatch.setattr(windows, "clock", lambda: MONDAY_9)
    record = native_team(budget_limits_usage={MORNING: {"current_spend": 3.5, "active": True}})
    monkeypatch.setattr(upstream, "team_info", AsyncMock(return_value={"team_info": record}))
    result = await windows.usage("t")
    morning, afternoon, night = result["windows"]
    assert (morning["current_spend"], morning["active"], morning["max_budget"]) == (3.5, True, 100)
    assert (afternoon["current_spend"], afternoon["active"], night["max_budget"]) == (0, False, None)


@pytest.mark.asyncio
async def test_create_writes_native_budgets(monkeypatch):
    monkeypatch.setattr(windows, "clock", lambda: MONDAY_9)
    changes = await windows.apply(None, {"team_id": "new", "team_alias": "New"}, {"morning": 7})
    assert changes["budget_limits"] == [{"max_budget": 7, "schedule": MORNING_SCHEDULE}, NATIVE_LIMITS[1]]
    assert changes["max_budget"] is None and changes["metadata"][STATE] == native.NATIVE


@pytest.mark.asyncio
async def test_the_timer_skips_native_teams_without_member_splits(monkeypatch):
    listed = [native_team(team_id="quiet"), native_team(team_id="other", spend=99)]
    monkeypatch.setattr(litellm, "list_teams", AsyncMock(return_value={"teams": listed, "total_pages": 1}))
    team_info = AsyncMock()
    update = AsyncMock()
    monkeypatch.setattr(upstream, "team_info", team_info)
    monkeypatch.setattr(litellm, "update_team", update)
    assert await sync.apply_all(MONDAY_13) == []
    assert team_info.await_count == 0 and update.await_count == 0


@pytest.mark.asyncio
async def test_member_splits_still_move_on_native_teams(monkeypatch):
    record = info({"a": 5}, metadata={split_state.SPLIT: percent({"a": 60}), STATE: native.NATIVE, windows.OVERRIDES: {}})
    record["team_info"]["budget_limits"] = native_team()["budget_limits"]
    fake = FakeLiteLLM(monkeypatch, record)
    assert await sync.apply_all(MONDAY_9) == []
    assert fake.limits()["a"] == 65.0
    # The team's own native budgets were not rewritten.
    assert fake.record["team_info"]["budget_limits"] == native_team()["budget_limits"]
    assert fake.record["team_info"]["max_budget"] is None


@pytest.mark.asyncio
async def test_cleanup_removes_native_budgets_when_windows_are_off(monkeypatch):
    monkeypatch.setattr(settings, "team_budget_windows", None)
    team = native_team(budget_limits=[{"budget_duration": "7d", "max_budget": 9}, *native_team()["budget_limits"]])
    monkeypatch.setattr(litellm, "list_teams", AsyncMock(return_value={"teams": [team], "total_pages": 1}))
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_team", update)
    assert await sync.cleanup() == 1
    assert update.await_args.args[1] == {
        "max_budget": None,
        "metadata": {windows.OVERRIDES: {}},
        "budget_limits": [{"budget_duration": "7d", "max_budget": 9}],
    }


@pytest.mark.asyncio
async def test_the_timer_detects_at_startup_and_rechecks_every_team_once_known(monkeypatch):
    now = [MONDAY_9.replace(hour=12, minute=50)]
    monkeypatch.setattr(sync, "clock", lambda: now[0])
    answers = [None, True]

    async def detect():
        native._native = answers.pop(0) if answers else native._native
        return native._native

    calls = []

    async def apply_all(at, only=None):
        calls.append(only)
        return []

    async def sleep(seconds):
        now[0] += timedelta(seconds=seconds)
        if len(calls) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(native, "_native", None)
    monkeypatch.setattr(native, "detect", detect)
    monkeypatch.setattr(sync, "apply_all", apply_all)
    monkeypatch.setattr(sync.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await sync.run()
    # Unknown at startup; known a minute later, so every team is checked again.
    assert calls == [None, None] and native.mode() is True
