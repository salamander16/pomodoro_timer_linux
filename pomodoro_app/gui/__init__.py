"""Optional GTK GUI; safe to import when GTK is unavailable."""
from __future__ import annotations

from .gtk import GTK_AVAILABLE, Gdk, GLib, Gtk, Pango, cairo


if GTK_AVAILABLE:
    from .app import PomodoroApp
    from .main_window import PomodoroWindow
    from .report_window import ReportWindow
