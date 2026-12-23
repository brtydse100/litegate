"""One schedule of recurring budget windows, shared by every organization team.

    timezone: Europe/Berlin
    windows:
      morning: {days: mon-fri, hours: "08:00-13:00", budget: 40}
      weekend: {days: sat-sun, budget: 10}

``budget`` is each team's default for that window; without one the window is
unlimited. A window without ``hours`` lasts all day. Times that no window covers
have no limit. Teams name their own amounts in ``organizationHierarchy``.
"""

import re
from datetime import datetime, time, timedelta
from functools import cached_property
from typing import Annotated, NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SCHEDULE_PREFIX = "sched:"
Amount = Annotated[float, Field(ge=0, allow_inf_nan=False)]
WindowName = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,63}$")]
_HOURS = re.compile(r"((?:[01][0-9]|2[0-3]):[0-5][0-9])\s*-\s*((?:[01][0-9]|2[0-3]):[0-5][0-9])")
_DAY = 24 * 60
_WEEK = 7 * _DAY


def _minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _days(text: str) -> list[str]:
    """``mon-fri``, ``sat``, or a comma-separated mix; a range may wrap past Sunday."""
    first, dash, last = (part.strip() for part in text.partition("-"))
    if first not in WEEKDAYS or (dash and last not in WEEKDAYS):
        raise ValueError(f"Unknown days '{text}'; use mon, tue, wed, thu, fri, sat, sun or a range such as mon-fri")
    start = WEEKDAYS.index(first)
    length = (WEEKDAYS.index(last) - start) % 7 + 1 if dash else 1
    return [WEEKDAYS[(start + offset) % 7] for offset in range(length)]


class Occurrence(NamedTuple):
    window: str
    start: datetime
    end: datetime

    @property
    def key(self) -> str:
        return f"{self.window}@{self.start.isoformat()}"


class BudgetWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    days: list[str] = Field(default_factory=lambda: list(WEEKDAYS))
    hours: str = "00:00-00:00"
    budget: Amount | None = None

    @field_validator("days", mode="before")
    @classmethod
    def named_days(cls, value):
        parts = value.split(",") if isinstance(value, str) else value
        if not isinstance(parts, list) or not parts or not all(isinstance(part, str) for part in parts):
            raise ValueError("days are weekdays such as mon-fri or sat,sun")
        chosen = {day for part in parts for day in _days(part.strip().lower())}
        return [day for day in WEEKDAYS if day in chosen]

    @field_validator("hours")
    @classmethod
    def clock_hours(cls, value: str) -> str:
        match = _HOURS.fullmatch(value)
        if match is None:
            raise ValueError('hours are local times such as "08:00-13:00"')
        return f"{match.group(1)}-{match.group(2)}"

    @property
    def start(self) -> str:
        return self.hours[:5]

    @property
    def end(self) -> str:
        return self.hours[6:]

    @property
    def minutes(self) -> int:
        """An end at or before the start is on the next day."""
        return (_minutes(self.end) - _minutes(self.start)) % _DAY or _DAY

    def weekly(self) -> list[tuple[int, int]]:
        """Its minutes of the week, split where they wrap past Sunday."""
        found = []
        for day in self.days:
            start = WEEKDAYS.index(day) * _DAY + _minutes(self.start)
            end = start + self.minutes
            found += [(start, end)] if end <= _WEEK else [(start, _WEEK), (0, end - _WEEK)]
        return sorted(found)


class BudgetWindows(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    timezone: str
    windows: dict[WindowName, BudgetWindow] = Field(min_length=1, max_length=24)

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError(f"Unknown timezone '{value}'; use a name such as Europe/Berlin or UTC") from exc
        return value

    @model_validator(mode="after")
    def separate_windows(self):
        busy = sorted((start, end, name) for name, window in self.windows.items() for start, end in window.weekly())
        for (_, first_end, first), (second_start, _, second) in zip(busy, busy[1:]):
            if second_start < first_end:
                raise ValueError(f"Budget windows overlap: {first} and {second}")
        return self

    @cached_property
    def ordered(self) -> list[str]:
        """Window names by when they first open in the week; Helm does not keep the written order."""
        return sorted(
            self.windows, key=lambda name: min(WEEKDAYS.index(day) * _DAY for day in self.windows[name].days) + _minutes(self.windows[name].start)
        )

    def same_schedule(self, other: "BudgetWindows") -> bool:
        """Whether only amounts differ."""
        return {name: self.label(name) for name in self.windows} == {name: other.label(name) for name in other.windows}

    def _around(self, now: datetime) -> list[Occurrence]:
        zone = ZoneInfo(self.timezone)
        today = now.astimezone(zone).date()
        found = []
        for offset in range(-2, 9):
            day = today + timedelta(days=offset)
            for name, window in self.windows.items():
                if WEEKDAYS[day.weekday()] in window.days:
                    start = datetime.combine(day, time.fromisoformat(window.start))
                    end = start + timedelta(minutes=window.minutes)
                    found.append(Occurrence(name, start.replace(tzinfo=zone), end.replace(tzinfo=zone)))
        return found

    def occurrence(self, now: datetime) -> Occurrence | None:
        """The window open at ``now``."""
        return next((item for item in self._around(now) if item.start.timestamp() <= now.timestamp() < item.end.timestamp()), None)

    def upcoming(self, now: datetime) -> list[Occurrence]:
        """Each window's next opening after ``now``, soonest first."""
        first: dict[str, Occurrence] = {}
        for item in sorted(self._around(now), key=lambda item: item.start.timestamp()):
            if item.start.timestamp() > now.timestamp():
                first.setdefault(item.window, item)
        return list(first.values())

    def next_edge(self, now: datetime) -> datetime:
        """When a window next opens or closes."""
        edges = (edge for item in self._around(now) for edge in (item.start, item.end))
        return min((edge for edge in edges if edge.timestamp() > now.timestamp()), key=datetime.timestamp)

    def schedule(self, name: str) -> dict:
        """The window in LiteLLM's scheduled ``budget_limits`` format."""
        window = self.windows[name]
        return {"timezone": self.timezone, "days": list(window.days), "start": window.start, "end": window.end}

    def label(self, name: str) -> str:
        """The ``budget_duration`` LiteLLM derives from that schedule."""
        window = self.windows[name]
        return f"{SCHEDULE_PREFIX}{self.timezone}:{','.join(window.days)}:{window.start}-{window.end}"
