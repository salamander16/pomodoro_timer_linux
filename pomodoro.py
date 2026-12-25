#!/usr/bin/env python3
"""Pomodoro Timer — Linux desktop widget (Python 3.8+, stdlib + Tkinter only).

Implements the three-period Pomodoro cycle (Focus / Short Break / Long Break)
as a compact always-on-top widget with a settings panel, daily report and a
JSON session log (see spec.md).

Architecture
------------
All behaviour lives in the *logic core* below (Period, Settings, SessionLog,
PomodoroEngine, play_notification_sound, format_report). It has no Tkinter
dependency and uses injectable clocks, so it is fully unit-testable headlessly
(see test_pomodoro.py).

The Tkinter GUI at the bottom of this file is a *thin view*: its methods only
build widgets, render engine state and forward user events to the engine.
No implementation logic lives there.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional


# ---------------------------------------------------------------------------
# Logic core — no Tkinter in this section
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
    """One completed session as stored in the JSON log (spec §2.5)."""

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
    """JSON file store for completed sessions."""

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
        """Append one completed session and persist the log."""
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
# then the Tk bell. Each candidate: (argv, file that must exist or None).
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
    """All timer behaviour (spec §2.1, §2.2, §2.4). No Tkinter here.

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
    ) -> None:
        self.settings = settings if settings is not None else Settings()
        self.settings.validate()
        self.log = log if log is not None else SessionLog()
        self._notifier = notifier
        self._mono = mono
        self._wall = wall

        self.period = Period.FOCUS
        self._remaining = float(self.settings.duration_seconds(self.period))
        self.running = False
        self.focus_count = 0  # completed focus sessions in the current cycle
        self._last_mono = self._mono()
        self._session_start_wall: Optional[datetime] = None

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
        if self._session_start_wall is None:
            self._session_start_wall = self._wall()
        self._last_mono = self._mono()
        self.running = True

    def pause(self) -> None:
        """Pause the countdown. The unfinished session is never logged:
        only completed sessions are appended to the log (spec §2.2)."""
        self.running = False
        self._last_mono = self._mono()

    def toggle(self) -> None:
        """The single Start/Pause toggle button."""
        if self.running:
            self.pause()
        else:
            self.start()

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
        new duration; a running/paused session keeps its remaining time."""
        settings.validate()
        self.settings = settings
        if not self.is_session_active():
            self._remaining = float(settings.duration_seconds(self.period))


# ---------------------------------------------------------------------------
# GUI — thin view only: builds widgets, renders engine state, forwards events.
# No implementation logic in this section.
# ---------------------------------------------------------------------------

try:
    import tkinter as tk
except ImportError:  # headless systems without python3-tk
    tk = None  # type: ignore[assignment]

BG = "#1e1e2e"       # dark theme background
FG = "#e6e6e6"       # primary text
BUTTON_BG = "#313244"
ERROR_FG = "#ff6b6b"


if tk is not None:

    class PomodoroApp:
        """Thin Tkinter view of a PomodoroEngine (spec §4 layout)."""

        POLL_MS = 200       # countdown refresh interval
        MESSAGE_MS = 4000   # transition message visible ~4 seconds (spec §2.4)
        MIN_WIDTH = 300     # spec §2.6
        MIN_HEIGHT = 180

        def __init__(self, root: "tk.Tk", engine: PomodoroEngine) -> None:
            self.root = root
            self.engine = engine
            self.hide_var = tk.BooleanVar(value=False)
            self._message_after_id: Optional[str] = None
            self._configure_window()
            self._build_widgets()
            self._render()
            self._poll()

        # -- construction (display only) ----------------------------------

        def _configure_window(self) -> None:
            self.root.title("Pomodoro")
            self.root.geometry("320x220")
            self.root.minsize(self.MIN_WIDTH, self.MIN_HEIGHT)
            self.root.attributes("-topmost", True)  # always on top (spec §2.6)
            self.root.configure(bg=BG)

        def _button(self, parent, text, command):
            return tk.Button(
                parent, text=text, command=command,
                bg=BUTTON_BG, fg=FG,
                activebackground="#45475a", activeforeground=FG,
                relief="flat", padx=10, pady=4,
            )

        def _build_widgets(self) -> None:
            # Row 1: status label (left) + "Hide time" checkbox (right)
            top = tk.Frame(self.root, bg=BG)
            top.pack(fill="x", padx=10, pady=(10, 0))
            self.status_label = tk.Label(top, bg=BG, font=("Sans", 12, "bold"))
            self.status_label.pack(side="left")
            tk.Checkbutton(
                top, text="Hide time", variable=self.hide_var, command=self._render,
                bg=BG, fg=FG, selectcolor=BUTTON_BG,
                activebackground=BG, activeforeground=FG,
            ).pack(side="right")

            # Row 2: large monospace countdown
            self.time_label = tk.Label(
                self.root, bg=BG, fg=FG, font=("Monospace", 44, "bold"))
            self.time_label.pack(fill="both", expand=True, padx=10)

            # Row 3: transition message line
            self.message_label = tk.Label(self.root, bg=BG, fg=FG, font=("Sans", 10))
            self.message_label.pack(fill="x", padx=10)

            # Row 4: Start/Pause toggle button
            self.toggle_button = self._button(self.root, "Start", self._on_toggle)
            self.toggle_button.pack(pady=6)

            # Row 5: Settings | Report (left), opacity slider (right)
            bottom = tk.Frame(self.root, bg=BG)
            bottom.pack(fill="x", padx=10, pady=(0, 10))
            self._button(bottom, "Settings", self._open_settings).pack(side="left")
            self._button(bottom, "Report", self._open_report).pack(
                side="left", padx=(6, 0))
            tk.Label(bottom, text="Opacity", bg=BG, fg=FG).pack(side="right")
            self.opacity_slider = tk.Scale(
                bottom, from_=20, to=100, orient="horizontal", showvalue=False,
                bg=BG, fg=FG, highlightthickness=0,
                troughcolor=BUTTON_BG, command=self._on_opacity,
            )
            self.opacity_slider.set(100)
            self.opacity_slider.pack(side="right")

        # -- event forwarding (no logic) -----------------------------------

        def _on_toggle(self) -> None:
            self.engine.toggle()
            self._render()

        def _on_opacity(self, value: str) -> None:
            try:
                self.root.attributes("-alpha", float(value) / 100.0)
            except tk.TclError:
                pass  # no compositing WM: silently ignored (spec §2.6)

        # -- rendering ------------------------------------------------------

        def _poll(self) -> None:
            transition = self.engine.tick()
            if transition is not None:
                self._show_message(transition.message)
            self._render()
            self.root.after(self.POLL_MS, self._poll)

        def _render(self) -> None:
            period = self.engine.period
            self.status_label.config(
                text=Period.display_name(period).upper(),
                fg=Period.color(period),
            )
            self.time_label.config(
                text=self.engine.display_time(hide=self.hide_var.get()))
            self.toggle_button.config(
                text="Pause" if self.engine.running else "Start")

        def _show_message(self, text: str) -> None:
            self.message_label.config(text=text)
            if self._message_after_id is not None:
                self.root.after_cancel(self._message_after_id)
            self._message_after_id = self.root.after(
                self.MESSAGE_MS, self._clear_message)

        def _clear_message(self) -> None:
            self.message_label.config(text="")
            self._message_after_id = None

        # -- settings panel (spec §2.3) --------------------------------------

        def _open_settings(self) -> None:
            win = tk.Toplevel(self.root)
            win.title("Settings")
            win.configure(bg=BG)
            win.transient(self.root)
            s = self.engine.settings
            vars_ = {
                "focus": tk.IntVar(value=s.focus_minutes),
                "short": tk.IntVar(value=s.short_break_minutes),
                "long": tk.IntVar(value=s.long_break_minutes),
                "sessions": tk.IntVar(value=s.sessions_before_long_break),
                "auto_breaks": tk.BooleanVar(value=s.auto_start_breaks),
                "auto_focus": tk.BooleanVar(value=s.auto_start_focus),
            }
            rows = [
                ("Focus duration (min)", "focus", 1, 180),
                ("Short break (min)", "short", 1, 60),
                ("Long break (min)", "long", 1, 120),
                ("Sessions before long break", "sessions", 1, 20),
            ]
            for i, (label, key, lo, hi) in enumerate(rows):
                tk.Label(win, text=label, bg=BG, fg=FG).grid(
                    row=i, column=0, sticky="w", padx=10, pady=4)
                tk.Spinbox(
                    win, from_=lo, to=hi, textvariable=vars_[key], width=6,
                    bg=BUTTON_BG, fg=FG, buttonbackground=BUTTON_BG,
                ).grid(row=i, column=1, padx=10)
            r = len(rows)
            for j, (label, key) in enumerate([
                ("Auto-start breaks", "auto_breaks"),
                ("Auto-start focus periods", "auto_focus"),
            ]):
                tk.Checkbutton(
                    win, text=label, variable=vars_[key],
                    bg=BG, fg=FG, selectcolor=BUTTON_BG,
                    activebackground=BG, activeforeground=FG,
                ).grid(row=r + j, column=0, columnspan=2, sticky="w", padx=10)
            error = tk.Label(win, text="", bg=BG, fg=ERROR_FG)
            error.grid(row=r + 2, column=0, columnspan=2, sticky="w", padx=10)

            def on_ok() -> None:
                try:
                    self.engine.update_settings(Settings(
                        focus_minutes=vars_["focus"].get(),
                        short_break_minutes=vars_["short"].get(),
                        long_break_minutes=vars_["long"].get(),
                        sessions_before_long_break=vars_["sessions"].get(),
                        auto_start_breaks=vars_["auto_breaks"].get(),
                        auto_start_focus=vars_["auto_focus"].get(),
                    ))
                except (ValueError, tk.TclError) as exc:
                    error.config(text=str(exc))
                    return
                win.destroy()

            buttons = tk.Frame(win, bg=BG)
            buttons.grid(row=r + 3, column=0, columnspan=2, pady=8)
            self._button(buttons, "OK", on_ok).pack(side="left", padx=4)
            self._button(buttons, "Cancel", win.destroy).pack(side="left", padx=4)

        # -- report view (spec §2.5) -----------------------------------------

        def _open_report(self) -> None:
            win = tk.Toplevel(self.root)
            win.title("Daily report")
            win.configure(bg=BG)
            win.transient(self.root)
            text = tk.Text(win, width=42, height=20, bg="#262636", fg=FG,
                           relief="flat", padx=8, pady=8)
            text.pack(padx=10, pady=10)
            report = format_report(self.engine.log.focus_sessions_by_day())
            text.insert("1.0", report)
            text.config(state="disabled")
            self._button(win, "Close", win.destroy).pack(pady=(0, 10))


def main() -> None:
    if tk is None:
        raise SystemExit(
            "Tkinter is required (Debian/Ubuntu: sudo apt install python3-tk)."
        )
    root = tk.Tk()
    # Closing the window destroys root and ends mainloop: the app fully quits
    # (no tray, no background process — spec §2.6).
    engine = PomodoroEngine(
        notifier=lambda: play_notification_sound(bell=root.bell))
    PomodoroApp(root, engine)
    root.mainloop()


if __name__ == "__main__":
    main()
