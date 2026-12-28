#!/usr/bin/env python3
"""Compatibility imports and launcher for the Pomodoro timer.

The implementation lives in pomodoro_app; this module preserves the public
compatibility imports and the `python3 pomodoro.py` entry point.
"""
from __future__ import annotations

from pomodoro_app.engine import PomodoroEngine, Transition
from pomodoro_app.formatting import (
    HIDDEN_TIME_TEXT,
    format_clock,
    format_display,
)
from pomodoro_app.models import Period, ReportData, SessionEntry, Settings
from pomodoro_app.reports import (
    ReportPreset,
    compute_report,
    format_report,
    gaussian_smooth_circular,
    linear_trend,
    linear_trend_points,
    preset_date_range,
    split_entry_minutes_by_hour,
)
from pomodoro_app.sound import SOUND_CANDIDATES, play_notification_sound
from pomodoro_app.storage import (
    SessionLog,
    default_log_path,
    default_settings_path,
    load_settings,
    save_settings,
)
from pomodoro_app.gui import GTK_AVAILABLE, Gdk, GLib, Gtk, Pango, cairo
from pomodoro_app.gui.style import CSS_TEMPLATE
from pomodoro_app.launcher import main


if GTK_AVAILABLE:
    from pomodoro_app.gui import PomodoroApp, PomodoroWindow, ReportWindow
    from pomodoro_app.gui.charts import (
        CHART_BAR,
        CHART_GRID,
        CHART_MUTED,
        CHART_TREND,
        COUNTDOWN_SCALE,
    )


if __name__ == "__main__":
    main()
