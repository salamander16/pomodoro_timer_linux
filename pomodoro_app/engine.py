"""Pomodoro timer state machine and close-time persistence."""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from .formatting import format_display
from .models import Period, SessionEntry, Settings
from .storage import SessionLog, save_settings


@dataclass(frozen=True)
class Transition:
    """Outcome of a period change, handed from the engine to the view.

    ``entry`` is ``None`` when the period was skipped rather than completed.
    """

    finished_period: str
    next_period: str
    entry: Optional[SessionEntry]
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
        """Countdown text for the view.

        A paused session always shows its remaining time, even when the
        hide preference is on; the preference applies again once the
        countdown resumes (or before a session has started).
        """
        paused = not self.running and self.is_session_active()
        return format_display(self.remaining_seconds, hide and not paused)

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

    def skip(self) -> Transition:
        """Skip the current focus session or break without completing it.

        Elapsed focus time is saved like window close, using whole minutes,
        so it remains visible in reports without counting as a completed
        Pomodoro. Skipped breaks and unstarted focus sessions are not logged,
        and no completion sound is played. The next period follows the same
        auto-start settings as a naturally completed period.
        """
        if self.running:
            # Account for elapsed time before saving and clearing the current
            # period, so the partial entry includes time since the last tick.
            self.pause()
        # Reuse the close-time persistence rules for an unfinished focus
        # session. This is a no-op for breaks and sessions with no elapsed time.
        self._save_partial_focus_on_close()
        finished = self.period
        next_period = self._next_period(finished, count_focus=False)
        auto_start = self.settings.auto_start_for(next_period)

        self.period = next_period
        self._remaining = float(self.settings.duration_seconds(next_period))
        self._session_start_wall = None
        self._session_initial_remaining = None
        self._pause_wall = None
        self.running = False
        self._last_mono = self._mono()
        if auto_start:
            self.start()

        return Transition(
            finished,
            next_period,
            None,
            auto_start,
            f"Skipped to {Period.display_name(next_period)}",
        )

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

    def _next_period(self, finished: str, count_focus: bool = True) -> str:
        if finished == Period.FOCUS:
            if count_focus:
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
