"""GTK report window."""
from __future__ import annotations

import math
from datetime import datetime
from typing import List, Optional, Tuple

from .gtk import GTK_AVAILABLE, Gtk
from ..engine import PomodoroEngine
from ..models import ReportData
from ..reports import (
    ReportPreset,
    compute_report,
    gaussian_smooth_circular,
    linear_trend_points,
)


if GTK_AVAILABLE:
    from .charts import _draw_bar_chart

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
