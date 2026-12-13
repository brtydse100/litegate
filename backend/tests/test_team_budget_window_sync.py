"""The window timer: startup catch-up, edges, retries and windows-off cleanup."""

import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from app.budget_windows import BudgetWindows
from app.config import settings
from app.services import litellm, local_users, organization_client as upstream, team_budget_window_sync as sync, team_budget_windows as windows
from app.services import team_window_native
from app.services.team_window_state import STATE

BERLIN = ZoneInfo("Europe/Berlin")
MONDAY_9 = datetime(2026, 11, 30, 9, 0, tzinfo=BERLIN)
OPENED = "2026-11-30T08:00:00+01:00"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]
SCHEDULE = {
    "timezone": "Europe/Berlin",
    "windows": [
        {"id": "morning", "days": WEEKDAYS, "start": "08:00", "end": "13:00", "default_team_budget": 40},
        {"id": "afternoon", "days": WEEKDAYS, "start": "13:00", "end": "18:00"},
    ],
}


@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "team_budget_windows", BudgetWindows.model_validate(SCHEDULE))
    monkeypatch.setattr(settings, "local_users_db_path", str(tmp_path / "sync.db"))
    # LiteLLM without scheduled team budgets: LiteGate enforces the windows.
    monkeypatch.setattr(team_window_native, "_native", False)
    local_users.init_db()


def audits():
    with local_users.connect() as db:
        return [dict(row) for row in db.execute("SELECT action, outcome, details_json AS details FROM audit_events").fetchall()]


def listing(monkeypatch, teams, fresh=None):
    """List these teams; team info returns ``fresh`` records (default: the listed ones)."""
    monkeypatch.setattr(litellm, "list_teams", AsyncMock(return_value={"teams": teams, "total_pages": 1}))
    records = {team["team_id"]: team for team in (fresh or teams)}

    async def info(team_id):
        return {"team_info": records[team_id]}

    monkeypatch.setattr(upstream, "team_info", AsyncMock(side_effect=info))


@pytest.mark.asyncio
async def test_sparse_listing_rows_are_read_in_full_before_writing(monkeypatch):
    full = {"team_id": "t", "spend": 182.6, "max_budget": None, "budget_duration": None, "metadata": {"team_member_budget_id": "b1"}}
    listing(monkeypatch, [{"team_id": "t"}], fresh=[full])
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_team", update)
    assert await sync.apply_all(MONDAY_9) == []
    sent = update.await_args.args[1]
    assert sent["max_budget"] == pytest.approx(222.6)
    assert sent["metadata"]["team_member_budget_id"] == "b1"


@pytest.mark.asyncio
async def test_a_save_made_during_the_pass_is_not_reverted(monkeypatch):
    listed = {"team_id": "t", "spend": 0, "metadata": {windows.OVERRIDES: {}}}
    # By the time the timer writes, an admin chose a custom morning cap.
    saved = {"team_id": "t", "spend": 0, "max_budget": None, "budget_duration": None, "metadata": {windows.OVERRIDES: {"morning": 5}}}
    listing(monkeypatch, [listed], fresh=[saved])
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_team", update)
    await sync.apply_all(MONDAY_9)
    sent = update.await_args.args[1]
    assert sent["max_budget"] == 5 and sent["metadata"][windows.OVERRIDES] == {"morning": 5}


@pytest.mark.asyncio
async def test_timer_waits_for_a_team_save_in_progress(monkeypatch):
    listing(monkeypatch, [{"team_id": "t", "spend": 0}])
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_team", update)
    lock = windows.team_lock("t")
    await lock.acquire()
    task = asyncio.create_task(sync.apply_all(MONDAY_9))
    await asyncio.sleep(0.05)
    assert update.await_count == 0
    lock.release()
    assert await task == []
    assert update.await_count == 1


@pytest.mark.asyncio
async def test_run_survives_unexpected_errors(monkeypatch):
    now = [MONDAY_9.replace(hour=12, minute=58)]
    monkeypatch.setattr(sync, "clock", lambda: now[0])
    calls = []

    async def apply_all(at, only=None):
        calls.append(only)
        if len(calls) == 1:
            raise ValueError("LiteLLM returned something odd")
        return []

    async def sleep(seconds):
        now[0] += timedelta(seconds=seconds)
        if len(calls) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(sync, "apply_all", apply_all)
    monkeypatch.setattr(sync.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await sync.run()
    # The failed startup pass is retried for every team a minute later.
    assert calls == [None, None]


@pytest.mark.asyncio
async def test_apply_all_writes_only_teams_that_differ(monkeypatch):
    done = {"window": "morning", "opened_at": OPENED, "start_spend": 10, "cap": 40}
    teams = [
        {"team_id": "fresh", "spend": 5, "budget_duration": "30d", "metadata": {"owner": "ops"}},
        {"team_id": "done", "spend": 20, "max_budget": 50, "budget_duration": None, "metadata": {STATE: done, windows.OVERRIDES: {}}},
        {
            "team_id": "native",
            "spend": 0,
            "budget_limits": [
                {"budget_duration": "7d", "max_budget": 9},
                {"max_budget": 1, "schedule": {"timezone": "UTC", "days": ["mon"], "start": "01:00", "end": "02:00"}},
                {"budget_duration": "sched:UTC:mon:01:00-02:00", "max_budget": 1},
            ],
        },
    ]
    listing(monkeypatch, teams)
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_team", update)
    assert await sync.apply_all(MONDAY_9) == []
    sent = {call.args[0]: call.args[1] for call in update.await_args_list}
    assert set(sent) == {"fresh", "native"}
    assert sent["fresh"]["max_budget"] == 45 and sent["fresh"]["budget_duration"] is None
    assert sent["fresh"]["metadata"]["owner"] == "ops"
    assert sent["native"]["budget_limits"] == [{"budget_duration": "7d", "max_budget": 9}]
    (event,) = audits()
    assert (event["action"], event["outcome"]) == ("team.budget_windows_applied", "success")
    assert '"updated":2' in event["details"] and '"window":"morning"' in event["details"]


@pytest.mark.asyncio
async def test_failed_writes_are_returned_and_others_still_written(monkeypatch):
    listing(monkeypatch, [{"team_id": "bad", "spend": 0}, {"team_id": "good", "spend": 0}])

    async def update(team_id, changes):
        if team_id == "bad":
            raise HTTPException(502, "LiteLLM down")

    monkeypatch.setattr(litellm, "update_team", AsyncMock(side_effect=update))
    assert await sync.apply_all(MONDAY_9) == ["bad"]
    (event,) = audits()
    assert event["outcome"] == "failure" and '"bad"' in event["details"]


@pytest.mark.asyncio
async def test_apply_all_can_be_limited_to_retried_teams(monkeypatch):
    listing(monkeypatch, [{"team_id": "bad", "spend": 0}, {"team_id": "good", "spend": 0}])
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_team", update)
    assert await sync.apply_all(MONDAY_9, only={"bad"}) == []
    assert [call.args[0] for call in update.await_args_list] == ["bad"]


@pytest.mark.asyncio
async def test_listing_failure_is_reported_not_raised(monkeypatch, caplog):
    monkeypatch.setattr(litellm, "list_teams", AsyncMock(side_effect=HTTPException(502, "down")))
    assert await sync.apply_all(MONDAY_9) is None
    assert "Could not list LiteLLM teams" in caplog.text


@pytest.mark.asyncio
async def test_unknown_override_teams_are_logged(monkeypatch, caplog):
    monkeypatch.setattr(settings.team_budget_windows, "team_budget_overrides", {"ghost": {"morning": 1}})
    listing(monkeypatch, [])
    await sync.apply_all(MONDAY_9)
    assert "teams not found in LiteLLM: ghost" in caplog.text


@pytest.mark.asyncio
async def test_cleanup_clears_caps_when_windows_are_off(monkeypatch):
    monkeypatch.setattr(settings, "team_budget_windows", None)
    state = {"window": "morning", "opened_at": OPENED, "start_spend": 10, "cap": 40}
    listing(
        monkeypatch,
        [
            {"team_id": "windowed", "max_budget": 50, "metadata": {"owner": "ops", STATE: state, windows.OVERRIDES: {}}},
            {"team_id": "untouched", "max_budget": 99, "metadata": {"owner": "ops"}},
        ],
    )
    update = AsyncMock()
    monkeypatch.setattr(litellm, "update_team", update)
    assert await sync.cleanup() == 1
    (call,) = update.await_args_list
    assert call.args == ("windowed", {"max_budget": None, "metadata": {"owner": "ops", windows.OVERRIDES: {}}})
    (event,) = audits()
    assert event["action"] == "team.budget_windows_applied" and '"cleared":1' in event["details"]


@pytest.mark.asyncio
async def test_run_sleeps_to_the_edge_and_retries_failures(monkeypatch):
    now = [MONDAY_9.replace(hour=12, minute=58)]
    monkeypatch.setattr(sync, "clock", lambda: now[0])
    calls = []
    results = [["bad"], ["bad"], []]

    async def apply_all(at, only=None):
        calls.append((at, only))
        return results.pop(0) if results else []

    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        now[0] += timedelta(seconds=seconds)
        if len(calls) >= 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(sync, "apply_all", apply_all)
    monkeypatch.setattr(sync.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await sync.run()
    assert all(seconds <= 60 for seconds in sleeps)
    # Startup pass, then a retry of the failed team a minute later, then the 13:00 edge for every team.
    assert calls[0] == (MONDAY_9.replace(hour=12, minute=58), None)
    assert calls[1][1] == {"bad"}
    assert calls[2] == (MONDAY_9.replace(hour=13), None)


@pytest.mark.asyncio
async def test_run_cleans_up_when_windows_are_off(monkeypatch):
    monkeypatch.setattr(settings, "team_budget_windows", None)
    cleanup = AsyncMock(return_value=0)
    monkeypatch.setattr(sync, "cleanup", cleanup)
    await sync.run()
    cleanup.assert_awaited_once()
