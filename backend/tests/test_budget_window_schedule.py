from datetime import datetime
from zoneinfo import ZoneInfo

from app.budget_windows import BudgetWindows

BERLIN = ZoneInfo("Europe/Berlin")
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]


def schedule(timezone="Europe/Berlin", night=True):
    windows = [
        {"id": "morning", "days": WEEKDAYS, "start": "08:00", "end": "13:00"},
        {"id": "afternoon", "days": WEEKDAYS, "start": "13:00", "end": "18:00"},
    ]
    if night:
        windows.append({"id": "night", "days": ["fri"], "start": "22:00", "end": "02:00"})
    return BudgetWindows.model_validate({"timezone": timezone, "windows": windows})


def test_occurrence_inside_window():
    window, opened = schedule().occurrence(datetime(2026, 11, 30, 9, 0, tzinfo=BERLIN))
    assert window.id == "morning"
    assert opened == datetime(2026, 11, 30, 8, 0, tzinfo=BERLIN)


def test_occurrence_outside_window():
    assert schedule().occurrence(datetime(2026, 11, 30, 19, 0, tzinfo=BERLIN)) is None


def test_occurrence_at_end_belongs_to_next_window():
    window, opened = schedule().occurrence(datetime(2026, 11, 30, 13, 0, tzinfo=BERLIN))
    assert window.id == "afternoon"
    assert opened == datetime(2026, 11, 30, 13, 0, tzinfo=BERLIN)


def test_overnight_after_midnight_belongs_to_start_day():
    window, opened = schedule().occurrence(datetime(2026, 12, 5, 1, 0, tzinfo=BERLIN))
    assert window.id == "night"
    assert opened == datetime(2026, 12, 4, 22, 0, tzinfo=BERLIN)


def test_overnight_sunday_wraps_into_monday():
    config = BudgetWindows.model_validate({"timezone": "UTC", "windows": [{"id": "late", "days": ["sun"], "start": "23:00", "end": "01:00"}]})
    utc = ZoneInfo("UTC")
    window, opened = config.occurrence(datetime(2026, 11, 30, 0, 30, tzinfo=utc))
    assert window.id == "late"
    assert opened == datetime(2026, 11, 29, 23, 0, tzinfo=utc)


def test_whole_day_window():
    config = BudgetWindows.model_validate(
        {"timezone": "UTC", "windows": [{"id": "weekend", "days": ["sat", "sun"], "start": "00:00", "end": "00:00"}]}
    )
    utc = ZoneInfo("UTC")
    window, opened = config.occurrence(datetime(2026, 11, 29, 15, 0, tzinfo=utc))
    assert (window.id, opened) == ("weekend", datetime(2026, 11, 29, 0, 0, tzinfo=utc))
    assert config.next_edge(datetime(2026, 11, 29, 15, 0, tzinfo=utc)) == datetime(2026, 11, 30, 0, 0, tzinfo=utc)


def test_next_edge_back_to_back():
    config = schedule()
    assert config.next_edge(datetime(2026, 11, 30, 12, 30, tzinfo=BERLIN)) == datetime(2026, 11, 30, 13, 0, tzinfo=BERLIN)
    assert config.next_edge(datetime(2026, 11, 30, 13, 0, tzinfo=BERLIN)) == datetime(2026, 11, 30, 18, 0, tzinfo=BERLIN)


def test_next_edge_follows_dst():
    config = BudgetWindows.model_validate(
        {"timezone": "Europe/Berlin", "windows": [{"id": "morning", "days": WEEKDAYS, "start": "08:00", "end": "13:00"}]}
    )
    edge = config.next_edge(datetime(2027, 3, 26, 19, 0, tzinfo=BERLIN))
    assert edge == datetime(2027, 3, 29, 8, 0, tzinfo=BERLIN)
    assert edge.utcoffset().total_seconds() == 2 * 3600


def test_utc_offset_zone():
    window, opened = schedule("UTC+2").occurrence(datetime(2026, 11, 30, 6, 30, tzinfo=ZoneInfo("UTC")))
    assert window.id == "morning"
    assert opened == datetime(2026, 11, 30, 8, 0, tzinfo=ZoneInfo("Etc/GMT-2"))
