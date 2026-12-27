#!/usr/bin/env python3
"""Pomodoro Timer — Linux desktop widget (Python 3, GTK 4 via PyGObject).

Implements the three-period Pomodoro cycle (Focus / Short Break / Long Break)
as a compact frameless widget with a settings panel, a report window with
bar charts and a JSON session log (see spec.md).

Architecture
------------
All behaviour lives in the *logic core* below (Period, Settings, SessionLog,
PomodoroEngine, play_notification_sound, format_report, compute_report and
the trend helpers linear_trend / gaussian_smooth_circular). It is pure
stdlib and uses injectable clocks, so it is fully unit-testable headlessly
(see test_pomodoro.py).

The GTK 4 GUI at the bottom of this file is a *thin view*: its methods only
build widgets, render engine state and forward user events to the engine.
No implementation logic lives there.

Window notes (GNOME/Wayland)
----------------------------
- Frameless (set_decorated(False)): drag anywhere on the window to move it
  (GtkWindowHandle), the small "x" button quits, the corner grip resizes.
- Always-on-top is NOT implemented: GTK4 removed set_keep_above() and
  Wayland's xdg-toplevel protocol has no always-on-top on GNOME/Mutter.
  This deviates from spec §2.6 with the user's explicit approval.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Logic core — pure stdlib, no GUI toolkit in this section
# ---------------------------------------------------------------------------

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


def default_settings_path() -> Path:
    """XDG-compliant settings path: $XDG_CONFIG_HOME/pomodoro/settings.json,
    defaulting to ~/.config/pomodoro/settings.json."""
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "pomodoro" / "settings.json"


def load_settings(path: Path) -> Settings:
    """Load settings from a JSON file.

    Missing, corrupt, or invalid files yield the defaults; unknown fields are
    ignored and missing fields keep their defaults, so older/newer files
    still load.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return Settings()
    if not isinstance(data, dict):
        return Settings()
    known = {f.name for f in fields(Settings)}
    kwargs = {name: data[name] for name in known if name in data}
    try:
        settings = Settings(**kwargs)
        settings.validate()
    except (TypeError, ValueError):
        return Settings()
    return settings


def save_settings(settings: Settings, path: Path) -> None:
    """Persist settings as JSON, creating parent directories as needed."""
    settings.validate()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")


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


def default_log_path() -> Path:
    """XDG-compliant log path: $XDG_DATA_HOME/pomodoro/sessions.json,
    defaulting to ~/.local/share/pomodoro/sessions.json (spec §2.5)."""
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    return base / "pomodoro" / "sessions.json"


class SessionLog:
    """JSON file store for completed sessions and partial focus time."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path is not None else default_log_path()

    def load(self) -> List[SessionEntry]:
        """Read all entries; missing/corrupt files yield an empty list."""
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        if not isinstance(data, list):
            return []
        entries = []
        for item in data:
            try:
                entries.append(SessionEntry.from_dict(item))
            except (KeyError, TypeError, ValueError):
                continue  # skip malformed entries, keep the rest
        return entries

    def append(self, entry: SessionEntry) -> None:
        """Append one session and persist the log."""
        entries = self.load()
        entries.append(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps([e.to_dict() for e in entries], indent=2)
        self.path.write_text(payload, encoding="utf-8")

    def focus_sessions_by_day(self) -> Dict[str, List[SessionEntry]]:
        """Focus sessions grouped by date (days ascending, sessions by start
        time). Breaks are stored but excluded here (spec §2.5)."""
        by_day: Dict[str, List[SessionEntry]] = {}
        for entry in self.load():
            if entry.period != Period.FOCUS:
                continue
            by_day.setdefault(entry.date, []).append(entry)
        for sessions in by_day.values():
            sessions.sort(key=lambda e: e.start)
        return dict(sorted(by_day.items()))


def format_report(by_day: Dict[str, List[SessionEntry]]) -> str:
    """Plain-text daily report: per day the focus session count and each
    session's start/end time, most recent day first (spec §2.5)."""
    if not by_day:
        return "No focus sessions logged yet."
    lines = []
    for day in sorted(by_day, reverse=True):
        sessions = by_day[day]
        plural = "s" if len(sessions) != 1 else ""
        lines.append(f"{day} - {len(sessions)} focus session{plural}")
        for entry in sessions:
            lines.append(f"  {entry.start} - {entry.end} ({entry.minutes} min)")
    return "\n".join(lines)


def format_clock(total_seconds: float) -> str:
    """Format seconds as 'MM:SS', rounding up so a fresh 25 min shows 25:00."""
    total = max(0, math.ceil(total_seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


HIDDEN_TIME_TEXT = "--:--"


def format_display(remaining_seconds: float, hide: bool) -> str:
    """Countdown text; hidden as '--:--' while the timer keeps running."""
    return HIDDEN_TIME_TEXT if hide else format_clock(remaining_seconds)


# Sound fallback chain (spec §2.4): canberra-gtk-play, then paplay, then aplay,
# then the desktop bell. Each candidate: (argv, file that must exist or None).
SOUND_CANDIDATES = [
    (["canberra-gtk-play", "-i", "bell"], None),
    (["paplay", "/usr/share/sounds/freedesktop/stereo/bell.oga"],
     "/usr/share/sounds/freedesktop/stereo/bell.oga"),
    (["aplay", "/usr/share/sounds/freedesktop/stereo/bell.wav"],
     "/usr/share/sounds/freedesktop/stereo/bell.wav"),
]


def play_notification_sound(
    bell: Optional[Callable[[], None]] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
    runner: Callable = subprocess.run,
    file_exists: Callable[[str], bool] = os.path.exists,
) -> Optional[str]:
    """Play the end-of-period sound using the first working candidate.

    Returns the command name that played the sound, or None when the bell
    fallback was used. All collaborators are injectable for testing.
    """
    for argv, required_file in SOUND_CANDIDATES:
        if which(argv[0]) is None:
            continue
        if required_file is not None and not file_exists(required_file):
            continue
        try:
            result = runner(argv, capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if getattr(result, "returncode", 0) == 0:
            return argv[0]
    if bell is not None:
        bell()
    return None


@dataclass(frozen=True)
class Transition:
    """Outcome of a completed period, handed from the engine to the view."""

    finished_period: str
    next_period: str
    entry: SessionEntry
    auto_start: bool
    message: str


class PomodoroEngine:
    """All timer behaviour (spec §2.1, §2.2, §2.4). No GUI toolkit here.

    Clocks and the sound notifier are injectable so tests are deterministic:
      mono     - monotonic clock, used for the countdown
      wall     - wall clock (datetime producer), used for log timestamps
      notifier - called once when a period completes (notification sound)
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        log: Optional[SessionLog] = None,
        notifier: Optional[Callable[[], None]] = None,
        mono: Callable[[], float] = time.monotonic,
        wall: Callable[[], datetime] = datetime.now,
        settings_path: Optional[Path] = None,
    ) -> None:
        self.settings = settings if settings is not None else Settings()
        self.settings.validate()
        self.log = log if log is not None else SessionLog()
        # When set, every update_settings() persists to this file (the caller
        # — main() — loads the initial settings from the same path).
        self._settings_path = (Path(settings_path)
                               if settings_path is not None else None)
        self._notifier = notifier
        self._mono = mono
        self._wall = wall

        self.period = Period.FOCUS
        self._remaining = float(self.settings.duration_seconds(self.period))
        self.running = False
        self.focus_count = 0  # completed focus sessions in the current cycle
        self._last_mono = self._mono()
        self._session_start_wall: Optional[datetime] = None
        self._session_initial_remaining: Optional[float] = None
        self._pause_wall: Optional[datetime] = None
        self._close_saved = False

    # -- derived state ---------------------------------------------------

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self._remaining)

    def display_time(self, hide: bool = False) -> str:
        return format_display(self.remaining_seconds, hide)

    def is_session_active(self) -> bool:
        """True while a session is running or paused (started, not finished)."""
        return self._session_start_wall is not None

    # -- controls (spec §2.2) ---------------------------------------------

    def start(self) -> None:
        """Start a fresh session, or resume the remaining time after a pause."""
        if self.running:
            return
        self._pause_wall = None
        if self._session_start_wall is None:
            self._session_start_wall = self._wall()
            self._session_initial_remaining = self._remaining
        self._last_mono = self._mono()
        self.running = True

    def pause(self) -> None:
        """Pause the countdown without logging partial session time."""
        if not self.running:
            return
        now = self._mono()
        self._remaining = max(0.0, self._remaining - (now - self._last_mono))
        self._last_mono = now
        self.running = False
        self._pause_wall = self._wall()

    def close(self) -> None:
        """Save an unfinished focus session once, using whole minutes."""
        if self._close_saved:
            return
        if self.running:
            self.pause()
        self._save_partial_focus_on_close()
        self._close_saved = True

    def toggle(self) -> None:
        """The single Start/Pause toggle button."""
        if self.running:
            self.pause()
        else:
            self.start()

    def _save_partial_focus_on_close(self) -> None:
        if (self.period != Period.FOCUS
                or self._session_start_wall is None
                or self._session_initial_remaining is None):
            return
        elapsed = self._session_initial_remaining - self._remaining
        elapsed = min(max(0.0, elapsed), self._session_initial_remaining)
        if elapsed <= 0:
            return
        entry = SessionEntry.create(
            period=Period.FOCUS,
            minutes=math.floor(elapsed / 60.0),
            start_dt=self._session_start_wall,
            end_dt=self._pause_wall or self._wall(),
        )
        self.log.append(entry)

    # -- time advance ------------------------------------------------------

    def tick(self) -> Optional[Transition]:
        """Advance the countdown to now.

        Returns a Transition when the current period completed, else None.
        """
        now = self._mono()
        try:
            if not self.running:
                return None
            self._remaining -= now - self._last_mono
            if self._remaining > 0:
                return None
            return self._complete()
        finally:
            self._last_mono = now

    def _complete(self) -> Transition:
        """End-of-period behaviour (spec §2.4): log, sound, message, switch."""
        finished = self.period
        end_wall = self._wall()
        entry = SessionEntry.create(
            period=finished,
            minutes=self.settings.minutes_for(finished),
            start_dt=self._session_start_wall or end_wall,
            end_dt=end_wall,
        )
        self.log.append(entry)  # 1. log the completed session
        if self._notifier is not None:  # 2. notification sound (best effort)
            try:
                self._notifier()
            except Exception:
                pass

        next_period = self._next_period(finished)  # 4. switch to next period
        auto_start = self.settings.auto_start_for(next_period)
        # 3. visible message text (shown ~4 s by the view)
        message = f"Time is up, {Period.display_name(next_period)} starts now"

        self.period = next_period
        self._remaining = float(self.settings.duration_seconds(next_period))
        self._session_start_wall = None
        self._session_initial_remaining = None
        self._pause_wall = None
        self.running = False
        if auto_start:
            self.start()

        return Transition(finished, next_period, entry, auto_start, message)

    def _next_period(self, finished: str) -> str:
        if finished == Period.FOCUS:
            self.focus_count += 1
            if self.focus_count >= self.settings.sessions_before_long_break:
                return Period.LONG_BREAK
            return Period.SHORT_BREAK
        if finished == Period.LONG_BREAK:
            self.focus_count = 0  # after a long break the cycle restarts
            return Period.FOCUS
        return Period.FOCUS  # short break -> focus

    # -- settings ----------------------------------------------------------

    def update_settings(self, settings: Settings) -> None:
        """Apply new settings. A period that has not started yet picks up its
        new duration; a running/paused session keeps its remaining time.
        Persists to the settings file when a settings_path was given."""
        settings.validate()
        self.settings = settings
        if not self.is_session_active():
            self._remaining = float(settings.duration_seconds(self.period))
        if self._settings_path is not None:
            try:
                save_settings(settings, self._settings_path)
            except OSError:
                pass  # best-effort persistence; in-memory settings still apply


# ---------------------------------------------------------------------------
# Report statistics (spec §5) — pure stdlib, no GUI toolkit in this section
# ---------------------------------------------------------------------------

class ReportPreset:
    """Time windows the report view can review (spec §5)."""

    TODAY = "today"
    LAST_7_DAYS = "last_7_days"
    LAST_30_DAYS = "last_30_days"
    ALL_TIME = "all_time"

    ALL = (TODAY, LAST_7_DAYS, LAST_30_DAYS, ALL_TIME)

    DISPLAY_NAMES = {
        TODAY: "Today",
        LAST_7_DAYS: "Last 7 days",
        LAST_30_DAYS: "Last 30 days",
        ALL_TIME: "All time",
    }

    @classmethod
    def display_name(cls, preset: str) -> str:
        return cls.DISPLAY_NAMES[preset]

    @classmethod
    def check(cls, preset: str) -> None:
        if preset not in cls.ALL:
            raise ValueError(f"unknown report preset: {preset!r}")


def _parse_date(text: str) -> Optional[date]:
    """'YYYY-MM-DD' -> date; None when unparseable."""
    try:
        return date.fromisoformat(str(text))
    except ValueError:
        return None


def _parse_time(text: str) -> Optional[int]:
    """'HH:MM:SS' -> seconds since midnight; None when unparseable."""
    try:
        parts = str(text).split(":")
        if len(parts) != 3:
            return None
        hours, minutes, seconds = (int(part) for part in parts)
    except ValueError:
        return None
    if not (0 <= hours <= 23 and 0 <= minutes <= 59 and 0 <= seconds <= 59):
        return None
    return hours * 3600 + minutes * 60 + seconds


def split_entry_minutes_by_hour(entry: SessionEntry) -> Dict[int, float]:
    """Distribute an entry's `minutes` over hour-of-day buckets (0–23).

    The distribution is proportional to how much of the entry's [start, end]
    wall-clock interval overlaps each hour bucket, so the buckets always sum
    to `minutes` (the focused time — wall time between start and end can be
    longer when a session was paused). A session crossing midnight wraps
    past hour 23 into hour 0. Degenerate or unparseable entries attribute
    everything to the start hour, or nothing when the start is unparseable.
    """
    start = _parse_time(entry.start)
    if start is None:
        return {}
    end = _parse_time(entry.end)
    if end is None or end == start:
        return {start // 3600: float(entry.minutes)}
    if end < start:
        end += 24 * 3600  # crossed midnight
    total = end - start
    result: Dict[int, float] = {}
    first_bucket = start // 3600
    last_bucket = (end - 1) // 3600  # an exact end boundary adds nothing
    for bucket in range(first_bucket, last_bucket + 1):
        overlap = min(end, (bucket + 1) * 3600) - max(start, bucket * 3600)
        if overlap > 0:
            hour = bucket % 24
            result[hour] = (result.get(hour, 0.0)
                            + entry.minutes * overlap / total)
    return result


def preset_date_range(
    preset: str, today: date, dates: List[date]
) -> Tuple[date, date]:
    """Inclusive (start, end) dates of a report preset.

    ALL_TIME spans the earliest to the latest logged day (today when there
    is nothing logged yet); the fixed presets end at `today`.
    """
    ReportPreset.check(preset)
    if preset == ReportPreset.TODAY:
        return today, today
    if preset == ReportPreset.LAST_7_DAYS:
        return today - timedelta(days=6), today
    if preset == ReportPreset.LAST_30_DAYS:
        return today - timedelta(days=29), today
    if dates:
        return min(dates), max(dates)
    return today, today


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


def compute_report(
    entries: List[SessionEntry], preset: str, today: date
) -> ReportData:
    """Focus-only report statistics for a time window (spec §5).

    Breaks are ignored (spec §2.5). Per-hour values distribute each
    session's minutes over the hour buckets its start/end times overlap
    (see split_entry_minutes_by_hour) and average per day over the whole
    window — days without sessions count as zero. Per-day values sum the
    `minutes` field per calendar day and convert the totals to hours;
    every day in the window appears, with 0.0 when nothing was logged.
    Entries with unparseable dates are skipped.
    """
    ReportPreset.check(preset)
    dated: List[Tuple[date, SessionEntry]] = []
    for entry in entries:
        if entry.period != Period.FOCUS:
            continue
        day = _parse_date(entry.date)
        if day is not None:
            dated.append((day, entry))
    start, end = preset_date_range(preset, today, [day for day, _ in dated])
    days = (end - start).days + 1

    totals_by_day: Dict[date, float] = {}
    hour_totals = [0.0] * 24
    for day, entry in dated:
        if not start <= day <= end:
            continue
        totals_by_day[day] = totals_by_day.get(day, 0.0) + entry.minutes
        for hour, minutes in split_entry_minutes_by_hour(entry).items():
            hour_totals[hour] += minutes

    per_day_hours = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        minutes = totals_by_day.get(day, 0.0)
        per_day_hours.append((day.isoformat(), minutes / 60.0))
    return ReportData(
        preset=preset,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        days=days,
        per_hour_avg=[total / days for total in hour_totals],
        per_day_hours=per_day_hours,
        total_minutes=sum(totals_by_day.values()),
    )


def linear_trend(values: List[float]) -> Tuple[float, float]:
    """Least-squares linear trend (slope, intercept) over indices 0..n-1.

    Used for the per-day report chart (spec §5): a straight trend line
    shows the direction of focus time across the window. Degenerate inputs
    (fewer than two points) yield a horizontal line at the only/mean value.
    """
    n = len(values)
    if n == 0:
        return 0.0, 0.0
    if n == 1:
        return 0.0, float(values[0])
    sum_x = n * (n - 1) / 2.0
    sum_y = float(sum(values))
    sum_xy = float(sum(i * v for i, v in enumerate(values)))
    sum_xx = n * (n - 1) * (2 * n - 1) / 6.0
    denom = n * sum_xx - sum_x * sum_x
    if denom == 0:
        return 0.0, sum_y / n
    slope = (n * sum_xy - sum_x * sum_y) / denom
    intercept = (sum_y - slope * sum_x) / n
    return slope, intercept


def linear_trend_points(values: List[float]) -> List[Tuple[float, float]]:
    """Endpoints of the trend line in index space, spanning half a bin
    beyond the first/last index so the drawn line covers the full chart
    width (bar centers sit at integer indices)."""
    n = len(values)
    if n == 0:
        return []
    slope, intercept = linear_trend(values)
    return [(-0.5, intercept - 0.5 * slope),
            (n - 0.5, intercept + (n - 0.5) * slope)]


def gaussian_smooth_circular(
    values: List[float], sigma: float, samples_per_point: int = 4
) -> List[Tuple[float, float]]:
    """Smooth a cyclic series (hours of day) with a Gaussian kernel.

    The kernel distance wraps around the ends (hour 23 is adjacent to
    hour 0), which a straight trend line cannot express. Returns (x, y)
    samples in index space from -0.5 to n - 0.5 — half a bin beyond each
    end — so the drawn curve spans the full chart width and closes
    smoothly at the wraparound point. `sigma` is the kernel width in
    index units (hours for the per-hour chart).
    """
    if sigma <= 0:
        raise ValueError(f"sigma must be positive, got {sigma!r}")
    n = len(values)
    if n == 0:
        return []
    points = []
    for s in range(n * samples_per_point + 1):
        x = -0.5 + s / samples_per_point
        weighted = 0.0
        weight_sum = 0.0
        for i, value in enumerate(values):
            distance = abs(x - i)
            distance = min(distance, n - distance)  # wraparound
            weight = math.exp(-0.5 * (distance / sigma) ** 2)
            weighted += weight * value
            weight_sum += weight
        points.append((x, weighted / weight_sum if weight_sum else 0.0))
    return points


# ---------------------------------------------------------------------------
# GUI — thin view only: builds widgets, renders engine state, forwards events.
# No implementation logic in this section.
# ---------------------------------------------------------------------------

try:
    import cairo
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk, Pango
    GTK_AVAILABLE = True
except (ImportError, ValueError):  # no pycairo/PyGObject or no GTK4 typelib
    cairo = Gdk = GLib = Gtk = Pango = None  # type: ignore[assignment]
    GTK_AVAILABLE = False

CSS_TEMPLATE = """
window { background-color: #1e1e2e; color: #e6e6e6; }
window.main { font-size: __FONT_PT__pt; }
label { color: #e6e6e6; }
button { background-image: none; }
.flat {
  /* Shared look + FIXED size: settings-dialog buttons keep this size
     regardless of the main window's scale. */
  background-color: #313244; color: #e6e6e6;
  border: none; box-shadow: none;
  min-width: 0; min-height: 0;
  border-radius: 4.5pt; padding: 2.5pt 5.5pt; font-size: 8pt;
}
.flat:hover { background-color: #45475a; }
.flat:active { background-color: #3a3a50; }
.scale {
  /* Main-window buttons only (class "flat scale"): sizes follow the
     window scale. Listed after .flat so these override its fixed sizes. */
  border-radius: __RADIUS__pt;
  padding: __BTN_PAD_V__pt __BTN_PAD_H__pt;
  font-size: __BTN_PT__pt;
}
.start {
  /* Start/Pause button: 200% of a normal main-window button. Listed after
     .scale so these override it (the button has classes flat+scale+start). */
  border-radius: __START_RADIUS__pt;
  padding: __START_PAD_V__pt __START_PAD_H__pt;
  font-size: __START_PT__pt;
}
.big {
  /* Top-bar buttons (Hide time, Settings): 150% of a normal button.
     Listed after .scale so these override it (classes flat+scale+big). */
  border-radius: __BIG_RADIUS__pt;
  padding: __BIG_PAD_V__pt __BIG_PAD_H__pt;
  font-size: __BIG_PT__pt;
}
.close {
  padding: __CLOSE_PAD_V__pt __CLOSE_PAD_H__pt;
  font-size: __CLOSE_PT__pt;
}
.dot { font-size: __DOT_PT__pt; }
.status { font-size: __STATUS_PT__pt; font-weight: bold; }
.message { color: #9a9ab0; font-size: __MSG_PT__pt; }
.grip { color: #55556e; font-size: __GRIP_PT__pt; }
.session-dot { color: #55556e; font-size: __SDOT_PT__pt; }
.session-dot.filled { color: #4da3ff; }
.period-focus { color: #4da3ff; }
.period-short_break { color: #4cd97b; }
.period-long_break { color: #c792ea; }
.error { color: #ff6b6b; }
spinbutton, spinbutton text {
  background-color: #262636; color: #e6e6e6;
  border: none; border-radius: 4px;
}
checkbutton check {
  background-color: #262636; border: 1px solid #45475a; border-radius: 4px;
}
checkbutton check:checked { background-color: #4da3ff; }
scale trough { background-color: #313244; border-radius: 4px; }
scale slider { background-color: #9a9ab0; border-radius: 4px; }
textview, textview text {
  background-color: #262636; color: #e6e6e6;
  border: none; border-radius: 6px;
}
.chart-title { font-weight: bold; font-size: 9pt; }
/* Report-window dropdown + its popover (best effort: internal CSS nodes
   vary between GTK versions; gtk-application-prefer-dark-theme covers
   whatever these rules miss). */
dropdown {
  background-color: #262636; color: #e6e6e6;
  border: 1px solid #45475a; border-radius: 4px;
}
dropdown button {
  background-color: #262636; color: #e6e6e6;
  border: none; box-shadow: none;
}
popover, popover contents, popover listview, popover row {
  background-color: #262636; color: #e6e6e6;
}
"""


if GTK_AVAILABLE:

    _css_provider = None

    def _css_sizes(font_pt: float) -> dict:
        """All widget sizes derive from one base font size (pt); the ratios
        keep the design proportional at every scale. Buttons are deliberately
        compact; the countdown sizes itself separately (see CountdownLabel)."""
        f = font_pt
        return {
            "__FONT_PT__": f"{f:g}",
            "__BTN_PT__": f"{0.80 * f:.1f}",
            "__BTN_PAD_V__": f"{0.25 * f:.1f}",
            "__BTN_PAD_H__": f"{0.55 * f:.1f}",
            "__RADIUS__": f"{0.45 * f:.1f}",
            # Close button: 150% of a normal button (unique to the top bar,
            # so its ratios are simply scaled up here).
            "__CLOSE_PT__": f"{1.20 * f:.1f}",
            "__CLOSE_PAD_V__": f"{0.12 * f:.1f}",
            "__CLOSE_PAD_H__": f"{0.60 * f:.1f}",
            "__DOT_PT__": f"{0.95 * f:.1f}",
            # Status text ("FOCUS" etc.): 150% of its previous size.
            "__STATUS_PT__": f"{1.575 * f:.1f}",
            "__MSG_PT__": f"{0.80 * f:.1f}",
            "__GRIP_PT__": f"{0.75 * f:.1f}",
            "__SDOT_PT__": f"{0.85 * f:.1f}",
            # Start/Pause button: 200% of a normal main-window button.
            "__START_PT__": f"{1.60 * f:.1f}",
            "__START_PAD_V__": f"{0.50 * f:.1f}",
            "__START_PAD_H__": f"{1.10 * f:.1f}",
            "__START_RADIUS__": f"{0.90 * f:.1f}",
            # Top-bar buttons (Hide time, Settings): 150% of normal.
            "__BIG_PT__": f"{1.20 * f:.1f}",
            "__BIG_PAD_V__": f"{0.375 * f:.1f}",
            "__BIG_PAD_H__": f"{0.825 * f:.1f}",
            "__BIG_RADIUS__": f"{0.675 * f:.1f}",
        }

    def _install_css(font_pt: float = 10.0) -> None:
        """(Re)load the stylesheet into a single shared provider.

        font_pt is the main window's base font size; every other size is
        derived from it, so reloading with a new value scales the whole UI
        (buttons and labels included), not just the countdown. All values
        are explicit pt rules — em units and font inheritance proved
        unreliable in this GTK build.
        """
        global _css_provider
        css = CSS_TEMPLATE
        for key, value in _css_sizes(font_pt).items():
            css = css.replace(key, value)
        if _css_provider is None:
            _css_provider = Gtk.CssProvider()
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), _css_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
        if hasattr(_css_provider, "load_from_string"):
            _css_provider.load_from_string(css)
        else:
            _css_provider.load_from_data(css.encode("utf-8"))


    # The countdown renders at 75% of the size that would exactly fit its
    # cell (user preference: a bit smaller than maximum fit).
    COUNTDOWN_SCALE = 0.75

    def _countdown_font_px(width: int, height: int) -> int:
        """Countdown font size in pixels for a cell of width x height.

        Fits with a safety margin: line height ~1.2x the font size and
        monospace "MM:SS" ~3x wide, so the divisors keep the digits inside
        the cell at any window size. The result (and its clamps) is scaled
        by COUNTDOWN_SCALE.
        """
        fit = min(height / 1.3, width / 3.6) * COUNTDOWN_SCALE
        return max(round(28 * COUNTDOWN_SCALE),
                   min(round(120 * COUNTDOWN_SCALE), int(fit)))


    # Bar-chart colours (report window, spec §5).
    CHART_MUTED = (0.604, 0.604, 0.690)   # #9a9ab0 labels
    CHART_GRID = (0.20, 0.20, 0.29)       # subtle grid lines
    CHART_BAR = (0.302, 0.639, 1.0)       # focus blue #4da3ff
    CHART_TREND = (0.94, 0.71, 0.30)      # amber trend line

    def _nice_axis(max_value: float) -> Tuple[float, float]:
        """(axis max, tick step) with ~4-5 ticks, using 1/2/5 × 10^n steps."""
        if max_value <= 0:
            return 1.0, 0.25
        raw_step = max_value / 4.0
        magnitude = 10 ** math.floor(math.log10(raw_step))
        step = magnitude
        for mult in (1, 2, 5, 10):
            step = mult * magnitude
            if step >= raw_step:
                break
        return math.ceil(max_value / step) * step, step

    def _draw_bar_chart(cr, width: int, height: int, values: List[float],
                        labels: List[str], label_stride: int,
                        empty_message: str,
                        trend: Optional[List[Tuple[float, float]]] = None
                        ) -> None:
        """Draw one report bar chart (spec §5): y grid lines with value
        ticks, one bar per value, x labels thinned by label_stride, and an
        optional trend line through (x, y) index-space points (x maps onto
        bar centers). When all values are zero the empty message is shown
        centered instead."""
        left, right, top, bottom = 40, 6, 6, 22
        plot_w = width - left - right
        plot_h = height - top - bottom
        if plot_w <= 10 or plot_h <= 10:
            return
        cr.select_font_face("sans-serif", cairo.FONT_SLANT_NORMAL,
                            cairo.FONT_WEIGHT_NORMAL)
        if not values or max(values) <= 0:
            cr.set_font_size(11)
            cr.set_source_rgb(*CHART_MUTED)
            xb, yb, tw, th, _xa, _ya = cr.text_extents(empty_message)
            cr.move_to((width - tw) / 2 - xb, (height - th) / 2 - yb)
            cr.show_text(empty_message)
            return
        scale_max = max(values)
        if trend:
            # A linear trend can predict beyond the largest bar at the
            # edges; scale the axis so the line stays visible.
            scale_max = max(scale_max, max(y for _x, y in trend))
        axis_max, step = _nice_axis(scale_max)
        # Grid lines + y-axis value labels (the value=0 line is the x axis).
        cr.set_font_size(9)
        cr.set_line_width(1.0)
        value = 0.0
        while value <= axis_max + 1e-9:
            y = top + plot_h - (value / axis_max) * plot_h
            cr.set_source_rgb(*CHART_GRID)
            cr.move_to(left, y)
            cr.line_to(left + plot_w, y)
            cr.stroke()
            cr.set_source_rgb(*CHART_MUTED)
            xb, yb, tw, th, _xa, _ya = cr.text_extents(f"{value:g}")
            cr.move_to(left - 4 - tw - xb, y - th / 2 - yb)
            cr.show_text(f"{value:g}")
            value += step
        # Bars (all rectangles in one path, filled once).
        count = len(values)
        slot = plot_w / count
        bar_w = max(1.0, slot * 0.8)
        cr.set_source_rgb(*CHART_BAR)
        for index, value in enumerate(values):
            if value <= 0:
                continue
            bar_h = (value / axis_max) * plot_h
            x = left + index * slot + (slot - bar_w) / 2
            cr.rectangle(x, top + plot_h - bar_h, bar_w, bar_h)
        cr.fill()
        # Trend line overlay: polyline through the index-space points,
        # clipped to the plot area (a linear trend can dip below zero or
        # above the axis max at the edges).
        if trend:
            cr.save()
            cr.rectangle(left, top, plot_w, plot_h)
            cr.clip()
            cr.set_source_rgb(*CHART_TREND)
            cr.set_line_width(2.0)
            for index, (x, y) in enumerate(trend):
                px = left + (x + 0.5) * slot
                py = top + plot_h - (y / axis_max) * plot_h
                if index == 0:
                    cr.move_to(px, py)
                else:
                    cr.line_to(px, py)
            cr.stroke()
            cr.restore()
        # X labels, thinned out so they never overlap.
        cr.set_source_rgb(*CHART_MUTED)
        cr.set_font_size(9)
        for index in range(0, count, label_stride):
            xb, yb, tw, th, _xa, _ya = cr.text_extents(labels[index])
            center = left + index * slot + slot / 2
            cr.move_to(center - tw / 2 - xb, top + plot_h + 14)
            cr.show_text(labels[index])
        if trend:
            # Legend: short line sample + "trend" at the top-right corner.
            cr.set_source_rgb(*CHART_TREND)
            cr.set_line_width(2.0)
            lx = left + plot_w - 52
            ly = top + 10
            cr.move_to(lx, ly)
            cr.line_to(lx + 14, ly)
            cr.stroke()
            cr.set_font_size(9)
            cr.move_to(lx + 18, ly + 3)
            cr.show_text("trend")


    class PomodoroWindow(Gtk.ApplicationWindow):
        """Thin GTK view of a PomodoroEngine.

        Frameless compact widget: top bar (period dot + name, hide-time
        toggle, close "x"), countdown whose font scales with the window,
        message line, bottom row (Start/Pause, Settings, resize grip).
        Dragging anywhere moves the window (GtkWindowHandle). The opacity
        slider and the Report button live inside the settings panel; the
        button opens the report window with bar charts (spec §5).
        """

        POLL_MS = 200       # countdown refresh interval
        MESSAGE_MS = 4000   # transition message visible ~4 seconds (spec §2.4)
        MIN_WIDTH = 210     # compact minimum window size (210 + margins =
        MIN_HEIGHT = 140    # 222px, allowing the 225px start width)
        DESIGN_HEIGHT = 210  # window height the base font size is designed for
        DEFAULT_WIDTH = 250   # start size chosen by the user ("sweet spot")
        DEFAULT_HEIGHT = 160
        BASE_FONT_PT = 10.0
        MIN_SCALE = 0.6
        MAX_SCALE = 1.8
        SCALE_STEP = 0.05

        def __init__(self, app: "PomodoroApp", engine: PomodoroEngine) -> None:
            super().__init__(application=app, title="Pomodoro")
            self.engine = engine
            self._hide = False            # view state: hide the countdown
            # View state: window opacity, restored from the persisted settings.
            self._opacity_percent = self.engine.settings.opacity_percent
            self._poll_id = 0
            self._message_id = 0
            self._scale_bucket = None     # last applied UI-scale bucket
            self._last_font_pt = self.BASE_FONT_PT
            self._last_allocated = (0, 0)  # last size seen by the tick poll
            self._settings_window = None  # open settings dialog, if any
            self._report_window = None    # open report window, if any
            self._dots_n = 0              # session dots currently built
            self._dot_labels = []
            self.add_css_class("main")    # target of the scalable font rule
            self.set_decorated(False)     # frameless window
            self.set_default_size(self.DEFAULT_WIDTH, self.DEFAULT_HEIGHT)
            self.set_resizable(True)
            # Install the stylesheet at the scale matching the start size,
            # so the window's minimum size is computed with the right fonts
            # and it actually opens at DEFAULT_WIDTH x DEFAULT_HEIGHT
            # (installing at the generic default first would clamp it wider).
            initial_h = self.DEFAULT_HEIGHT - 8  # top + bottom margins
            bucket = round(max(self.MIN_SCALE,
                               min(self.MAX_SCALE,
                                   initial_h / self.DESIGN_HEIGHT))
                           / self.SCALE_STEP) * self.SCALE_STEP
            self._scale_bucket = bucket
            self._last_font_pt = round(self.BASE_FONT_PT * bucket, 1)
            _install_css(self._last_font_pt)
            self._build_widgets()
            self._render()
            self.set_opacity(self._opacity_percent / 100.0)  # restored opacity
            # Size changes are detected by polling the allocation on frame
            # ticks: do_size_allocate vfunc overrides do not fire reliably
            # in this PyGObject/GTK combination.
            self.main_box.add_tick_callback(self._on_tick)
            self._poll_id = GLib.timeout_add(self.POLL_MS, self._poll)
            self.connect("close-request", self._on_close_request)
            self.connect("destroy", self._on_destroy)

        # -- construction (display only) ----------------------------------

        def _flat_button(self, label: str, callback,
                         scale: bool = False) -> "Gtk.Button":
            button = Gtk.Button(label=label)
            button.add_css_class("flat")
            if scale:
                # Main-window buttons scale with the window; dialog buttons
                # (no "scale" class) keep the fixed .flat size.
                button.add_css_class("scale")
            button.connect("clicked", callback)
            return button

        def _build_widgets(self) -> None:
            self._content = Gtk.WindowHandle()  # drag anywhere to move
            self.main_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.main_box.set_margin_top(4)
            self.main_box.set_margin_bottom(4)
            self.main_box.set_margin_start(6)
            self.main_box.set_margin_end(6)
            self.main_box.set_size_request(self.MIN_WIDTH, self.MIN_HEIGHT)

            # Top bar: period dot + name (left), hide toggle + close (right)
            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            self.dot = Gtk.Label(label="●")
            self.dot.add_css_class("dot")
            self.status = Gtk.Label()
            self.status.add_css_class("status")
            self.status.set_halign(Gtk.Align.START)
            # Ellipsize + expand: a long period name ("Long Break") at 150%
            # must not force the window wider — it truncates instead.
            self.status.set_ellipsize(Pango.EllipsizeMode.END)
            self.status.set_hexpand(True)
            spacer = Gtk.Label()
            spacer.set_hexpand(True)
            self.hide_button = self._flat_button("Hide time",
                                                 self._on_hide_toggle,
                                                 scale=True)
            self.hide_button.add_css_class("big")  # 150% size
            self.settings_button = self._flat_button(
                "⚙", lambda _b: self._open_settings(), scale=True)
            self.settings_button.add_css_class("big")  # 150% size
            self.settings_button.set_tooltip_text("Settings")
            self.close_button = self._flat_button("×", lambda _b: self.close(),
                                                  scale=True)
            self.close_button.add_css_class("close")
            for w in (self.dot, self.status, spacer, self.hide_button,
                      self.settings_button, self.close_button):
                top.append(w)

            # Large monospace countdown, drawn with cairo on a DrawingArea:
            # a DrawingArea's minimum size is fixed (unlike a Label, whose
            # minimum grows with its font and would lock the window size in
            # a feedback loop), so the window can always shrink freely.
            self.countdown = Gtk.DrawingArea()
            self.countdown.set_size_request(60, 30)
            self.countdown.set_hexpand(True)
            self.countdown.set_vexpand(True)
            self.countdown.set_draw_func(self._draw_countdown)
            self._countdown_text = ""

            # Session progress dots: filled = focus sessions done in this
            # cycle, empty = sessions left until the long break.
            self.dots_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            self.dots_box.set_halign(Gtk.Align.CENTER)

            # Transition message line — hidden until there is a message,
            # so it reserves no empty row in the layout.
            self.message = Gtk.Label()
            self.message.add_css_class("message")
            self.message.set_halign(Gtk.Align.CENTER)
            self.message.set_visible(False)

            # Bottom row: CenterBox centers Start/Pause against the full
            # window width, while the resize grip stays at the right corner.
            # A plain Box would center the button only in the space left of
            # the grip, making it visibly offset from the session dots.
            bottom = Gtk.CenterBox()
            bottom.set_hexpand(True)
            self.toggle_button = self._flat_button("Start", self._on_toggle,
                                                   scale=True)
            self.toggle_button.add_css_class("start")  # 200% size
            self.toggle_button.set_hexpand(False)
            self.toggle_button.set_halign(Gtk.Align.CENTER)
            self.grip = Gtk.Label(label="◢")
            self.grip.add_css_class("grip")
            self.grip.set_cursor(Gdk.Cursor.new_from_name("se-resize"))
            drag = Gtk.GestureDrag()
            self.grip.add_controller(drag)
            drag.connect("drag-begin", self._on_grip_drag_begin)
            bottom.set_center_widget(self.toggle_button)
            bottom.set_end_widget(self.grip)

            for w in (top, self.countdown, self.dots_box,
                      self.message, bottom):
                self.main_box.append(w)
            self._content.set_child(self.main_box)
            self.set_child(self._content)

        # -- event forwarding (no logic) -----------------------------------

        def _on_toggle(self, _button) -> None:
            self.engine.toggle()
            self._render()

        def _on_hide_toggle(self, _button) -> None:
            self._hide = not self._hide
            self._render()

        def _on_opacity(self, value: float) -> None:
            # Apply to the window itself so the background becomes
            # translucent too, not just the content widgets — and to the
            # settings dialog as well while it is open.
            self._opacity_percent = int(value)
            alpha = value / 100.0
            self.set_opacity(alpha)
            if self._settings_window is not None:
                try:
                    self._settings_window.set_opacity(alpha)
                except Exception:
                    self._settings_window = None  # stale ref; drop it

        def _on_tick(self, _widget, _frame_clock) -> bool:
            # Frame-tick polling of the allocation: do_size_allocate vfunc
            # overrides do not fire reliably in this PyGObject/GTK build,
            # so size changes are detected by reading it every frame.
            w = self.main_box.get_width()
            h = self.main_box.get_height()
            if w > 1 and h > 1 and (w, h) != self._last_allocated:
                self._last_allocated = (w, h)
                self._apply_size(w, h)
            return True  # keep ticking

        def _apply_size(self, width: int, height: int) -> None:
            # UI-wide scale from the window height, quantized so the
            # stylesheet is only reloaded when the scale actually changes.
            scale = max(self.MIN_SCALE,
                        min(self.MAX_SCALE, height / self.DESIGN_HEIGHT))
            bucket = round(scale / self.SCALE_STEP) * self.SCALE_STEP
            if bucket != self._scale_bucket:
                self._scale_bucket = bucket
                GLib.idle_add(self._apply_scale, bucket)
        def _apply_scale(self, bucket: float) -> bool:
            self._last_font_pt = round(self.BASE_FONT_PT * bucket, 1)
            _install_css(self._last_font_pt)
            return False  # one-shot idle

        def _on_grip_drag_begin(self, gesture, _x: float, _y: float) -> None:
            # Best-effort corner resize; GTK's native edge resize may also
            # work. The whole body is guarded: the grip must never crash
            # the app, whatever the GTK version's API looks like.
            try:
                surface = self.get_surface()
                event = gesture.get_current_event()
                if surface is None or event is None:
                    return
                _ok, x, y = event.get_position()
                button = gesture.get_current_button()
                timestamp = event.get_time()
                device = (event.get_device()
                          if hasattr(event, "get_device") else None)
                if hasattr(surface, "begin_resize"):  # newer GTK4
                    surface.begin_resize(Gdk.SurfaceEdge.SOUTH_EAST, device,
                                         button, x, y, timestamp)
                elif hasattr(surface, "begin_resize_drag"):  # older GTK4
                    surface.begin_resize_drag(Gdk.SurfaceEdge.SOUTH_EAST,
                                              button, x, y, timestamp)
            except Exception:
                pass

        # -- rendering ------------------------------------------------------

        def _poll(self) -> bool:
            transition = self.engine.tick()
            if transition is not None:
                self._show_message(transition.message)
            self._render()
            return True  # keep the GLib timeout running

        def _render(self) -> None:
            period = self.engine.period
            period_class = "period-" + period
            self.dot.set_css_classes(["dot", period_class])
            self.status.set_css_classes(["status", period_class])
            self.status.set_text(Period.display_name(period).upper())
            self._countdown_text = self.engine.display_time(hide=self._hide)
            self.countdown.queue_draw()
            self.toggle_button.set_label(
                "Pause" if self.engine.running else "Start")
            self.hide_button.set_label(
                "Show time" if self._hide else "Hide time")
            self._render_dots()

        def _render_dots(self) -> None:
            """Session progress: one dot per focus session before the long
            break; filled dots are done, empty dots are still to come."""
            n = self.engine.settings.sessions_before_long_break
            filled = min(self.engine.focus_count, n)
            if n != self._dots_n:
                self._dots_n = n
                child = self.dots_box.get_first_child()
                while child is not None:
                    nxt = child.get_next_sibling()
                    self.dots_box.remove(child)
                    child = nxt
                self._dot_labels = []
                for _ in range(n):
                    label = Gtk.Label(label="●")
                    self.dots_box.append(label)
                    self._dot_labels.append(label)
            for i, label in enumerate(self._dot_labels):
                classes = ["session-dot"]
                if i < filled:
                    classes.append("filled")
                label.set_css_classes(classes)

        def _draw_countdown(self, _area, cr, width: int, height: int) -> None:
            """Render the countdown centered, at a font size that fits the
            current cell (recomputed every frame, so it always fits)."""
            text = self._countdown_text
            if not text:
                return
            cr.select_font_face("monospace", cairo.FONT_SLANT_NORMAL,
                                cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(_countdown_font_px(width, height))
            xb, yb, tw, th, _xa, _ya = cr.text_extents(text)
            cr.set_source_rgb(0.902, 0.902, 0.902)  # FG #e6e6e6
            cr.move_to((width - tw) / 2 - xb, (height - th) / 2 - yb)
            cr.show_text(text)

        def _show_message(self, text: str) -> None:
            self.message.set_text(text)
            self.message.set_visible(True)
            if self._message_id:
                GLib.source_remove(self._message_id)
            self._message_id = GLib.timeout_add(
                self.MESSAGE_MS, self._clear_message)

        def _clear_message(self) -> bool:
            self.message.set_text("")
            self.message.set_visible(False)
            self._message_id = 0
            return False  # one-shot timeout

        def _on_close_request(self, _window) -> bool:
            self.engine.close()  # save before the window disappears
            return False  # allow the close

        def _on_destroy(self, _window) -> None:
            # Fallback for shutdown paths without close-request. Engine close
            # is idempotent, so a preceding close-request cannot duplicate it.
            self.engine.close()
            if self._poll_id:
                GLib.source_remove(self._poll_id)
                self._poll_id = 0
            if self._message_id:
                GLib.source_remove(self._message_id)
                self._message_id = 0

        # -- settings panel: values + opacity slider + report button --------

        def _spin_row(self, box, label_text, value, lower, upper):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            label = Gtk.Label(label=label_text)
            label.set_hexpand(True)
            label.set_halign(Gtk.Align.START)
            adjustment = Gtk.Adjustment(
                value=value, lower=lower, upper=upper,
                step_increment=1, page_increment=5,
            )
            spin = Gtk.SpinButton(adjustment=adjustment, numeric=True)
            spin.set_size_request(80, -1)
            row.append(label)
            row.append(spin)
            box.append(row)
            return spin

        def _open_settings(self) -> None:
            win = Gtk.Window(title="Settings")
            # Register with the application so it is tracked in
            # get_windows() and the app stays alive while it is open.
            win.set_application(self.get_application())
            win.set_transient_for(self)
            win.set_modal(True)
            # Mirror the main window's opacity onto the dialog, and keep
            # tracking it so later slider changes reach it too.
            self._settings_window = win
            win.set_opacity(self._opacity_percent / 100.0)
            s = self.engine.settings
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            for side in ("top", "bottom", "start", "end"):
                getattr(body, f"set_margin_{side}")(16)

            focus_spin = self._spin_row(body, "Focus duration (min)",
                                        s.focus_minutes, 1, 180)
            short_spin = self._spin_row(body, "Short break (min)",
                                        s.short_break_minutes, 1, 60)
            long_spin = self._spin_row(body, "Long break (min)",
                                       s.long_break_minutes, 1, 120)
            sessions_spin = self._spin_row(body, "Sessions before long break",
                                           s.sessions_before_long_break, 1, 20)

            breaks_check = Gtk.CheckButton(label="Auto-start breaks")
            breaks_check.set_active(s.auto_start_breaks)
            body.append(breaks_check)
            focus_check = Gtk.CheckButton(label="Auto-start focus periods")
            focus_check.set_active(s.auto_start_focus)
            body.append(focus_check)

            # Opacity slider (spec §2.2; lives here, not on the main window)
            opacity_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            opacity_label = Gtk.Label(label="Opacity")
            opacity_label.set_halign(Gtk.Align.START)
            opacity_label.set_hexpand(True)
            opacity_adj = Gtk.Adjustment(
                value=self._opacity_percent, lower=20, upper=100,
                step_increment=1, page_increment=5,
            )
            opacity_scale = Gtk.Scale(
                orientation=Gtk.Orientation.HORIZONTAL,
                adjustment=opacity_adj,
            )
            opacity_scale.set_draw_value(False)
            opacity_scale.set_size_request(160, -1)
            opacity_scale.connect(
                "value-changed",
                lambda scale: self._on_opacity(scale.get_value()),
            )
            opacity_row.append(opacity_label)
            opacity_row.append(opacity_scale)
            body.append(opacity_row)

            # Report (spec §5): a button inside settings opens the report
            # window with the time-window dropdown and the bar charts.
            report_button = self._flat_button(
                "Report…", lambda _b: self._open_report(win))
            report_button.set_halign(Gtk.Align.START)
            body.append(report_button)

            error = Gtk.Label()
            error.add_css_class("error")
            error.set_halign(Gtk.Align.START)
            body.append(error)

            previous_opacity = self._opacity_percent
            applied = False

            def on_ok(_button) -> None:
                nonlocal applied
                try:
                    self.engine.update_settings(Settings(
                        focus_minutes=focus_spin.get_value_as_int(),
                        short_break_minutes=short_spin.get_value_as_int(),
                        long_break_minutes=long_spin.get_value_as_int(),
                        sessions_before_long_break=(
                            sessions_spin.get_value_as_int()),
                        auto_start_breaks=breaks_check.get_active(),
                        auto_start_focus=focus_check.get_active(),
                        opacity_percent=int(opacity_scale.get_value()),
                    ))
                except ValueError as exc:
                    error.set_text(str(exc))
                    return
                applied = True
                win.close()

            def on_close_request(_win) -> bool:
                # Cancel / Esc / title-bar X: revert the live opacity
                # preview to what it was before the dialog opened.
                if not applied:
                    self._on_opacity(previous_opacity)
                # The dialog is closing either way (OK or Cancel). GTK4
                # emits ::destroy only at finalization, so clear the
                # reference here instead of relying on that signal.
                self._settings_window = None
                # The report window is modal on top of this dialog; close
                # it along with the settings panel.
                if self._report_window is not None:
                    self._report_window.close()
                    self._report_window = None
                return False  # allow the close

            win.connect("close-request", on_close_request)

            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            buttons.set_halign(Gtk.Align.END)
            ok_button = self._flat_button("OK", on_ok)
            cancel_button = self._flat_button("Cancel", lambda _b: win.close())
            buttons.append(ok_button)
            buttons.append(cancel_button)
            body.append(buttons)

            win.set_child(body)
            win.present()

        def _open_report(self, settings_win: "Gtk.Window") -> None:
            """Open the report window (spec §5) from the settings panel."""
            if self._report_window is not None:
                self._report_window.present()
                return

            def on_close() -> None:
                self._report_window = None

            report = ReportWindow(self.get_application(), settings_win,
                                  self.engine, on_close)
            self._report_window = report
            # The report window always stays fully opaque, regardless of
            # the opacity slider setting (user preference).
            report.present()


    class ReportWindow(Gtk.Window):
        """Report view (spec §5): a time-window preset dropdown and two
        cairo-drawn bar charts — average focus minutes per hour of day and
        focus hours per day. Focus sessions only (spec §2.5); all numbers
        come from compute_report() in the logic core."""

        CHART_HEIGHT = 180
        DAY_BAR_MIN_W = 10  # px per day before the day chart scrolls
        HOUR_TREND_SIGMA = 1.5  # gaussian kernel width (hours), chart 1

        def __init__(self, app: "Gtk.Application", parent: "Gtk.Window",
                     engine: PomodoroEngine, on_close) -> None:
            super().__init__(title="Report")
            self.set_application(app)
            self.set_transient_for(parent)
            self.set_modal(True)
            self.set_default_size(560, 560)
            self._engine = engine
            self._on_close = on_close
            self._preset = ReportPreset.LAST_7_DAYS
            self._data: Optional[ReportData] = None
            self._hour_trend: Optional[List[Tuple[float, float]]] = None
            self._day_trend: Optional[List[Tuple[float, float]]] = None

            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            for side in ("top", "bottom", "start", "end"):
                getattr(body, f"set_margin_{side}")(12)

            # Time-window preset dropdown (spec §5).
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            window_label = Gtk.Label(label="Time window")
            window_label.set_halign(Gtk.Align.START)
            self._dropdown = Gtk.DropDown.new(
                Gtk.StringList.new([ReportPreset.display_name(p)
                                    for p in ReportPreset.ALL]),
                None,
            )
            self._dropdown.set_selected(
                ReportPreset.ALL.index(self._preset))
            self._dropdown.connect("notify::selected",
                                   self._on_preset_changed)
            row.append(window_label)
            row.append(self._dropdown)
            body.append(row)

            # Chart 1: average focus minutes per hour of day (24 bars).
            body.append(self._chart_title(
                "Average focus time per hour of day (min/day)"))
            self._hour_area = Gtk.DrawingArea()
            self._hour_area.set_size_request(400, self.CHART_HEIGHT)
            self._hour_area.set_hexpand(True)
            self._hour_area.set_vexpand(True)
            self._hour_area.set_draw_func(self._draw_hour_chart)
            body.append(self._hour_area)

            # Chart 2: focus hours per day; scrolls horizontally when a
            # long window would make the bars too thin to read.
            body.append(self._chart_title("Focus time per day (h)"))
            scrolled = Gtk.ScrolledWindow()
            scrolled.set_policy(Gtk.PolicyType.AUTOMATIC,
                                Gtk.PolicyType.NEVER)
            scrolled.set_vexpand(True)
            self._day_area = Gtk.DrawingArea()
            self._day_area.set_size_request(400, self.CHART_HEIGHT)
            self._day_area.set_hexpand(True)
            self._day_area.set_vexpand(True)
            self._day_area.set_draw_func(self._draw_day_chart)
            scrolled.set_child(self._day_area)
            body.append(scrolled)

            self._summary = Gtk.Label()
            self._summary.add_css_class("message")
            self._summary.set_halign(Gtk.Align.START)
            body.append(self._summary)

            self.set_child(body)
            self.connect("close-request", self._on_close_request)
            self._reload()

        def _chart_title(self, text: str) -> "Gtk.Label":
            label = Gtk.Label(label=text)
            label.add_css_class("chart-title")
            label.set_halign(Gtk.Align.START)
            return label

        def _on_preset_changed(self, dropdown, _pspec) -> None:
            index = dropdown.get_selected()
            if index >= len(ReportPreset.ALL):
                return  # GTK_INVALID_LIST_POSITION: nothing selected
            self._preset = ReportPreset.ALL[index]
            self._reload()

        def _on_close_request(self, _win) -> bool:
            self._on_close()
            return False  # default handler destroys the window

        def _reload(self) -> None:
            self._data = compute_report(self._engine.log.load(),
                                        self._preset,
                                        datetime.now().date())
            data = self._data
            # Trend overlays: circular gaussian smoothing for the cyclic
            # hour chart, least-squares linear regression for the days.
            self._hour_trend = gaussian_smooth_circular(
                data.per_hour_avg, self.HOUR_TREND_SIGMA)
            self._day_trend = linear_trend_points(
                [value for _day, value in data.per_day_hours])
            count = len(data.per_day_hours)
            self._day_area.set_size_request(
                max(400, count * self.DAY_BAR_MIN_W + 50), self.CHART_HEIGHT)
            plural = "day" if data.days == 1 else "days"
            self._summary.set_text(
                f"{data.start_date} → {data.end_date} · "
                f"{data.days} {plural} · "
                f"total {data.total_minutes:.0f} min")
            self._hour_area.queue_draw()
            self._day_area.queue_draw()

        def _draw_hour_chart(self, _area, cr, width: int, height: int) -> None:
            if self._data is None:
                return
            _draw_bar_chart(
                cr, width, height,
                values=self._data.per_hour_avg,
                labels=[f"{hour:02d}" for hour in range(24)],
                label_stride=3,
                empty_message="No focus sessions in this window",
                trend=self._hour_trend,
            )

        def _draw_day_chart(self, _area, cr, width: int, height: int) -> None:
            if self._data is None:
                return
            values = [value for _day, value in self._data.per_day_hours]
            # Date labels use MM-DD.
            labels = [day[5:] for day, _value in self._data.per_day_hours]
            stride = max(1, math.ceil(len(values) / 8))
            _draw_bar_chart(
                cr, width, height,
                values=values,
                labels=labels,
                label_stride=stride,
                empty_message="No focus sessions in this window",
                trend=self._day_trend,
            )


    class PomodoroApp(Gtk.Application):
        """Application shell; owns the single PomodoroWindow."""

        def __init__(self, engine: PomodoroEngine) -> None:
            super().__init__(
                application_id="io.github.salamander16.PomodoroTimer")
            try:
                # Built-in widgets the CSS does not cover (dropdown
                # popovers, scrollbars) follow the dark theme.
                gtk_settings = Gtk.Settings.get_default()
                if gtk_settings is not None:
                    gtk_settings.set_property(
                        "gtk-application-prefer-dark-theme", True)
            except Exception:
                pass  # property unavailable on this GTK version
            self.engine = engine
            self.window: Optional[PomodoroWindow] = None
            self.connect("activate", self._on_activate)

        def _on_activate(self, _app) -> None:
            if self.window is None:
                # The window constructor installs the stylesheet at the
                # scale matching the start size.
                self.window = PomodoroWindow(self, self.engine)
            self.window.present()


def _gtk_bell() -> None:
    """Last-resort notification sound: the desktop bell (best effort)."""
    try:
        display = Gdk.Display.get_default()
        if display is not None:
            display.beep()
    except Exception:
        pass


def main() -> None:
    if not GTK_AVAILABLE:
        raise SystemExit(
            "GTK 4 + PyGObject + pycairo are required (Debian/Ubuntu: "
            "sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0)."
        )
    settings_path = default_settings_path()
    engine = PomodoroEngine(
        settings=load_settings(settings_path),
        settings_path=settings_path,
        notifier=lambda: play_notification_sound(bell=_gtk_bell))
    # Closing the window ends the application: no tray, no background
    # process (spec §2.6). Always-on-top is unavailable on GNOME/Wayland
    # (see module docstring) — approved deviation from spec §2.6.
    PomodoroApp(engine).run(None)


if __name__ == "__main__":
    main()
