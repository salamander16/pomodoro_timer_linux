"""Countdown and cairo bar-chart rendering helpers."""
from __future__ import annotations

import math
from typing import List, Optional, Tuple

from .gtk import GTK_AVAILABLE, cairo


if GTK_AVAILABLE:
    COUNTDOWN_SCALE = 0.75

    def _countdown_font_px(width: int, height: int) -> int:
        """Countdown font size in pixels for a cell of width x height.

        Fits with a safety margin: line height ~1.2x the font size and
        monospace "MM:SS" ~3x wide, so the divisors keep the digits inside
        the cell at any window size. The result (and its clamps) is scaled
        by COUNTDOWN_SCALE.
        """
        fit = min(height / 1.3, width / 3.6) * COUNTDOWN_SCALE
        return max(round(28 * COUNTDOWN_SCALE),
                   min(round(120 * COUNTDOWN_SCALE), int(fit)))

    CHART_MUTED = (0.604, 0.604, 0.690)   # #9a9ab0 labels

    CHART_GRID = (0.20, 0.20, 0.29)       # subtle grid lines

    CHART_BAR = (0.302, 0.639, 1.0)       # focus blue #4da3ff

    CHART_TREND = (0.94, 0.71, 0.30)      # amber trend line

    def _nice_axis(max_value: float) -> Tuple[float, float]:
        """(axis max, tick step) with ~4-5 ticks, using 1/2/5 × 10^n steps."""
        if max_value <= 0:
            return 1.0, 0.25
        raw_step = max_value / 4.0
        magnitude = 10 ** math.floor(math.log10(raw_step))
        step = magnitude
        for mult in (1, 2, 5, 10):
            step = mult * magnitude
            if step >= raw_step:
                break
        return math.ceil(max_value / step) * step, step

    def _draw_bar_chart(cr, width: int, height: int, values: List[float],
                        labels: List[str], label_stride: int,
                        empty_message: str,
                        trend: Optional[List[Tuple[float, float]]] = None
                        ) -> None:
        """Draw one report bar chart (spec §5): y grid lines with value
        ticks, one bar per value, x labels thinned by label_stride, and an
        optional trend line through (x, y) index-space points (x maps onto
        bar centers). When all values are zero the empty message is shown
        centered instead."""
        left, right, top, bottom = 40, 6, 6, 22
        plot_w = width - left - right
        plot_h = height - top - bottom
        if plot_w <= 10 or plot_h <= 10:
            return
        cr.select_font_face("sans-serif", cairo.FONT_SLANT_NORMAL,
                            cairo.FONT_WEIGHT_NORMAL)
        if not values or max(values) <= 0:
            cr.set_font_size(11)
            cr.set_source_rgb(*CHART_MUTED)
            xb, yb, tw, th, _xa, _ya = cr.text_extents(empty_message)
            cr.move_to((width - tw) / 2 - xb, (height - th) / 2 - yb)
            cr.show_text(empty_message)
            return
        scale_max = max(values)
        if trend:
            # A linear trend can predict beyond the largest bar at the
            # edges; scale the axis so the line stays visible.
            scale_max = max(scale_max, max(y for _x, y in trend))
        axis_max, step = _nice_axis(scale_max)
        # Grid lines + y-axis value labels (the value=0 line is the x axis).
        cr.set_font_size(9)
        cr.set_line_width(1.0)
        value = 0.0
        while value <= axis_max + 1e-9:
            y = top + plot_h - (value / axis_max) * plot_h
            cr.set_source_rgb(*CHART_GRID)
            cr.move_to(left, y)
            cr.line_to(left + plot_w, y)
            cr.stroke()
            cr.set_source_rgb(*CHART_MUTED)
            xb, yb, tw, th, _xa, _ya = cr.text_extents(f"{value:g}")
            cr.move_to(left - 4 - tw - xb, y - th / 2 - yb)
            cr.show_text(f"{value:g}")
            value += step
        # Bars (all rectangles in one path, filled once).
        count = len(values)
        slot = plot_w / count
        bar_w = max(1.0, slot * 0.8)
        cr.set_source_rgb(*CHART_BAR)
        for index, value in enumerate(values):
            if value <= 0:
                continue
            bar_h = (value / axis_max) * plot_h
            x = left + index * slot + (slot - bar_w) / 2
            cr.rectangle(x, top + plot_h - bar_h, bar_w, bar_h)
        cr.fill()
        # Trend line overlay: polyline through the index-space points,
        # clipped to the plot area (a linear trend can dip below zero or
        # above the axis max at the edges).
        if trend:
            cr.save()
            cr.rectangle(left, top, plot_w, plot_h)
            cr.clip()
            cr.set_source_rgb(*CHART_TREND)
            cr.set_line_width(2.0)
            for index, (x, y) in enumerate(trend):
                px = left + (x + 0.5) * slot
                py = top + plot_h - (y / axis_max) * plot_h
                if index == 0:
                    cr.move_to(px, py)
                else:
                    cr.line_to(px, py)
            cr.stroke()
            cr.restore()
        # X labels, thinned out so they never overlap.
        cr.set_source_rgb(*CHART_MUTED)
        cr.set_font_size(9)
        for index in range(0, count, label_stride):
            xb, yb, tw, th, _xa, _ya = cr.text_extents(labels[index])
            center = left + index * slot + slot / 2
            cr.move_to(center - tw / 2 - xb, top + plot_h + 14)
            cr.show_text(labels[index])
        if trend:
            # Legend: short line sample + "trend" at the top-right corner.
            cr.set_source_rgb(*CHART_TREND)
            cr.set_line_width(2.0)
            lx = left + plot_w - 52
            ly = top + 10
            cr.move_to(lx, ly)
            cr.line_to(lx + 14, ly)
            cr.stroke()
            cr.set_font_size(9)
            cr.move_to(lx + 18, ly + 3)
            cr.show_text("trend")
