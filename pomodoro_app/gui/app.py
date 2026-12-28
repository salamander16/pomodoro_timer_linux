"""GTK application shell and desktop bell."""
from __future__ import annotations

from typing import Optional

from .gtk import GTK_AVAILABLE, Gdk, Gtk
from .. import APPLICATION_ICON, APPLICATION_ID
from ..engine import PomodoroEngine


if GTK_AVAILABLE:
    from .main_window import PomodoroWindow

    class PomodoroApp(Gtk.Application):
        """Application shell; owns the single PomodoroWindow."""

        def __init__(self, engine: PomodoroEngine) -> None:
            super().__init__(application_id=APPLICATION_ID)
            Gtk.Window.set_default_icon_name(APPLICATION_ICON)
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
