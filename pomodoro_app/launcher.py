"""Application launcher with a headless-safe GTK check."""
from __future__ import annotations

from .engine import PomodoroEngine
from .gui.gtk import GTK_AVAILABLE
from .sound import play_notification_sound
from .storage import default_settings_path, load_settings


if GTK_AVAILABLE:
    from .gui.app import PomodoroApp, _gtk_bell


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
