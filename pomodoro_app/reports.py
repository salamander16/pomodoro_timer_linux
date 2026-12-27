"""Pure report formatting, statistics, and trend calculations."""
from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from .models import Period, ReportData, SessionEntry


class ReportPreset:
    """Time windows the report view can review (spec §5)."""

    TODAY = "today"
    LAST_7_DAYS = "last_7_days"
    LAST_30_DAYS = "last_30_days"
    ALL_TIME = "all_time"

    ALL = (TODAY, LAST_7_DAYS, LAST_30_DAYS, ALL_TIME)

    DISPLAY_NAMES = {
        TODAY: "Today",
        LAST_7_DAYS: "Last 7 days",
        LAST_30_DAYS: "Last 30 days",
        ALL_TIME: "All time",
    }

    @classmethod
    def display_name(cls, preset: str) -> str:
        return cls.DISPLAY_NAMES[preset]

    @classmethod
    def check(cls, preset: str) -> None:
        if preset not in cls.ALL:
            raise ValueError(f"unknown report preset: {preset!r}")


def _parse_date(text: str) -> Optional[date]:
    """'YYYY-MM-DD' -> date; None when unparseable."""
    try:
        return date.fromisoformat(str(text))
    except ValueError:
        return None


def _parse_time(text: str) -> Optional[int]:
    """'HH:MM:SS' -> seconds since midnight; None when unparseable."""
    try:
        parts = str(text).split(":")
        if len(parts) != 3:
            return None
        hours, minutes, seconds = (int(part) for part in parts)
    except ValueError:
        return None
    if not (0 <= hours <= 23 and 0 <= minutes <= 59 and 0 <= seconds <= 59):
        return None
    return hours * 3600 + minutes * 60 + seconds


def split_entry_minutes_by_hour(entry: SessionEntry) -> Dict[int, float]:
    """Distribute an entry's `minutes` over hour-of-day buckets (0–23).

    The distribution is proportional to how much of the entry's [start, end]
    wall-clock interval overlaps each hour bucket, so the buckets always sum
    to `minutes` (the focused time — wall time between start and end can be
    longer when a session was paused). A session crossing midnight wraps
    past hour 23 into hour 0. Degenerate or unparseable entries attribute
    everything to the start hour, or nothing when the start is unparseable.
    """
    start = _parse_time(entry.start)
    if start is None:
        return {}
    end = _parse_time(entry.end)
    if end is None or end == start:
        return {start // 3600: float(entry.minutes)}
    if end < start:
        end += 24 * 3600  # crossed midnight
    total = end - start
    result: Dict[int, float] = {}
    first_bucket = start // 3600
    last_bucket = (end - 1) // 3600  # an exact end boundary adds nothing
    for bucket in range(first_bucket, last_bucket + 1):
        overlap = min(end, (bucket + 1) * 3600) - max(start, bucket * 3600)
        if overlap > 0:
            hour = bucket % 24
            result[hour] = (result.get(hour, 0.0)
                            + entry.minutes * overlap / total)
    return result


def preset_date_range(
    preset: str, today: date, dates: List[date]
) -> Tuple[date, date]:
    """Inclusive (start, end) dates of a report preset.

    ALL_TIME spans the earliest to the latest logged day (today when there
    is nothing logged yet); the fixed presets end at `today`.
    """
    ReportPreset.check(preset)
    if preset == ReportPreset.TODAY:
        return today, today
    if preset == ReportPreset.LAST_7_DAYS:
        return today - timedelta(days=6), today
    if preset == ReportPreset.LAST_30_DAYS:
        return today - timedelta(days=29), today
    if dates:
        return min(dates), max(dates)
    return today, today


def compute_report(
    entries: List[SessionEntry], preset: str, today: date
) -> ReportData:
    """Focus-only report statistics for a time window (spec §5).

    Breaks are ignored (spec §2.5). Per-hour values distribute each
    session's minutes over the hour buckets its start/end times overlap
    (see split_entry_minutes_by_hour) and average per day over the whole
    window — days without sessions count as zero. Per-day values sum the
    `minutes` field per calendar day and convert the totals to hours;
    every day in the window appears, with 0.0 when nothing was logged.
    Entries with unparseable dates are skipped.
    """
    ReportPreset.check(preset)
    dated: List[Tuple[date, SessionEntry]] = []
    for entry in entries:
        if entry.period != Period.FOCUS:
            continue
        day = _parse_date(entry.date)
        if day is not None:
            dated.append((day, entry))
    start, end = preset_date_range(preset, today, [day for day, _ in dated])
    days = (end - start).days + 1

    totals_by_day: Dict[date, float] = {}
    hour_totals = [0.0] * 24
    for day, entry in dated:
        if not start <= day <= end:
            continue
        totals_by_day[day] = totals_by_day.get(day, 0.0) + entry.minutes
        for hour, minutes in split_entry_minutes_by_hour(entry).items():
            hour_totals[hour] += minutes

    per_day_hours = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        minutes = totals_by_day.get(day, 0.0)
        per_day_hours.append((day.isoformat(), minutes / 60.0))
    return ReportData(
        preset=preset,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
        days=days,
        per_hour_avg=[total / days for total in hour_totals],
        per_day_hours=per_day_hours,
        total_minutes=sum(totals_by_day.values()),
    )


def linear_trend(values: List[float]) -> Tuple[float, float]:
    """Least-squares linear trend (slope, intercept) over indices 0..n-1.

    Used for the per-day report chart (spec §5): a straight trend line
    shows the direction of focus time across the window. Degenerate inputs
    (fewer than two points) yield a horizontal line at the only/mean value.
    """
    n = len(values)
    if n == 0:
        return 0.0, 0.0
    if n == 1:
        return 0.0, float(values[0])
    sum_x = n * (n - 1) / 2.0
    sum_y = float(sum(values))
    sum_xy = float(sum(i * v for i, v in enumerate(values)))
    sum_xx = n * (n - 1) * (2 * n - 1) / 6.0
    denom = n * sum_xx - sum_x * sum_x
    if denom == 0:
        return 0.0, sum_y / n
    slope = (n * sum_xy - sum_x * sum_y) / denom
    intercept = (sum_y - slope * sum_x) / n
    return slope, intercept


def linear_trend_points(values: List[float]) -> List[Tuple[float, float]]:
    """Endpoints of the trend line in index space, spanning half a bin
    beyond the first/last index so the drawn line covers the full chart
    width (bar centers sit at integer indices)."""
    n = len(values)
    if n == 0:
        return []
    slope, intercept = linear_trend(values)
    return [(-0.5, intercept - 0.5 * slope),
            (n - 0.5, intercept + (n - 0.5) * slope)]


def gaussian_smooth_circular(
    values: List[float], sigma: float, samples_per_point: int = 4
) -> List[Tuple[float, float]]:
    """Smooth a cyclic series (hours of day) with a Gaussian kernel.

    The kernel distance wraps around the ends (hour 23 is adjacent to
    hour 0), which a straight trend line cannot express. Returns (x, y)
    samples in index space from -0.5 to n - 0.5 — half a bin beyond each
    end — so the drawn curve spans the full chart width and closes
    smoothly at the wraparound point. `sigma` is the kernel width in
    index units (hours for the per-hour chart).
    """
    if sigma <= 0:
        raise ValueError(f"sigma must be positive, got {sigma!r}")
    n = len(values)
    if n == 0:
        return []
    points = []
    for s in range(n * samples_per_point + 1):
        x = -0.5 + s / samples_per_point
        weighted = 0.0
        weight_sum = 0.0
        for i, value in enumerate(values):
            distance = abs(x - i)
            distance = min(distance, n - distance)  # wraparound
            weight = math.exp(-0.5 * (distance / sigma) ** 2)
            weighted += weight * value
            weight_sum += weight
        points.append((x, weighted / weight_sum if weight_sum else 0.0))
    return points


def format_report(by_day: Dict[str, List[SessionEntry]]) -> str:
    """Plain-text daily report: per day the focus session count and each
    session's start/end time, most recent day first (spec §2.5)."""
    if not by_day:
        return "No focus sessions logged yet."
    lines = []
    for day in sorted(by_day, reverse=True):
        sessions = by_day[day]
        plural = "s" if len(sessions) != 1 else ""
        lines.append(f"{day} - {len(sessions)} focus session{plural}")
        for entry in sessions:
            lines.append(f"  {entry.start} - {entry.end} ({entry.minutes} min)")
    return "\n".join(lines)
