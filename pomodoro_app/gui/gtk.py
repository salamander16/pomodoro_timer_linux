"""Single guarded import point for optional GTK 4 dependencies."""
from __future__ import annotations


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
