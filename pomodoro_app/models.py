"""Shared data models for the timer, storage, and reports."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import List, Tuple


class Period:
    """The three Pomodoro periods (plain strings so they serialize to JSON)."""

    FOCUS = "focus"
    SHORT_BREAK = "short_break"
    LONG_BREAK = "long_break"

    ALL = (FOCUS, SHORT_BREAK, LONG_BREAK)

    DISPLAY_NAMES = {
        FOCUS: "Focus",
        SHORT_BREAK: "Short Break",
        LONG_BREAK: "Long Break",
    }

    # Period colour coding (spec §3): Focus blue, Short Break green, Long Break purple.
    COLORS = {
        FOCUS: "#4da3ff",
        SHORT_BREAK: "#4cd97b",
        LONG_BREAK: "#c792ea",
    }

    @classmethod
    def display_name(cls, period: str) -> str:
        return cls.DISPLAY_NAMES[period]

    @classmethod
    def color(cls, period: str) -> str:
        return cls.COLORS[period]

    @classmethod
    def is_break(cls, period: str) -> bool:
        return period != cls.FOCUS

    @classmethod
    def check(cls, period: str) -> None:
        if period not in cls.ALL:
            raise ValueError(f"unknown period: {period!r}")


@dataclass(frozen=True)
class Settings:
    """Configurable values (spec §2.3). Defaults per spec §2.1/§2.3."""

    focus_minutes: int = 25
    short_break_minutes: int = 5
    long_break_minutes: int = 15
    sessions_before_long_break: int = 4
    auto_start_breaks: bool = True
    auto_start_focus: bool = False
    opacity_percent: int = 100  # window opacity (spec §2.2 slider: 20–100)

    def validate(self) -> None:
        """Raise ValueError if any value is out of range."""
        for name in ("focus_minutes", "short_break_minutes", "long_break_minutes"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer, got {value!r}")
        n = self.sessions_before_long_break
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise ValueError(
                f"sessions_before_long_break must be a positive integer, got {n!r}"
            )
        for name in ("auto_start_breaks", "auto_start_focus"):
            value = getattr(self, name)
            if not isinstance(value, bool):
                raise ValueError(f"{name} must be a boolean, got {value!r}")
        o = self.opacity_percent
        if isinstance(o, bool) or not isinstance(o, int) or not 20 <= o <= 100:
            raise ValueError(
                f"opacity_percent must be an integer between 20 and 100, got {o!r}"
            )

    def minutes_for(self, period: str) -> int:
        Period.check(period)
        if period == Period.FOCUS:
            return self.focus_minutes
        if period == Period.SHORT_BREAK:
            return self.short_break_minutes
        return self.long_break_minutes

    def duration_seconds(self, period: str) -> int:
        return self.minutes_for(period) * 60

    def auto_start_for(self, next_period: str) -> bool:
        """Whether the next period starts automatically (spec §2.3/§2.4)."""
        Period.check(next_period)
        if Period.is_break(next_period):
            return self.auto_start_breaks
        return self.auto_start_focus


@dataclass(frozen=True)
class SessionEntry:
    """One completed session or partial focus period saved on window close."""

    date: str     # YYYY-MM-DD
    start: str    # HH:MM:SS
    end: str      # HH:MM:SS
    period: str
    minutes: int

    def to_dict(self) -> dict:
        return {
            "date": self.date,
            "start": self.start,
            "end": self.end,
            "period": self.period,
            "minutes": self.minutes,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SessionEntry":
        return cls(
            date=str(data["date"]),
            start=str(data["start"]),
            end=str(data["end"]),
            period=str(data["period"]),
            minutes=int(data["minutes"]),
        )

    @classmethod
    def create(cls, period: str, minutes: int,
               start_dt: datetime, end_dt: datetime) -> "SessionEntry":
        return cls(
            date=start_dt.strftime("%Y-%m-%d"),
            start=start_dt.strftime("%H:%M:%S"),
            end=end_dt.strftime("%H:%M:%S"),
            period=period,
            minutes=minutes,
        )


@dataclass(frozen=True)
class ReportData:
    """All numbers the report view renders (spec §5), focus sessions only."""

    preset: str
    start_date: str                 # YYYY-MM-DD, inclusive
    end_date: str                   # YYYY-MM-DD, inclusive
    days: int                       # number of days in the window
    per_hour_avg: List[float]       # 24 values: avg focus min/day per hour
    per_day_hours: List[Tuple[str, float]]  # (YYYY-MM-DD, focus hours)
    total_minutes: float
