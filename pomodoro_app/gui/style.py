"""Shared GTK CSS and scaling support."""
from __future__ import annotations

from .gtk import GTK_AVAILABLE, Gdk, Gtk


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
