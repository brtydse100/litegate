from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.budget_windows import BudgetWindows
from app.config import settings
from app.services.team_budget_windows import OVERRIDES
from app.services.team_window_state import STATE, changes, window_spend

BERLIN = ZoneInfo("Europe/Berlin")
MONDAY_9 = datetime(2026, 11, 30, 9, 0, tzinfo=BERLIN)
MONDAY_14 = datetime(2026, 11, 30, 14, 0, tzinfo=BERLIN)
MORNING = "2026-11-30T08:00:00+01:00"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]


@pytest.fixture(autouse=True)
def windows(monkeypatch):
    monkeypatch.setattr(
        settings,
        "team_budget_windows",
        BudgetWindows.model_validate(
            {
                "timezone": "Europe/Berlin",
                "windows": [
                    {"id": "morning", "days": WEEKDAYS, "start": "08:00", "end": "13:00", "default_team_budget": 40},
                    {"id": "afternoon", "days": WEEKDAYS, "start": "13:00", "end": "18:00"},
                ],
            }
        ),
    )


def team(spend=182.6, state=None, **extra):
    metadata = {"owner": "ops", **({STATE: state} if state else {})}
    return {"team_id": "t1", "spend": spend, "max_budget": None, "budget_duration": "30d", "metadata": metadata, **extra}


def test_new_occurrence_sets_baseline():
    result = changes(team(), MONDAY_9)
    assert result["max_budget"] == pytest.approx(222.6)
    assert result["budget_duration"] is None
    assert result["metadata"][STATE] == {"window": "morning", "opened_at": MORNING, "start_spend": 182.6, "cap": 40}
    assert result["metadata"]["owner"] == "ops"


def test_same_occurrence_keeps_baseline():
    state = {"window": "morning", "opened_at": MORNING, "start_spend": 150, "cap": 40}
    result = changes(team(state=state), MONDAY_9)
    assert result["max_budget"] == 190
    assert result["metadata"][STATE]["start_spend"] == 150


def test_unlimited_records_baseline():
    result = changes(team(), MONDAY_14)
    assert result["max_budget"] is None
    assert result["metadata"][STATE] == {
        "window": "afternoon",
        "opened_at": "2026-11-30T13:00:00+01:00",
        "start_spend": 182.6,
        "cap": None,
    }


def test_cap_change_mid_window_keeps_baseline():
    state = {"window": "afternoon", "opened_at": "2026-11-30T13:00:00+01:00", "start_spend": 150, "cap": None}
    result = changes(team(state=state), MONDAY_14, {"afternoon": 20})
    assert result["max_budget"] == 170
    assert result["metadata"][STATE]["cap"] == 20
    assert result["metadata"][OVERRIDES] == {"afternoon": 20}


def test_configuration_override_wins(monkeypatch):
    monkeypatch.setattr(settings.team_budget_windows, "team_budget_overrides", {"t1": {"morning": 15}})
    assert changes(team(), MONDAY_9, {"morning": 99})["max_budget"] == pytest.approx(197.6)


def test_spend_below_baseline_rebaselines():
    state = {"window": "morning", "opened_at": MORNING, "start_spend": 300, "cap": 40}
    result = changes(team(state=state), MONDAY_9)
    assert result["metadata"][STATE]["start_spend"] == 182.6
    assert result["max_budget"] == pytest.approx(222.6)


def test_outside_window_clears_cap():
    result = changes(team(max_budget=222.6), datetime(2026, 11, 30, 19, 0, tzinfo=BERLIN))
    assert result["max_budget"] is None
    assert result["metadata"][STATE] == {"window": None, "opened_at": None, "start_spend": None, "cap": None}


def test_missing_spend_counts_as_zero():
    result = changes(team(spend=None), MONDAY_9)
    assert result["max_budget"] == 40
    assert result["metadata"][STATE]["start_spend"] == 0


def test_no_change_returns_empty():
    current = team()
    current.update(changes(current, MONDAY_9))
    assert changes(current, MONDAY_9) == {}


def test_window_spend():
    state = {"window": "morning", "opened_at": MORNING, "start_spend": 150, "cap": 40}
    assert window_spend(team(state=state)) == pytest.approx(32.6)
    assert window_spend(team(spend=100, state=state)) == 0
    assert window_spend(team()) == 0
