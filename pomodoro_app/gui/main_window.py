"""Main Pomodoro GTK window."""
from __future__ import annotations

from typing import Optional

from .gtk import GTK_AVAILABLE, Gdk, GLib, Gtk, Pango, cairo
from ..engine import PomodoroEngine, Transition
from ..models import Period, Settings


if GTK_AVAILABLE:
    from .charts import _countdown_font_px
    from .report_window import ReportWindow
    from .style import _install_css

    class PomodoroWindow(Gtk.ApplicationWindow):
        """Thin GTK view of a PomodoroEngine.

        Frameless compact widget: top bar (period dot + name, hide-time
        toggle, close "x"), countdown whose font scales with the window,
        message line, bottom row (centered Start/Pause, adjacent skip icon,
        and resize grip).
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
            self._hide_focus = False      # view state: hide countdown in focus
            self._hide_break = False      # view state: hide countdown in breaks
            # View state: force the focus countdown visible after a break
            # until the focus session starts running (auto-start off).
            self._force_show_focus = False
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

            # Bottom row: the outer CenterBox keeps Start/Pause centered.
            # The expanding end row puts skip at its start (next to
            # Start/Pause), while a spacer pushes the grip to the far right.
            # Skip therefore does not contribute to the centered widget's
            # width.
            bottom = Gtk.CenterBox()
            bottom.set_hexpand(True)
            self.skip_button = self._flat_button("⏭", self._on_skip,
                                                 scale=True)
            self.skip_button.add_css_class("big")
            self.skip_button.set_tooltip_text("Skip focus session or break")
            self.skip_button.set_halign(Gtk.Align.START)
            self.skip_button.set_margin_start(4)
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
            end_controls = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            end_controls.set_hexpand(True)
            end_controls.append(self.skip_button)
            end_spacer = Gtk.Label()
            end_spacer.set_hexpand(True)
            end_controls.append(end_spacer)
            end_controls.append(self.grip)
            bottom.set_center_widget(self.toggle_button)
            bottom.set_end_widget(end_controls)

            for w in (top, self.countdown, self.dots_box,
                      self.message, bottom):
                self.main_box.append(w)
            self._content.set_child(self.main_box)
            self.set_child(self._content)

        # -- event forwarding (no logic) -----------------------------------

        def _on_toggle(self, _button) -> None:
            self.engine.toggle()
            self._render()

        def _on_skip(self, _button) -> None:
            transition = self.engine.skip()
            self._on_transition(transition)
            self._show_message(transition.message)
            self._render()

        @property
        def _hide(self) -> bool:
            """Hide state for the current period type (focus vs break)."""
            if Period.is_break(self.engine.period):
                return self._hide_break
            return self._hide_focus

        def _on_hide_toggle(self, _button) -> None:
            # An explicit toggle overrides any post-break force-show.
            self._force_show_focus = False
            if Period.is_break(self.engine.period):
                self._hide_break = not self._hide_break
            else:
                self._hide_focus = not self._hide_focus
            self._render()

        def _on_transition(self, transition: Transition) -> None:
            """Apply hide-state rules when the period changes.

            A break always starts with the time revealed. When a break
            ends, a hidden break timer carries over to the focus timer;
            a revealed one leaves the focus hide setting untouched.
            After a break the focus time stays visible until the session
            starts running — but only when auto-start is off; with
            auto-start the session begins immediately and the hide
            setting applies at once.
            """
            if Period.is_break(transition.next_period):
                self._hide_break = False
                self._force_show_focus = False
            elif Period.is_break(transition.finished_period):
                if self._hide_break:
                    self._hide_focus = True
                self._force_show_focus = not transition.auto_start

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
                self._on_transition(transition)
                self._show_message(transition.message)
            self._render()
            return True  # keep the GLib timeout running

        def _render(self) -> None:
            period = self.engine.period
            # The post-break force-show ends as soon as the focus session
            # is running; from then on the hide setting applies again.
            if self.engine.running:
                self._force_show_focus = False
            force_show = (self._force_show_focus
                          and not Period.is_break(period))
            effective_hide = self._hide and not force_show
            period_class = "period-" + period
            self.dot.set_css_classes(["dot", period_class])
            self.status.set_css_classes(["status", period_class])
            self.status.set_text(Period.display_name(period).upper())
            self._countdown_text = self.engine.display_time(
                hide=effective_hide)
            self.countdown.queue_draw()
            self.toggle_button.set_label(
                "Pause" if self.engine.running else "Start")
            self.hide_button.set_label(
                "Show time" if effective_hide else "Hide time")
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
            current cell (recomputed every frame, so it always fits).

            The origin derives from the text's advance width and from a
            fixed reference ink box ("0"), never from the shown text's own
            ink extents: digit glyphs differ slightly in ink width,
            height and bearing ("1" vs "8"), so ink-based centering
            nudged the digits by up to a few pixels on every digit
            change. The advance width is identical for every fixed-width
            "MM:SS" string, so the origin now depends only on the cell
            size — the digits stay perfectly still while counting and
            only move when the window shape changes. (The hidden "--:--"
            keeps the same origin too; its shorter dashes simply sit a
            little lower than centered digits.)"""
            text = self._countdown_text
            if not text:
                return
            cr.select_font_face("monospace", cairo.FONT_SLANT_NORMAL,
                                cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(_countdown_font_px(width, height))
            _xb, _yb, _tw, _th, x_advance, _ya = cr.text_extents(text)
            _rxb, ref_yb, _rw, ref_h, _rxa, _rya = cr.text_extents("0")
            cr.set_source_rgb(0.902, 0.902, 0.902)  # FG #e6e6e6
            cr.move_to((width - x_advance) / 2,
                       (height - ref_h) / 2 - ref_yb)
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
