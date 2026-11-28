"""Installation-wide scheduled team budget windows (nightly).

One schedule is shared by every team. Each window has an ``id``, its days and
hours, and an optional ``default_team_budget``: the cap every team gets in that
window. The ``team_budget_overrides`` block overrides that cap for specific
teams by window id, listing only what differs. LiteGate enforces the windows
(see ``services/team_window_state``); each window keeps a derived label in
LiteLLM's scheduled-window format for the UI.
"""

import re
from datetime import datetime, time, timedelta
from typing import Annotated, Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SCHEDULE_PREFIX = "sched:"
Cap = Annotated[float, Field(ge=0, allow_inf_nan=False)]
TeamId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
WindowId = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
_UTC_OFFSET = re.compile(r"UTC([+-])(\d{1,2})(?::00)?")
_DAY = 24 * 60
_WEEK = 7 * _DAY


def _minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def utc_offset_zone(value: str) -> str:
    """The IANA zone for a whole-hour "UTC+2"-style offset (Etc/GMT inverts the sign)."""
    match = _UTC_OFFSET.fullmatch(value)
    if match is None:
        return value
    sign, hours = match.group(1), int(match.group(2))
    if hours == 0:
        return "UTC"
    if hours > (14 if sign == "+" else 12):
        raise ValueError(f"UTC offsets run from UTC-12 to UTC+14, not '{value}'")
    return f"Etc/GMT{'-' if sign == '+' else '+'}{hours}"


class BudgetWindow(BaseModel):
    """A recurring period such as weekdays 08:00-13:00, identified by its ``id``."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: WindowId
    days: list[Weekday] = Field(default_factory=lambda: list(WEEKDAYS), min_length=1)
    start: str
    end: str
    # Every team's cap in this window unless ``team_budget_overrides`` sets it; None is unlimited.
    default_team_budget: Optional[Cap] = None

    @field_validator("days")
    @classmethod
    def ordered_days(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("days must list each weekday at most once")
        return [day for day in WEEKDAYS if day in value]

    @field_validator("start", "end")
    @classmethod
    def wall_time(cls, value: str) -> str:
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise ValueError("start and end are local 'HH:MM' times")
        return value

    def length(self) -> int:
        """Minutes per period; an end at or before the start wraps past midnight."""
        return (_minutes(self.end) - _minutes(self.start)) % _DAY or _DAY

    def weekly_intervals(self) -> list[tuple[int, int]]:
        intervals = []
        for day in self.days:
            start = WEEKDAYS.index(day) * _DAY + _minutes(self.start)
            end = start + self.length()
            intervals += [(start, end)] if end <= _WEEK else [(start, _WEEK), (0, end - _WEEK)]
        return intervals


class BudgetWindows(BaseModel):
    """The shared schedule; ``timezone`` is an IANA name or a whole-hour "UTC+2"."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    timezone: str
    windows: list[BudgetWindow] = Field(min_length=1, max_length=24)
    # Per team ID, only the windows whose cap differs from the window's default_team_budget.
    team_budget_overrides: dict[TeamId, dict[WindowId, Optional[Cap]]] = Field(default_factory=dict, max_length=1000)

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        zone = utc_offset_zone(value)
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown timezone '{value}'") from exc
        return value

    @model_validator(mode="after")
    def distinct_windows(self):
        ids = [window.id for window in self.windows]
        duplicates = sorted({item for item in ids if ids.count(item) > 1})
        if duplicates:
            raise ValueError(f"Budget window ids must be unique: {', '.join(duplicates)}")
        intervals = sorted((start, end, window.id) for window in self.windows for start, end in window.weekly_intervals())
        for (_, first_end, first), (second_start, _, second) in zip(intervals, intervals[1:]):
            if second_start < first_end:
                raise ValueError(f"Budget windows overlap: {first} and {second}")
        for team, caps in self.team_budget_overrides.items():
            unknown = sorted(set(caps) - set(ids))
            if unknown:
                raise ValueError(f"Team '{team}' overrides unknown budget windows: {', '.join(unknown)}")
        return self

    @property
    def zone(self) -> str:
        """The IANA zone LiteLLM receives, e.g. "Etc/GMT-2" for "UTC+2"."""
        return utc_offset_zone(self.timezone)

    def _occurrences(self, now: datetime) -> list[tuple[BudgetWindow, datetime, datetime]]:
        """Each window's (start, end) around ``now``, as wall-clock times in the zone."""
        zone = ZoneInfo(self.zone)
        today = now.astimezone(zone).date()
        found = []
        for offset in range(-2, 9):
            day = today + timedelta(days=offset)
            for window in self.windows:
                if WEEKDAYS[day.weekday()] not in window.days:
                    continue
                start = datetime.combine(day, time.fromisoformat(window.start))
                end = start + timedelta(minutes=window.length())
                found.append((window, start.replace(tzinfo=zone), end.replace(tzinfo=zone)))
        return found

    def occurrence(self, now: datetime) -> Optional[tuple[BudgetWindow, datetime]]:
        """The window open at ``now`` and when this occurrence of it started."""
        for window, start, end in self._occurrences(now):
            if start <= now < end:
                return window, start
        return None

    def next_starts(self, now: datetime) -> dict[str, datetime]:
        """When each window next opens after ``now``."""
        starts: dict[str, datetime] = {}
        for window, start, _ in self._occurrences(now):
            if start > now and (window.id not in starts or start < starts[window.id]):
                starts[window.id] = start
        return starts

    def next_edge(self, now: datetime) -> datetime:
        """The next instant after ``now`` at which any window starts or ends."""
        return min(edge for _, start, end in self._occurrences(now) for edge in (start, end) if edge > now)

    def label(self, window: BudgetWindow) -> str:
        """The budget_duration LiteLLM derives for this window's schedule."""
        return f"{SCHEDULE_PREFIX}{self.zone}:{','.join(window.days)}:{window.start}-{window.end}"

    def schedule(self, window: BudgetWindow) -> dict:
        return {"timezone": self.zone, "days": list(window.days), "start": window.start, "end": window.end}

    def public(self, caps: bool = True) -> dict:
        """The schedule for the UI; window budgets only for administrators.

        Team overrides reach the UI only on each team (team_budget_windows.decorate).
        """
        exclude = None if caps else {"default_team_budget"}
        return {
            "timezone": self.timezone,
            "zone": self.zone,
            "windows": [{**window.model_dump(exclude=exclude), "label": self.label(window)} for window in self.windows],
        }
