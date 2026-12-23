from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.budget_windows import BudgetWindows
from app.config import Settings
from tests.window_org import EVENING, MORNING, WINDOWS, hierarchy


def windows(**items):
    return BudgetWindows.model_validate({"timezone": "UTC", "windows": items})


def test_days_and_hours_are_short_text():
    config = windows(a={"days": "mon-wed, fri", "hours": "08:00-13:00"}, b={"days": "sat-sun"}, c={"days": ["thu"]})
    assert config.windows["a"].days == ["mon", "tue", "wed", "fri"]
    assert (config.windows["b"].days, config.windows["b"].minutes) == (["sat", "sun"], 24 * 60)
    assert config.label("a") == "sched:UTC:mon,tue,wed,fri:08:00-13:00"
    assert config.ordered == ["a", "c", "b"]
    assert windows(a={"days": "sat-mon"}).windows["a"].days == ["mon", "sat", "sun"]


@pytest.mark.parametrize(
    "window", [{"days": "monday"}, {"days": ""}, {"days": []}, {"hours": "8-13"}, {"hours": "08:00-25:00"}, {"budget": -1}, {"until": "x"}]
)
def test_unreadable_windows_are_refused(window):
    with pytest.raises(ValidationError):
        windows(a=window)


def test_overlaps_and_unknown_timezones_are_refused():
    with pytest.raises(ValidationError, match="overlap: night and early"):
        windows(night={"days": "sun", "hours": "22:00-06:00"}, early={"days": "mon", "hours": "05:00-09:00"})
    with pytest.raises(ValidationError, match="Unknown timezone"):
        BudgetWindows.model_validate({"timezone": "Mars/Base", "windows": {"a": {}}})


def test_open_window_next_openings_and_edges():
    config = BudgetWindows.model_validate(WINDOWS)
    assert config.occurrence(MORNING).key == "morning@2026-12-21T08:00:00+00:00"
    assert config.occurrence(EVENING) is None
    assert [item.window for item in config.upcoming(EVENING)] == ["morning", "afternoon", "weekend"]
    assert config.next_edge(MORNING).hour == 13


def test_overnight_windows_belong_to_the_day_they_start():
    config = windows(night={"days": "sun", "hours": "22:00-06:00"})
    assert config.occurrence(datetime(2026, 12, 21, 5, tzinfo=timezone.utc)).start.day == 20


def test_windows_keep_local_time_across_daylight_saving():
    config = BudgetWindows.model_validate({"timezone": "Europe/Berlin", "windows": {"day": {"hours": "08:00-13:00"}}})
    assert config.occurrence(datetime(2026, 3, 28, 7, 30, tzinfo=timezone.utc)) is not None
    assert config.occurrence(datetime(2026, 3, 29, 6, 30, tzinfo=timezone.utc)) is not None
    assert config.occurrence(datetime(2026, 3, 28, 6, 30, tzinfo=timezone.utc)) is None


def test_settings_accept_empty_windows_and_check_the_names_teams_use():
    base = {"litellm_master_key": "x", "jwt_secret": "x" * 32}
    assert Settings(**base, budget_windows={}).budget_windows is None
    tree = hierarchy(leaf_a={"groupTotal": 5, "windows": {"mornings": 3}}).model_dump(exclude_unset=True)
    assert Settings(**base, organization_hierarchy=tree).budget_windows is None
    with pytest.raises(ValidationError, match="Root/LeafA sets budgets for windows that budgetWindows does not define: mornings"):
        Settings(**base, organization_hierarchy=tree, budget_windows=WINDOWS)
    with pytest.raises(ValidationError):
        hierarchy(leaf_a={"windows": {"morning": "none"}})
