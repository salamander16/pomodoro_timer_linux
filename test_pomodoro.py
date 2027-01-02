#!/usr/bin/env python3
"""Unit tests for the pomodoro.py logic core.

Covers everything except the GTK 4 GUI (spec: tests exclude the GUI):
settings, session log, report formatting, report statistics (spec §5),
the timer engine (countdown, pause/resume, period cycle, auto-start,
end-of-period workflow) and the sound fallback chain. Runs with stdlib
unittest or pytest:

    python3 -m unittest test_pomodoro -v
    pytest test_pomodoro.py
"""

import json
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pomodoro import (
    HIDDEN_TIME_TEXT,
    Period,
    PomodoroEngine,
    ReportPreset,
    SessionEntry,
    SessionLog,
    Settings,
    SOUND_CANDIDATES,
    compute_report,
    default_log_path,
    default_settings_path,
    format_clock,
    format_display,
    format_report,
    gaussian_smooth_circular,
    linear_trend,
    linear_trend_points,
    load_settings,
    play_notification_sound,
    preset_date_range,
    save_settings,
    split_entry_minutes_by_hour,
)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class FakeMono:
    """Deterministic monotonic clock."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeWall:
    """Deterministic wall clock producing datetimes."""

    def __init__(self, start=datetime(2025, 1, 6, 9, 0, 0)):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class EngineTestCase(unittest.TestCase):
    """Base class wiring an engine to fake clocks, a temp log and a spy notifier."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = SessionLog(Path(self.tmp.name) / "sessions.json")
        self.mono = FakeMono()
        self.wall = FakeWall()
        self.notifier_calls = []

        def notifier():
            self.notifier_calls.append(True)

        self.notifier = notifier

    def make_engine(self, settings=None, notifier=True):
        return PomodoroEngine(
            settings=settings,
            log=self.log,
            notifier=self.notifier if notifier else None,
            mono=self.mono,
            wall=self.wall,
        )

    def run_to_completion(self, engine):
        """Run the current period to its end; return the Transition."""
        if not engine.running:
            engine.start()
        duration = engine.remaining_seconds
        self.mono.advance(duration + 1)
        self.wall.advance(duration + 1)
        transition = engine.tick()
        self.assertIsNotNone(transition, "period should have completed")
        return transition


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

class TestSettings(unittest.TestCase):
    def test_defaults_match_spec(self):
        s = Settings()
        self.assertEqual(s.focus_minutes, 25)
        self.assertEqual(s.short_break_minutes, 5)
        self.assertEqual(s.long_break_minutes, 15)
        self.assertEqual(s.sessions_before_long_break, 4)
        self.assertTrue(s.auto_start_breaks)   # default on
        self.assertFalse(s.auto_start_focus)   # default off

    def test_minutes_and_duration_for_each_period(self):
        s = Settings(focus_minutes=30, short_break_minutes=7, long_break_minutes=20)
        self.assertEqual(s.minutes_for(Period.FOCUS), 30)
        self.assertEqual(s.minutes_for(Period.SHORT_BREAK), 7)
        self.assertEqual(s.minutes_for(Period.LONG_BREAK), 20)
        self.assertEqual(s.duration_seconds(Period.FOCUS), 1800)
        self.assertEqual(s.duration_seconds(Period.SHORT_BREAK), 420)
        self.assertEqual(s.duration_seconds(Period.LONG_BREAK), 1200)

    def test_unknown_period_rejected(self):
        with self.assertRaises(ValueError):
            Settings().minutes_for("nap")
        with self.assertRaises(ValueError):
            Settings().auto_start_for("nap")

    def test_auto_start_for_breaks_and_focus(self):
        s = Settings(auto_start_breaks=True, auto_start_focus=False)
        self.assertTrue(s.auto_start_for(Period.SHORT_BREAK))
        self.assertTrue(s.auto_start_for(Period.LONG_BREAK))
        self.assertFalse(s.auto_start_for(Period.FOCUS))
        s2 = Settings(auto_start_breaks=False, auto_start_focus=True)
        self.assertFalse(s2.auto_start_for(Period.SHORT_BREAK))
        self.assertTrue(s2.auto_start_for(Period.FOCUS))

    def test_validate_accepts_defaults(self):
        Settings().validate()  # must not raise

    def test_validate_rejects_bad_durations(self):
        for bad in (0, -5, 2.5, "25", True):
            with self.assertRaises(ValueError, msg=f"focus_minutes={bad!r}"):
                Settings(focus_minutes=bad).validate()
            with self.assertRaises(ValueError, msg=f"short_break_minutes={bad!r}"):
                Settings(short_break_minutes=bad).validate()
            with self.assertRaises(ValueError, msg=f"long_break_minutes={bad!r}"):
                Settings(long_break_minutes=bad).validate()

    def test_validate_rejects_bad_sessions_before_long_break(self):
        for bad in (0, -1, 1.5, "4", False):
            with self.assertRaises(ValueError, msg=f"n={bad!r}"):
                Settings(sessions_before_long_break=bad).validate()


# ---------------------------------------------------------------------------
# Period helpers
# ---------------------------------------------------------------------------

class TestPeriod(unittest.TestCase):
    def test_display_names_and_colors(self):
        self.assertEqual(Period.display_name(Period.FOCUS), "Focus")
        self.assertEqual(Period.display_name(Period.SHORT_BREAK), "Short Break")
        self.assertEqual(Period.display_name(Period.LONG_BREAK), "Long Break")
        # spec §3: Focus blue, Short Break green, Long Break purple
        self.assertEqual(Period.color(Period.FOCUS), "#4da3ff")
        self.assertEqual(Period.color(Period.SHORT_BREAK), "#4cd97b")
        self.assertEqual(Period.color(Period.LONG_BREAK), "#c792ea")

    def test_is_break(self):
        self.assertFalse(Period.is_break(Period.FOCUS))
        self.assertTrue(Period.is_break(Period.SHORT_BREAK))
        self.assertTrue(Period.is_break(Period.LONG_BREAK))

    def test_check_rejects_unknown(self):
        with self.assertRaises(ValueError):
            Period.check("brunch")


# ---------------------------------------------------------------------------
# Clock formatting
# ---------------------------------------------------------------------------

class TestFormatClock(unittest.TestCase):
    def test_basic_formatting(self):
        self.assertEqual(format_clock(25 * 60), "25:00")
        self.assertEqual(format_clock(0), "00:00")
        self.assertEqual(format_clock(59), "00:59")
        self.assertEqual(format_clock(60), "01:00")
        self.assertEqual(format_clock(61), "01:01")
        self.assertEqual(format_clock(5 * 60), "05:00")

    def test_rounds_up(self):
        # a fresh session shows its full duration until a second has elapsed
        self.assertEqual(format_clock(1499.2), "25:00")
        self.assertEqual(format_clock(0.1), "00:01")

    def test_negative_clamped_to_zero(self):
        self.assertEqual(format_clock(-3), "00:00")

    def test_format_display_hide(self):
        self.assertEqual(format_display(1500, hide=True), HIDDEN_TIME_TEXT)
        self.assertEqual(HIDDEN_TIME_TEXT, "--:--")
        self.assertEqual(format_display(1500, hide=False), "25:00")


# ---------------------------------------------------------------------------
# Log path
# ---------------------------------------------------------------------------

class TestDefaultLogPath(unittest.TestCase):
    def test_xdg_data_home_respected(self):
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "/tmp/xdg-data"}):
            self.assertEqual(
                default_log_path(),
                Path("/tmp/xdg-data/pomodoro/sessions.json"),
            )

    def test_falls_back_to_local_share(self):
        env = {k: v for k, v in os.environ.items() if k != "XDG_DATA_HOME"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.dict(os.environ, {"HOME": "/home/testuser"}):
                self.assertEqual(
                    default_log_path(),
                    Path("/home/testuser/.local/share/pomodoro/sessions.json"),
                )


# ---------------------------------------------------------------------------
# SessionEntry
# ---------------------------------------------------------------------------

class TestSessionEntry(unittest.TestCase):
    def test_create_formats_fields(self):
        entry = SessionEntry.create(
            period=Period.FOCUS,
            minutes=25,
            start_dt=datetime(2025, 1, 6, 9, 0, 0),
            end_dt=datetime(2025, 1, 6, 9, 25, 0),
        )
        self.assertEqual(entry.date, "2025-01-06")
        self.assertEqual(entry.start, "09:00:00")
        self.assertEqual(entry.end, "09:25:00")
        self.assertEqual(entry.period, Period.FOCUS)
        self.assertEqual(entry.minutes, 25)

    def test_dict_round_trip_and_keys(self):
        entry = SessionEntry("2025-01-06", "09:00:00", "09:25:00",
                             Period.FOCUS, 25)
        data = entry.to_dict()
        self.assertEqual(
            set(data.keys()), {"date", "start", "end", "period", "minutes"})
        self.assertEqual(SessionEntry.from_dict(data), entry)

    def test_from_dict_missing_key_raises(self):
        with self.assertRaises(KeyError):
            SessionEntry.from_dict({"date": "2025-01-06"})


# ---------------------------------------------------------------------------
# SessionLog
# ---------------------------------------------------------------------------

class TestSessionLog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "nested" / "sessions.json"
        self.log = SessionLog(self.path)

    def entry(self, period=Period.FOCUS, day="2025-01-06",
              start="09:00:00", end="09:25:00", minutes=25):
        return SessionEntry(day, start, end, period, minutes)

    def test_load_missing_file_returns_empty(self):
        self.assertEqual(self.log.load(), [])

    def test_append_creates_parents_and_round_trips(self):
        self.log.append(self.entry())
        self.assertTrue(self.path.exists())
        loaded = self.log.load()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].period, Period.FOCUS)
        self.assertEqual(loaded[0].minutes, 25)

    def test_append_preserves_existing_entries_in_order(self):
        self.log.append(self.entry(start="09:00:00"))
        self.log.append(self.entry(start="10:00:00"))
        self.log.append(self.entry(period=Period.SHORT_BREAK,
                                   start="09:25:00", end="09:30:00", minutes=5))
        starts = [e.start for e in self.log.load()]
        self.assertEqual(starts, ["09:00:00", "10:00:00", "09:25:00"])

    def test_file_content_is_json_list_of_dicts(self):
        self.log.append(self.entry())
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertIsInstance(data, list)
        self.assertEqual(data[0]["date"], "2025-01-06")
        self.assertEqual(data[0]["period"], "focus")

    def test_corrupt_json_returns_empty(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.log.load(), [])

    def test_non_list_json_returns_empty(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('{"date": "2025-01-06"}', encoding="utf-8")
        self.assertEqual(self.log.load(), [])

    def test_malformed_entries_are_skipped(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        good = self.entry().to_dict()
        self.path.write_text(json.dumps([good, {"date": "x"}, 42, good]),
                             encoding="utf-8")
        self.assertEqual(len(self.log.load()), 2)

    def test_focus_sessions_by_day_excludes_breaks_and_groups(self):
        self.log.append(self.entry(day="2025-01-06", start="09:00:00"))
        self.log.append(self.entry(period=Period.SHORT_BREAK, day="2025-01-06",
                                   start="09:25:00", end="09:30:00", minutes=5))
        self.log.append(self.entry(day="2025-01-06", start="10:00:00"))
        self.log.append(self.entry(period=Period.LONG_BREAK, day="2025-01-05",
                                   start="08:00:00", end="08:15:00", minutes=15))
        self.log.append(self.entry(day="2025-01-05", start="07:00:00"))
        by_day = self.log.focus_sessions_by_day()
        self.assertEqual(sorted(by_day.keys()), ["2025-01-05", "2025-01-06"])
        self.assertEqual(len(by_day["2025-01-06"]), 2)
        self.assertEqual(len(by_day["2025-01-05"]), 1)
        # sessions sorted by start time within a day
        starts = [e.start for e in by_day["2025-01-06"]]
        self.assertEqual(starts, ["09:00:00", "10:00:00"])
        # no breaks anywhere
        for sessions in by_day.values():
            for e in sessions:
                self.assertEqual(e.period, Period.FOCUS)

    def test_custom_path_used_verbatim(self):
        custom = SessionLog(Path(self.tmp.name) / "other.json")
        self.assertEqual(custom.path, Path(self.tmp.name) / "other.json")


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------

class TestFormatReport(unittest.TestCase):
    def test_empty_report(self):
        self.assertEqual(format_report({}), "No focus sessions logged yet.")

    def test_report_lists_count_and_times_per_day(self):
        by_day = {
            "2025-01-05": [SessionEntry("2025-01-05", "08:00:00", "08:25:00",
                                        Period.FOCUS, 25)],
            "2025-01-06": [
                SessionEntry("2025-01-06", "09:00:00", "09:25:00",
                             Period.FOCUS, 25),
                SessionEntry("2025-01-06", "10:00:00", "10:25:00",
                             Period.FOCUS, 25),
            ],
        }
        report = format_report(by_day)
        lines = report.splitlines()
        # most recent day first
        self.assertEqual(lines[0], "2025-01-06 - 2 focus sessions")
        self.assertIn("  09:00:00 - 09:25:00 (25 min)", lines)
        self.assertIn("  10:00:00 - 10:25:00 (25 min)", lines)
        self.assertIn("2025-01-05 - 1 focus session", lines)
        self.assertIn("  08:00:00 - 08:25:00 (25 min)", lines)
        self.assertEqual(len(lines), 5)  # 2 day headers + 3 session lines

    def test_singular_plural(self):
        one = {"2025-01-06": [SessionEntry("2025-01-06", "09:00:00", "09:25:00",
                                           Period.FOCUS, 25)]}
        self.assertIn("1 focus session\n", format_report(one) + "\n")
        self.assertNotIn("sessions", format_report(one).splitlines()[0])


# ---------------------------------------------------------------------------
# Report statistics (spec §5)
# ---------------------------------------------------------------------------

class TestReportPreset(unittest.TestCase):
    def test_display_names(self):
        self.assertEqual(ReportPreset.display_name(ReportPreset.TODAY),
                         "Today")
        self.assertEqual(ReportPreset.display_name(ReportPreset.LAST_7_DAYS),
                         "Last 7 days")
        self.assertEqual(ReportPreset.display_name(ReportPreset.LAST_30_DAYS),
                         "Last 30 days")
        self.assertEqual(ReportPreset.display_name(ReportPreset.ALL_TIME),
                         "All time")

    def test_check_rejects_unknown(self):
        with self.assertRaises(ValueError):
            ReportPreset.check("fortnight")


class TestSplitEntryMinutesByHour(unittest.TestCase):
    def entry(self, start, end, minutes=25):
        return SessionEntry("2025-01-06", start, end, Period.FOCUS, minutes)

    def test_session_within_one_hour(self):
        result = split_entry_minutes_by_hour(self.entry("09:00:00", "09:25:00"))
        self.assertEqual(result, {9: 25.0})

    def test_split_across_two_hours_is_proportional(self):
        # 09:50-10:15: 10 min of wall time in hour 9, 15 min in hour 10
        result = split_entry_minutes_by_hour(self.entry("09:50:00", "10:15:00"))
        self.assertAlmostEqual(result[9], 10.0)
        self.assertAlmostEqual(result[10], 15.0)
        self.assertAlmostEqual(sum(result.values()), 25.0)

    def test_minutes_field_distributed_not_wall_time(self):
        # paused session: 60 min wall time (09:30-10:30) but 30 focused min
        result = split_entry_minutes_by_hour(
            self.entry("09:30:00", "10:30:00", minutes=30))
        self.assertAlmostEqual(result[9], 15.0)
        self.assertAlmostEqual(result[10], 15.0)
        self.assertAlmostEqual(sum(result.values()), 30.0)

    def test_cross_midnight_wraps_to_hour_zero(self):
        result = split_entry_minutes_by_hour(
            self.entry("23:50:00", "00:10:00", minutes=20))
        self.assertAlmostEqual(result[23], 10.0)
        self.assertAlmostEqual(result[0], 10.0)

    def test_exact_hour_boundary_adds_nothing_to_next_hour(self):
        result = split_entry_minutes_by_hour(
            self.entry("09:00:00", "10:00:00", minutes=60))
        self.assertEqual(result, {9: 60.0})

    def test_zero_length_session_attributes_all_to_start_hour(self):
        result = split_entry_minutes_by_hour(self.entry("09:00:00", "09:00:00"))
        self.assertEqual(result, {9: 25.0})

    def test_unparseable_start_yields_nothing(self):
        self.assertEqual(
            split_entry_minutes_by_hour(self.entry("bad", "09:25:00")), {})
        self.assertEqual(
            split_entry_minutes_by_hour(self.entry("25:00:00", "09:25:00")),
            {})

    def test_unparseable_end_attributes_all_to_start_hour(self):
        result = split_entry_minutes_by_hour(self.entry("09:00:00", "bad"))
        self.assertEqual(result, {9: 25.0})


class TestPresetDateRange(unittest.TestCase):
    def test_today(self):
        today = date(2025, 1, 10)
        self.assertEqual(preset_date_range(ReportPreset.TODAY, today, []),
                         (today, today))

    def test_last_7_days(self):
        today = date(2025, 1, 10)
        self.assertEqual(
            preset_date_range(ReportPreset.LAST_7_DAYS, today, []),
            (date(2025, 1, 4), today))

    def test_last_30_days(self):
        today = date(2025, 1, 30)
        self.assertEqual(
            preset_date_range(ReportPreset.LAST_30_DAYS, today, []),
            (date(2025, 1, 1), today))

    def test_all_time_spans_earliest_to_latest_logged_day(self):
        dates = [date(2025, 1, 6), date(2025, 1, 20), date(2025, 1, 10)]
        self.assertEqual(
            preset_date_range(ReportPreset.ALL_TIME, date(2025, 2, 1), dates),
            (date(2025, 1, 6), date(2025, 1, 20)))

    def test_all_time_without_entries_is_today(self):
        today = date(2025, 1, 10)
        self.assertEqual(
            preset_date_range(ReportPreset.ALL_TIME, today, []),
            (today, today))

    def test_unknown_preset_rejected(self):
        with self.assertRaises(ValueError):
            preset_date_range("fortnight", date(2025, 1, 10), [])


class TestComputeReport(unittest.TestCase):
    def entry(self, day, start, end, minutes=25, period=Period.FOCUS):
        return SessionEntry(day, start, end, period, minutes)

    def test_focus_only_breaks_excluded(self):
        entries = [
            self.entry("2025-01-06", "09:00:00", "09:25:00"),
            self.entry("2025-01-06", "09:25:00", "09:30:00", minutes=5,
                       period=Period.SHORT_BREAK),
        ]
        data = compute_report(entries, ReportPreset.ALL_TIME,
                              date(2025, 1, 6))
        self.assertEqual(data.total_minutes, 25.0)
        self.assertEqual(data.per_day_hours[0][0], "2025-01-06")
        self.assertAlmostEqual(data.per_day_hours[0][1], 25.0 / 60.0)

    def test_per_day_converts_minutes_to_hours(self):
        entries = [
            self.entry("2025-01-06", "09:00:00", "10:00:00",
                       minutes=60),
            self.entry("2025-01-06", "10:00:00", "10:30:00",
                       minutes=30),
        ]
        data = compute_report(entries, ReportPreset.ALL_TIME,
                              date(2025, 1, 6))
        self.assertEqual(data.total_minutes, 90.0)
        self.assertEqual(data.per_day_hours, [("2025-01-06", 1.5)])

    def test_per_day_covers_every_day_in_window(self):
        entries = [self.entry("2025-01-06", "09:00:00", "09:25:00")]
        data = compute_report(entries, ReportPreset.LAST_7_DAYS,
                              date(2025, 1, 10))
        self.assertEqual(data.days, 7)
        self.assertEqual(len(data.per_day_hours), 7)
        self.assertEqual(data.per_day_hours[0], ("2025-01-04", 0.0))
        self.assertEqual(data.per_day_hours[-1], ("2025-01-10", 0.0))
        self.assertAlmostEqual(
            dict(data.per_day_hours)["2025-01-06"], 25.0 / 60.0)

    def test_sessions_outside_window_excluded(self):
        entries = [
            self.entry("2025-01-01", "09:00:00", "09:25:00"),
            self.entry("2025-01-09", "09:00:00", "09:25:00"),
        ]
        data = compute_report(entries, ReportPreset.LAST_7_DAYS,
                              date(2025, 1, 10))
        self.assertEqual(data.total_minutes, 25.0)

    def test_per_hour_averaged_over_window_days(self):
        # one 25-min session at hour 9 in a 7-day window -> 25/7 per day
        entries = [self.entry("2025-01-09", "09:00:00", "09:25:00")]
        data = compute_report(entries, ReportPreset.LAST_7_DAYS,
                              date(2025, 1, 10))
        self.assertAlmostEqual(data.per_hour_avg[9], 25.0 / 7)
        self.assertAlmostEqual(sum(data.per_hour_avg),
                               data.total_minutes / 7)

    def test_per_hour_splits_sessions_across_hours(self):
        entries = [self.entry("2025-01-06", "09:50:00", "10:15:00")]
        data = compute_report(entries, ReportPreset.ALL_TIME,
                              date(2025, 1, 6))
        self.assertEqual(data.days, 1)
        self.assertAlmostEqual(data.per_hour_avg[9], 10.0)
        self.assertAlmostEqual(data.per_hour_avg[10], 15.0)

    def test_per_hour_averages_across_days(self):
        entries = [
            self.entry("2025-01-06", "09:00:00", "09:25:00"),
            self.entry("2025-01-07", "09:00:00", "09:25:00"),
            self.entry("2025-01-07", "10:00:00", "10:25:00"),
        ]
        data = compute_report(entries, ReportPreset.ALL_TIME,
                              date(2025, 1, 10))
        self.assertEqual(data.days, 2)
        self.assertAlmostEqual(data.per_hour_avg[9], 25.0)   # 50 min / 2 days
        self.assertAlmostEqual(data.per_hour_avg[10], 12.5)  # 25 min / 2 days

    def test_malformed_dates_skipped(self):
        entries = [
            self.entry("not-a-date", "09:00:00", "09:25:00"),
            self.entry("2025-01-06", "09:00:00", "09:25:00"),
        ]
        data = compute_report(entries, ReportPreset.ALL_TIME,
                              date(2025, 1, 6))
        self.assertEqual(data.total_minutes, 25.0)

    def test_empty_log(self):
        data = compute_report([], ReportPreset.LAST_7_DAYS,
                              date(2025, 1, 10))
        self.assertEqual(data.days, 7)
        self.assertEqual(data.total_minutes, 0.0)
        self.assertTrue(all(v == 0.0 for v in data.per_hour_avg))
        self.assertTrue(all(v == 0.0 for _day, v in data.per_day_hours))

    def test_unknown_preset_rejected(self):
        with self.assertRaises(ValueError):
            compute_report([], "fortnight", date(2025, 1, 10))


# ---------------------------------------------------------------------------
# Trend lines (spec §5)
# ---------------------------------------------------------------------------

class TestLinearTrend(unittest.TestCase):
    def test_perfectly_linear_series(self):
        slope, intercept = linear_trend([1.0, 2.0, 3.0, 4.0])
        self.assertAlmostEqual(slope, 1.0)
        self.assertAlmostEqual(intercept, 1.0)

    def test_constant_series_has_zero_slope(self):
        slope, intercept = linear_trend([5.0, 5.0, 5.0])
        self.assertAlmostEqual(slope, 0.0)
        self.assertAlmostEqual(intercept, 5.0)

    def test_known_least_squares_case(self):
        # verified by hand: slope 3, intercept -2
        slope, intercept = linear_trend([0.0, 0.0, 0.0, 10.0])
        self.assertAlmostEqual(slope, 3.0)
        self.assertAlmostEqual(intercept, -2.0)

    def test_increasing_vs_decreasing(self):
        up, _ = linear_trend([1.0, 2.0, 3.0, 4.0, 5.0])
        down, _ = linear_trend([5.0, 4.0, 3.0, 2.0, 1.0])
        self.assertGreater(up, 0)
        self.assertLess(down, 0)

    def test_empty_and_single_point(self):
        self.assertEqual(linear_trend([]), (0.0, 0.0))
        self.assertEqual(linear_trend([7.0]), (0.0, 7.0))

    def test_line_passes_through_mean_point(self):
        values = [3.0, 1.0, 4.0, 1.0, 5.0, 9.0]
        slope, intercept = linear_trend(values)
        mean_x = (len(values) - 1) / 2
        mean_y = sum(values) / len(values)
        self.assertAlmostEqual(slope * mean_x + intercept, mean_y)


class TestLinearTrendPoints(unittest.TestCase):
    def test_endpoints_span_half_bin_beyond_data(self):
        points = linear_trend_points([1.0, 2.0, 3.0, 4.0])  # y = x + 1
        self.assertEqual(len(points), 2)
        (x0, y0), (x1, y1) = points
        self.assertEqual((x0, x1), (-0.5, 3.5))
        self.assertAlmostEqual(y0, 0.5)   # -0.5 + 1
        self.assertAlmostEqual(y1, 4.5)   # 3.5 + 1

    def test_empty(self):
        self.assertEqual(linear_trend_points([]), [])

    def test_single_point_is_horizontal(self):
        self.assertEqual(linear_trend_points([7.0]),
                         [(-0.5, 7.0), (0.5, 7.0)])


class TestGaussianSmoothCircular(unittest.TestCase):
    def test_constant_series_stays_constant(self):
        points = gaussian_smooth_circular([5.0] * 24, sigma=1.5)
        for _x, y in points:
            self.assertAlmostEqual(y, 5.0)

    def test_sample_range_covers_period_plus_half_bin_each_side(self):
        points = gaussian_smooth_circular([0.0] * 24, sigma=1.5,
                                          samples_per_point=4)
        self.assertEqual(len(points), 24 * 4 + 1)
        self.assertEqual(points[0][0], -0.5)
        self.assertEqual(points[-1][0], 23.5)

    def test_curve_closes_smoothly_at_wraparound(self):
        # x=-0.5 and x=n-0.5 are the same cyclic position, so the sampled
        # values must match — this is what a non-circular kernel gets wrong
        points = gaussian_smooth_circular([10.0, 0.0, 0.0, 10.0], sigma=1.0,
                                          samples_per_point=4)
        self.assertAlmostEqual(points[0][1], points[-1][1])

    def test_wraparound_smooths_across_midnight(self):
        # high at hour 0 and hour 23: the curve must stay high across the
        # 23->0 boundary instead of dipping towards zero
        values = [10.0] + [0.0] * 22 + [10.0]
        points = gaussian_smooth_circular(values, sigma=1.5,
                                          samples_per_point=4)
        at_boundary = points[0][1]  # x=-0.5, between hour 23 and hour 0
        middle = max(y for x, y in points if 10 <= x <= 14)
        self.assertGreater(at_boundary, 2.0)
        self.assertLess(middle, 0.5)

    def test_large_sigma_approaches_circular_mean(self):
        points = gaussian_smooth_circular([0.0, 10.0], sigma=100.0)
        for _x, y in points:
            self.assertAlmostEqual(y, 5.0, places=1)

    def test_small_sigma_approaches_original_values(self):
        values = [0.0, 0.0, 10.0, 0.0]
        points = gaussian_smooth_circular(values, sigma=0.01,
                                          samples_per_point=4)
        # sample exactly at index 2: x = -0.5 + 10/4 = 2.0
        self.assertEqual(points[10][0], 2.0)
        self.assertAlmostEqual(points[10][1], 10.0, places=3)

    def test_empty(self):
        self.assertEqual(gaussian_smooth_circular([], sigma=1.5), [])

    def test_non_positive_sigma_rejected(self):
        for bad in (0, -1.5):
            with self.assertRaises(ValueError):
                gaussian_smooth_circular([1.0], sigma=bad)


# ---------------------------------------------------------------------------
# Engine: initial state and countdown
# ---------------------------------------------------------------------------

class TestEngineInitialState(EngineTestCase):
    def test_initial_state(self):
        engine = self.make_engine()
        self.assertEqual(engine.period, Period.FOCUS)
        self.assertEqual(engine.remaining_seconds, 25 * 60)
        self.assertFalse(engine.running)
        self.assertEqual(engine.focus_count, 0)
        self.assertEqual(engine.display_time(), "25:00")
        self.assertFalse(engine.is_session_active())

    def test_custom_settings_durations(self):
        engine = self.make_engine(Settings(focus_minutes=50))
        self.assertEqual(engine.remaining_seconds, 50 * 60)
        self.assertEqual(engine.display_time(), "50:00")

    def test_invalid_settings_rejected_at_construction(self):
        with self.assertRaises(ValueError):
            self.make_engine(Settings(focus_minutes=0))


class TestEngineCountdown(EngineTestCase):
    def test_start_and_tick_decrements_remaining(self):
        engine = self.make_engine()
        engine.start()
        self.assertTrue(engine.running)
        self.mono.advance(10)
        self.assertIsNone(engine.tick())
        self.assertEqual(engine.remaining_seconds, 25 * 60 - 10)
        self.assertEqual(engine.display_time(), "24:50")

    def test_tick_while_paused_does_nothing(self):
        engine = self.make_engine()
        self.mono.advance(100)
        self.assertIsNone(engine.tick())
        self.assertEqual(engine.remaining_seconds, 25 * 60)

    def test_pause_preserves_remaining_and_resume_continues(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(60)
        engine.tick()
        engine.pause()
        self.assertFalse(engine.running)
        remaining_at_pause = engine.remaining_seconds
        self.assertEqual(remaining_at_pause, 25 * 60 - 60)
        # time passes while paused: no drift
        self.mono.advance(300)
        engine.tick()
        self.assertEqual(engine.remaining_seconds, remaining_at_pause)
        # resume continues from the remaining time
        engine.start()
        self.mono.advance(30)
        engine.tick()
        self.assertEqual(engine.remaining_seconds, remaining_at_pause - 30)

    def test_toggle_switches_between_start_and_pause(self):
        engine = self.make_engine()
        engine.toggle()
        self.assertTrue(engine.running)
        engine.toggle()
        self.assertFalse(engine.running)
        engine.toggle()
        self.assertTrue(engine.running)

    def test_start_while_running_is_noop(self):
        engine = self.make_engine()
        engine.start()
        start_wall = engine._session_start_wall
        self.mono.advance(5)
        engine.start()
        self.assertEqual(engine._session_start_wall, start_wall)

    def test_hide_time_keeps_timer_running(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(30)
        engine.tick()
        self.assertEqual(engine.display_time(hide=True), "--:--")
        self.assertLess(engine.remaining_seconds, 25 * 60)  # still counting
        self.mono.advance(30)
        engine.tick()
        self.assertEqual(engine.display_time(hide=True), "--:--")
        self.assertEqual(engine.display_time(hide=False), "24:00")

    def test_hide_time_applies_before_first_start(self):
        engine = self.make_engine()
        self.assertFalse(engine.is_session_active())
        self.assertEqual(engine.display_time(hide=True), "--:--")

    def test_pause_shows_time_even_when_hidden(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(60)
        engine.tick()
        engine.pause()
        self.assertFalse(engine.running)
        self.assertTrue(engine.is_session_active())
        self.assertEqual(engine.display_time(hide=True), "24:00")
        # time passes while paused: the shown time stays frozen
        self.mono.advance(300)
        engine.tick()
        self.assertEqual(engine.display_time(hide=True), "24:00")

    def test_resume_restores_hide_preference(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(60)
        engine.tick()
        engine.pause()
        self.assertEqual(engine.display_time(hide=True), "24:00")
        engine.start()
        self.assertEqual(engine.display_time(hide=True), "--:--")
        self.assertEqual(engine.display_time(hide=False), "24:00")

    def test_shown_time_keeps_showing_while_paused(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(60)
        engine.tick()
        engine.pause()
        self.assertEqual(engine.display_time(hide=False), "24:00")


# ---------------------------------------------------------------------------
# Engine: partial focus persistence on window close
# ---------------------------------------------------------------------------

class TestClosePartialFocusLogging(EngineTestCase):
    def advance(self, seconds):
        self.mono.advance(seconds)
        self.wall.advance(seconds)

    def test_close_running_focus_saves_floored_whole_minutes(self):
        engine = self.make_engine()
        engine.start()
        self.advance(10 * 60)
        engine.tick()
        self.advance(30)  # close includes time since the last tick
        engine.close()

        entries = self.log.load()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry.minutes, 10)  # floor(10.5), not 10.5 or 11
        self.assertIsInstance(entry.minutes, int)
        self.assertEqual(entry.start, "09:00:00")
        self.assertEqual(entry.end, "09:10:30")
        self.assertEqual(engine.remaining_seconds, 25 * 60 - 630)

        report = compute_report(entries, ReportPreset.ALL_TIME,
                                date(2025, 1, 6))
        self.assertAlmostEqual(report.per_day_hours[0][1], 10 / 60.0)
        engine.close()
        self.assertEqual(self.log.load(), entries)

    def test_pause_does_not_log_and_close_after_pause_saves(self):
        engine = self.make_engine()
        engine.start()
        self.advance(10 * 60)
        engine.tick()
        engine.pause()
        self.assertEqual(self.log.load(), [])

        self.advance(5 * 60)  # paused gap before closing
        engine.close()
        entries = self.log.load()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].minutes, 10)
        self.assertEqual(entries[0].end, "09:10:00")  # pause, not close time

    def test_resume_does_not_log_and_close_saves_cumulative_total(self):
        engine = self.make_engine()
        engine.start()
        self.advance(10 * 60)
        engine.tick()
        engine.pause()
        self.advance(5 * 60)
        engine.start()
        self.assertEqual(self.log.load(), [])

        self.advance(5 * 60)
        engine.tick()
        engine.close()
        entries = self.log.load()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].minutes, 15)
        self.assertEqual(entries[0].start, "09:00:00")
        self.assertEqual(entries[0].end, "09:20:00")

    def test_resume_and_close_preserve_existing_log_entries(self):
        existing = SessionEntry("2025-01-05", "08:00:00", "08:25:00",
                                Period.FOCUS, 25)
        self.log.append(existing)
        engine = self.make_engine()
        engine.start()
        self.advance(5 * 60)
        engine.tick()
        engine.pause()
        self.assertEqual(self.log.load(), [existing])

        engine.start()
        self.assertEqual(self.log.load(), [existing])
        engine.close()
        entries = self.log.load()
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0], existing)
        self.assertEqual(entries[1].minutes, 5)

    def test_positive_subminute_close_stores_zero_floor(self):
        engine = self.make_engine()
        engine.start()
        self.advance(30)
        engine.tick()
        engine.close()
        entries = self.log.load()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].minutes, 0)
        self.assertIsInstance(entries[0].minutes, int)

    def test_close_without_a_started_session_logs_nothing(self):
        engine = self.make_engine()
        engine.close()
        self.assertEqual(self.log.load(), [])

    def test_break_close_does_not_save_partial_time(self):
        engine = self.make_engine()
        self.run_to_completion(engine)  # focus completes; break auto-starts
        self.advance(60)
        engine.tick()
        engine.close()
        self.assertEqual([e.period for e in self.log.load()], [Period.FOCUS])


# ---------------------------------------------------------------------------
# Engine: completion and end-of-period workflow (spec §2.4)
# ---------------------------------------------------------------------------

class TestEngineCompletion(EngineTestCase):
    def test_completion_logs_session_and_notifies(self):
        engine = self.make_engine()
        engine.start()  # wall 09:00:00
        self.mono.advance(25 * 60 + 1)
        self.wall.advance(25 * 60 + 1)  # wall 09:25:01
        transition = engine.tick()

        self.assertIsNotNone(transition)
        self.assertEqual(transition.finished_period, Period.FOCUS)
        self.assertEqual(transition.next_period, Period.SHORT_BREAK)
        self.assertEqual(len(self.notifier_calls), 1)

        entries = self.log.load()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry.period, Period.FOCUS)
        self.assertEqual(entry.minutes, 25)
        self.assertEqual(entry.date, "2025-01-06")
        self.assertEqual(entry.start, "09:00:00")
        self.assertEqual(entry.end, "09:25:01")
        self.assertEqual(transition.entry, entry)

    def test_message_text_names_next_period(self):
        engine = self.make_engine()
        transition = self.run_to_completion(engine)
        self.assertEqual(transition.message,
                         "Time is up, Short Break starts now")

    def test_paused_unfinished_session_is_not_logged_before_close(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(10 * 60)
        self.wall.advance(10 * 60)
        engine.tick()
        engine.pause()
        self.assertEqual(self.log.load(), [])

        self.mono.advance(60 * 60)
        self.assertIsNone(engine.tick())
        self.assertEqual(self.log.load(), [])
        self.assertEqual(self.notifier_calls, [])

    def test_resumed_session_logged_exactly_once_with_full_minutes(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(10 * 60)
        self.wall.advance(10 * 60)
        engine.tick()
        engine.pause()
        self.assertEqual(self.log.load(), [])

        self.mono.advance(5 * 60)  # paused time is not counted
        self.wall.advance(5 * 60)
        engine.start()
        # Pause and resume do not write partial entries.
        self.assertEqual(self.log.load(), [])
        self.mono.advance(15 * 60 + 1)
        self.wall.advance(15 * 60 + 1)
        transition = engine.tick()
        self.assertIsNotNone(transition)
        entries = self.log.load()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].minutes, 25)  # configured, not partial
        self.assertEqual(entries[0].start, "09:00:00")  # original start kept
        self.assertEqual(entries[0].end, "09:30:01")

    def test_notifier_failure_does_not_break_completion(self):
        def bad_notifier():
            raise RuntimeError("no sound device")

        engine = PomodoroEngine(
            settings=Settings(), log=self.log, notifier=bad_notifier,
            mono=self.mono, wall=self.wall)
        transition = self.run_to_completion(engine)
        self.assertIsNotNone(transition)
        self.assertEqual(len(self.log.load()), 1)

    def test_completion_without_notifier(self):
        engine = self.make_engine(notifier=False)
        transition = self.run_to_completion(engine)
        self.assertIsNotNone(transition)
        self.assertEqual(len(self.log.load()), 1)

    def test_tick_returns_none_until_exact_end(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(25 * 60 - 1)
        self.assertIsNone(engine.tick())
        self.mono.advance(1)
        self.assertIsNotNone(engine.tick())


# ---------------------------------------------------------------------------
# Engine: skipping the current period
# ---------------------------------------------------------------------------

class TestEngineSkip(EngineTestCase):
    def test_skip_focus_saves_partial_session_and_moves_to_break(self):
        engine = self.make_engine(Settings(auto_start_breaks=False,
                                           sessions_before_long_break=1))
        engine.start()
        self.mono.advance(10 * 60 + 30)
        self.wall.advance(10 * 60 + 30)
        engine.tick()

        transition = engine.skip()

        self.assertEqual(transition.finished_period, Period.FOCUS)
        self.assertEqual(transition.next_period, Period.SHORT_BREAK)
        self.assertIsNone(transition.entry)  # not a completed-period entry
        self.assertEqual(engine.period, Period.SHORT_BREAK)
        self.assertEqual(engine.remaining_seconds, 5 * 60)
        self.assertEqual(engine.focus_count, 0)
        self.assertFalse(engine.running)
        entries = self.log.load()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry.period, Period.FOCUS)
        self.assertEqual(entry.minutes, 10)  # floor(10.5), as on window close
        self.assertEqual(entry.start, "09:00:00")
        self.assertEqual(entry.end, "09:10:30")
        report = compute_report(entries, ReportPreset.ALL_TIME,
                                date(2025, 1, 6))
        self.assertEqual(report.total_minutes, 10)
        self.assertEqual(self.notifier_calls, [])
        engine.close()  # the saved partial entry must not be duplicated
        self.assertEqual(self.log.load(), entries)

    def test_skip_break_returns_to_focus_without_completing_it(self):
        engine = self.make_engine(Settings(auto_start_breaks=False,
                                           auto_start_focus=False))
        self.run_to_completion(engine)  # completed focus -> waiting short break

        transition = engine.skip()

        self.assertEqual(transition.finished_period, Period.SHORT_BREAK)
        self.assertEqual(transition.next_period, Period.FOCUS)
        self.assertIsNone(transition.entry)
        self.assertEqual(engine.period, Period.FOCUS)
        self.assertEqual(engine.focus_count, 1)
        self.assertFalse(engine.running)
        self.assertEqual([e.period for e in self.log.load()], [Period.FOCUS])
        self.assertEqual(len(self.notifier_calls), 1)  # only natural completion

    def test_skip_long_break_restarts_cycle(self):
        engine = self.make_engine(Settings(sessions_before_long_break=1,
                                           auto_start_breaks=False))
        self.run_to_completion(engine)
        self.assertEqual(engine.period, Period.LONG_BREAK)
        self.assertEqual(engine.focus_count, 1)

        transition = engine.skip()

        self.assertEqual(transition.next_period, Period.FOCUS)
        self.assertEqual(engine.focus_count, 0)

    def test_skip_honors_auto_start_for_focus_and_breaks(self):
        engine = self.make_engine(Settings(auto_start_breaks=True,
                                           auto_start_focus=True))

        to_break = engine.skip()
        self.assertEqual(to_break.next_period, Period.SHORT_BREAK)
        self.assertTrue(to_break.auto_start)
        self.assertTrue(engine.running)
        self.assertEqual(engine.remaining_seconds, 5 * 60)

        to_focus = engine.skip()
        self.assertEqual(to_focus.next_period, Period.FOCUS)
        self.assertTrue(to_focus.auto_start)
        self.assertTrue(engine.running)
        self.assertEqual(engine.remaining_seconds, 25 * 60)
        self.assertEqual(self.log.load(), [])
        self.assertEqual(self.notifier_calls, [])


# ---------------------------------------------------------------------------
# Engine: period cycle (spec §2.1)
# ---------------------------------------------------------------------------

class TestEngineCycle(EngineTestCase):
    def test_focus_then_short_break_then_focus(self):
        engine = self.make_engine()
        t1 = self.run_to_completion(engine)
        self.assertEqual((t1.finished_period, t1.next_period),
                         (Period.FOCUS, Period.SHORT_BREAK))
        t2 = self.run_to_completion(engine)
        self.assertEqual((t2.finished_period, t2.next_period),
                         (Period.SHORT_BREAK, Period.FOCUS))

    def test_long_break_after_n_focus_sessions(self):
        engine = self.make_engine()  # N = 4 by default
        sequence = []
        for _ in range(7):  # 4 focus + 3 short breaks
            t = self.run_to_completion(engine)
            sequence.append((t.finished_period, t.next_period))
        # the full cycle alternates focus and short break...
        self.assertEqual(sequence, [
            (Period.FOCUS, Period.SHORT_BREAK),
            (Period.SHORT_BREAK, Period.FOCUS),
            (Period.FOCUS, Period.SHORT_BREAK),
            (Period.SHORT_BREAK, Period.FOCUS),
            (Period.FOCUS, Period.SHORT_BREAK),
            (Period.SHORT_BREAK, Period.FOCUS),
            (Period.FOCUS, Period.LONG_BREAK),
        ])
        # ...and focus completions 1..3 yield a short break, the 4th a long break
        focus_next = [n for f, n in sequence if f == Period.FOCUS]
        self.assertEqual(focus_next,
                         [Period.SHORT_BREAK, Period.SHORT_BREAK,
                          Period.SHORT_BREAK, Period.LONG_BREAK])

    def test_custom_sessions_before_long_break(self):
        engine = self.make_engine(Settings(sessions_before_long_break=2))
        sequence = []
        for _ in range(3):  # focus, break, focus
            t = self.run_to_completion(engine)
            sequence.append((t.finished_period, t.next_period))
        self.assertEqual(sequence[0], (Period.FOCUS, Period.SHORT_BREAK))
        self.assertEqual(sequence[1], (Period.SHORT_BREAK, Period.FOCUS))
        self.assertEqual(sequence[2], (Period.FOCUS, Period.LONG_BREAK))

    def test_after_long_break_cycle_restarts_at_focus(self):
        engine = self.make_engine(Settings(sessions_before_long_break=1))
        t1 = self.run_to_completion(engine)  # focus -> long break (N=1)
        self.assertEqual(t1.next_period, Period.LONG_BREAK)
        self.assertEqual(engine.focus_count, 1)
        t2 = self.run_to_completion(engine)  # long break -> focus
        self.assertEqual((t2.finished_period, t2.next_period),
                         (Period.LONG_BREAK, Period.FOCUS))
        self.assertEqual(engine.focus_count, 0)  # cycle reset
        self.assertEqual(engine.period, Period.FOCUS)

    def test_every_completed_period_is_logged_including_breaks(self):
        engine = self.make_engine()
        self.run_to_completion(engine)  # focus
        self.run_to_completion(engine)  # short break
        periods = [e.period for e in self.log.load()]
        self.assertEqual(periods, [Period.FOCUS, Period.SHORT_BREAK])
        minutes = [e.minutes for e in self.log.load()]
        self.assertEqual(minutes, [25, 5])


# ---------------------------------------------------------------------------
# Engine: auto-start behaviour (spec §2.3/§2.4)
# ---------------------------------------------------------------------------

class TestEngineAutoStart(EngineTestCase):
    def test_default_breaks_auto_start_focus_waits(self):
        engine = self.make_engine()  # auto breaks on, auto focus off
        t1 = self.run_to_completion(engine)  # focus -> short break
        self.assertTrue(t1.auto_start)
        self.assertTrue(engine.running)  # break started automatically
        self.assertEqual(engine.period, Period.SHORT_BREAK)
        self.assertEqual(engine.remaining_seconds, 5 * 60)

        t2 = self.run_to_completion(engine)  # short break -> focus
        self.assertFalse(t2.auto_start)
        self.assertFalse(engine.running)  # waits for a click
        self.assertEqual(engine.period, Period.FOCUS)
        self.assertEqual(engine.remaining_seconds, 25 * 60)

    def test_inverted_auto_start_settings(self):
        engine = self.make_engine(Settings(auto_start_breaks=False,
                                           auto_start_focus=True))
        t1 = self.run_to_completion(engine)  # focus -> break waits
        self.assertFalse(t1.auto_start)
        self.assertFalse(engine.running)
        self.assertEqual(engine.period, Period.SHORT_BREAK)

        t2 = self.run_to_completion(engine)  # break -> focus auto-starts
        self.assertTrue(t2.auto_start)
        self.assertTrue(engine.running)
        self.assertEqual(engine.period, Period.FOCUS)

    def test_both_auto_start_disabled(self):
        engine = self.make_engine(Settings(auto_start_breaks=False,
                                           auto_start_focus=False))
        t = self.run_to_completion(engine)
        self.assertFalse(t.auto_start)
        self.assertFalse(engine.running)

    def test_waiting_period_starts_on_click_with_full_duration(self):
        engine = self.make_engine(Settings(auto_start_breaks=False,
                                           auto_start_focus=False))
        self.run_to_completion(engine)
        self.mono.advance(999)  # waiting time must not eat the next period
        engine.tick()
        engine.start()
        self.assertTrue(engine.running)
        self.assertEqual(engine.remaining_seconds, 5 * 60)
        self.mono.advance(60)
        engine.tick()
        self.assertEqual(engine.remaining_seconds, 4 * 60)


# ---------------------------------------------------------------------------
# Engine: settings updates
# ---------------------------------------------------------------------------

class TestEngineUpdateSettings(EngineTestCase):
    def test_fresh_period_picks_up_new_duration(self):
        engine = self.make_engine()
        engine.update_settings(Settings(focus_minutes=50))
        self.assertEqual(engine.remaining_seconds, 50 * 60)
        self.assertEqual(engine.display_time(), "50:00")

    def test_running_session_keeps_remaining_time(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(60)
        engine.tick()
        engine.update_settings(Settings(focus_minutes=50))
        self.assertEqual(engine.remaining_seconds, 25 * 60 - 60)

    def test_paused_session_keeps_remaining_time(self):
        engine = self.make_engine()
        engine.start()
        self.mono.advance(60)
        engine.tick()
        engine.pause()
        engine.update_settings(Settings(focus_minutes=50))
        self.assertEqual(engine.remaining_seconds, 25 * 60 - 60)

    def test_waiting_period_picks_up_new_duration(self):
        engine = self.make_engine()  # auto focus off
        self.run_to_completion(engine)  # focus done, break auto-started
        self.run_to_completion(engine)  # break done, focus waits
        self.assertFalse(engine.running)
        self.assertEqual(engine.period, Period.FOCUS)
        engine.update_settings(Settings(focus_minutes=40))
        self.assertEqual(engine.remaining_seconds, 40 * 60)

    def test_new_settings_apply_to_next_periods(self):
        engine = self.make_engine()
        engine.update_settings(Settings(short_break_minutes=10))
        t = self.run_to_completion(engine)
        self.assertEqual(t.next_period, Period.SHORT_BREAK)
        self.assertEqual(engine.remaining_seconds, 10 * 60)

    def test_invalid_settings_rejected(self):
        engine = self.make_engine()
        with self.assertRaises(ValueError):
            engine.update_settings(Settings(focus_minutes=0))
        # state untouched
        self.assertEqual(engine.settings.focus_minutes, 25)
        self.assertEqual(engine.remaining_seconds, 25 * 60)

    def test_sessions_before_long_break_update(self):
        engine = self.make_engine()
        engine.update_settings(Settings(sessions_before_long_break=1))
        t = self.run_to_completion(engine)
        self.assertEqual(t.next_period, Period.LONG_BREAK)


# ---------------------------------------------------------------------------
# Sound fallback chain (spec §2.4)
# ---------------------------------------------------------------------------

class TestPlayNotificationSound(unittest.TestCase):
    def make_mocks(self, available=(), files=(), returncode=0, raise_exc=None):
        calls = []

        def which(name):
            return f"/usr/bin/{name}" if name in available else None

        def runner(argv, **kwargs):
            calls.append(argv)
            if raise_exc is not None:
                raise raise_exc
            return SimpleNamespace(returncode=returncode)

        def file_exists(path):
            return path in files

        return calls, which, runner, file_exists

    def test_candidate_order_matches_spec(self):
        names = [argv[0] for argv, _ in SOUND_CANDIDATES]
        self.assertEqual(names, ["canberra-gtk-play", "paplay", "aplay"])

    def test_canberra_first_choice(self):
        calls, which, runner, file_exists = self.make_mocks(
            available={"canberra-gtk-play", "paplay", "aplay"})
        bell_calls = []
        result = play_notification_sound(
            bell=lambda: bell_calls.append(1),
            which=which, runner=runner, file_exists=file_exists)
        self.assertEqual(result, "canberra-gtk-play")
        self.assertEqual(calls[0][0], "canberra-gtk-play")
        self.assertEqual(len(calls), 1)
        self.assertEqual(bell_calls, [])

    def test_falls_back_to_paplay_when_canberra_missing(self):
        paplay_file = SOUND_CANDIDATES[1][1]
        calls, which, runner, file_exists = self.make_mocks(
            available={"paplay", "aplay"}, files={paplay_file})
        result = play_notification_sound(
            which=which, runner=runner, file_exists=file_exists)
        self.assertEqual(result, "paplay")
        self.assertEqual(calls[0][0], "paplay")

    def test_paplay_skipped_when_sound_file_missing(self):
        aplay_file = SOUND_CANDIDATES[2][1]
        calls, which, runner, file_exists = self.make_mocks(
            available={"paplay", "aplay"}, files={aplay_file})
        result = play_notification_sound(
            which=which, runner=runner, file_exists=file_exists)
        self.assertEqual(result, "aplay")
        self.assertEqual([c[0] for c in calls], ["aplay"])

    def test_falls_back_to_aplay(self):
        aplay_file = SOUND_CANDIDATES[2][1]
        calls, which, runner, file_exists = self.make_mocks(
            available={"aplay"}, files={aplay_file})
        result = play_notification_sound(
            which=which, runner=runner, file_exists=file_exists)
        self.assertEqual(result, "aplay")

    def test_nonzero_exit_code_falls_through(self):
        paplay_file = SOUND_CANDIDATES[1][1]
        aplay_file = SOUND_CANDIDATES[2][1]
        calls, which, runner, file_exists = self.make_mocks(
            available={"canberra-gtk-play", "paplay", "aplay"},
            files={paplay_file, aplay_file}, returncode=1)
        bell_calls = []
        result = play_notification_sound(
            bell=lambda: bell_calls.append(1),
            which=which, runner=runner, file_exists=file_exists)
        self.assertIsNone(result)
        self.assertEqual(len(calls), 3)  # all candidates tried
        self.assertEqual(len(bell_calls), 1)  # bell fallback used

    def test_runner_exception_falls_through(self):
        calls, which, runner, file_exists = self.make_mocks(
            available={"canberra-gtk-play"}, raise_exc=OSError("no device"))
        bell_calls = []
        result = play_notification_sound(
            bell=lambda: bell_calls.append(1),
            which=which, runner=runner, file_exists=file_exists)
        self.assertIsNone(result)
        self.assertEqual(len(bell_calls), 1)

    def test_bell_fallback_when_nothing_available(self):
        calls, which, runner, file_exists = self.make_mocks(available=set())
        bell_calls = []
        result = play_notification_sound(
            bell=lambda: bell_calls.append(1),
            which=which, runner=runner, file_exists=file_exists)
        self.assertIsNone(result)
        self.assertEqual(calls, [])
        self.assertEqual(len(bell_calls), 1)

    def test_no_bell_no_candidates_is_silent(self):
        calls, which, runner, file_exists = self.make_mocks(available=set())
        result = play_notification_sound(
            bell=None, which=which, runner=runner, file_exists=file_exists)
        self.assertIsNone(result)


# ---------------------------------------------------------------------------
# Integration: full day workflow through the public engine API
# ---------------------------------------------------------------------------

class TestFullWorkflow(EngineTestCase):
    def test_two_full_cycles_produce_expected_log_and_report(self):
        engine = self.make_engine(Settings(sessions_before_long_break=2))
        # Cycle 1: focus, short break, focus, long break
        for _ in range(4):
            self.run_to_completion(engine)
        # Cycle 2 starts at focus again
        self.assertEqual(engine.period, Period.FOCUS)
        self.assertEqual(engine.focus_count, 0)
        self.run_to_completion(engine)  # focus
        self.run_to_completion(engine)  # short break

        entries = self.log.load()
        self.assertEqual(
            [e.period for e in entries],
            [Period.FOCUS, Period.SHORT_BREAK, Period.FOCUS,
             Period.LONG_BREAK, Period.FOCUS, Period.SHORT_BREAK],
        )
        # breaks stored but not shown in the report
        by_day = self.log.focus_sessions_by_day()
        self.assertEqual(len(by_day["2025-01-06"]), 3)
        report = format_report(by_day)
        self.assertIn("2025-01-06 - 3 focus sessions", report)
        self.assertNotIn("break", report.lower())
        # sound notified once per completed period
        self.assertEqual(len(self.notifier_calls), 6)

    def test_log_timestamps_follow_wall_clock(self):
        engine = self.make_engine()
        engine.start()  # 09:00:00
        self.mono.advance(25 * 60)
        self.wall.advance(25 * 60)
        engine.tick()
        # break auto-started at 09:25:00, runs 5 min
        self.mono.advance(5 * 60)
        self.wall.advance(5 * 60)
        engine.tick()
        entries = self.log.load()
        self.assertEqual(entries[0].start, "09:00:00")
        self.assertEqual(entries[0].end, "09:25:00")
        self.assertEqual(entries[1].start, "09:25:00")
        self.assertEqual(entries[1].end, "09:30:00")
        self.assertEqual(entries[1].period, Period.SHORT_BREAK)


class TestSettingsPersistence(unittest.TestCase):
    """Settings are stored as JSON so they survive restarts (user request)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "config" / "settings.json"

    def write(self, text):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text, encoding="utf-8")

    def test_default_path_respects_xdg_config_home(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/xdg-config"}):
            self.assertEqual(default_settings_path(),
                             Path("/tmp/xdg-config/pomodoro/settings.json"))

    def test_default_path_falls_back_to_dot_config(self):
        env = {k: v for k, v in os.environ.items() if k != "XDG_CONFIG_HOME"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.dict(os.environ, {"HOME": "/home/testuser"}):
                self.assertEqual(
                    default_settings_path(),
                    Path("/home/testuser/.config/pomodoro/settings.json"))

    def test_save_and_load_round_trip(self):
        settings = Settings(focus_minutes=30, short_break_minutes=7,
                            long_break_minutes=20, sessions_before_long_break=3,
                            auto_start_breaks=False, auto_start_focus=True,
                            opacity_percent=60)
        save_settings(settings, self.path)
        self.assertEqual(load_settings(self.path), settings)

    def test_save_creates_parent_directories(self):
        self.assertFalse(self.path.parent.exists())
        save_settings(Settings(), self.path)
        self.assertTrue(self.path.exists())

    def test_load_missing_file_returns_defaults(self):
        self.assertEqual(load_settings(self.path), Settings())

    def test_load_corrupt_json_returns_defaults(self):
        self.write("{not json")
        self.assertEqual(load_settings(self.path), Settings())

    def test_load_non_dict_returns_defaults(self):
        self.write("[1, 2, 3]")
        self.assertEqual(load_settings(self.path), Settings())

    def test_load_invalid_values_returns_defaults(self):
        for bad in ({"focus_minutes": 0}, {"focus_minutes": "25"},
                    {"sessions_before_long_break": -1},
                    {"auto_start_breaks": "yes"},
                    {"opacity_percent": 150}):
            self.write(json.dumps(bad))
            self.assertEqual(load_settings(self.path), Settings(), bad)

    def test_load_partial_file_keeps_defaults_for_missing_fields(self):
        self.write(json.dumps({"focus_minutes": 30}))
        loaded = load_settings(self.path)
        self.assertEqual(loaded.focus_minutes, 30)
        self.assertEqual(loaded.short_break_minutes, 5)
        self.assertTrue(loaded.auto_start_breaks)
        self.assertFalse(loaded.auto_start_focus)

    def test_load_ignores_unknown_fields(self):
        self.write(json.dumps({"focus_minutes": 30, "future_field": 1}))
        self.assertEqual(load_settings(self.path).focus_minutes, 30)

    def test_validate_rejects_non_boolean_auto_start(self):
        with self.assertRaises(ValueError):
            Settings(auto_start_breaks="yes").validate()
        with self.assertRaises(ValueError):
            Settings(auto_start_focus=1).validate()

    def test_opacity_percent_round_trip(self):
        save_settings(Settings(opacity_percent=60), self.path)
        self.assertEqual(load_settings(self.path).opacity_percent, 60)

    def test_load_partial_file_defaults_opacity_to_100(self):
        self.write(json.dumps({"focus_minutes": 30}))
        self.assertEqual(load_settings(self.path).opacity_percent, 100)

    def test_validate_opacity_range(self):
        for bad in (0, 10, 19, 101, 150, "50", True, 50.5):
            with self.assertRaises(ValueError, msg=f"opacity={bad!r}"):
                Settings(opacity_percent=bad).validate()
        for good in (20, 50, 100):
            Settings(opacity_percent=good).validate()  # must not raise

    def test_engine_persists_on_update_settings(self):
        log = SessionLog(Path(self.tmp.name) / "sessions.json")
        engine = PomodoroEngine(log=log, settings_path=self.path)
        custom = Settings(focus_minutes=45, auto_start_focus=True,
                          opacity_percent=70)
        engine.update_settings(custom)
        self.assertEqual(load_settings(self.path), custom)

    def test_engine_without_settings_path_does_no_io(self):
        log = SessionLog(Path(self.tmp.name) / "sessions.json")
        engine = PomodoroEngine(log=log)
        with mock.patch("pomodoro_app.engine.save_settings") as save_mock:
            engine.update_settings(Settings(focus_minutes=45))
        save_mock.assert_not_called()

    def test_engine_applies_settings_even_if_save_fails(self):
        log = SessionLog(Path(self.tmp.name) / "sessions.json")
        engine = PomodoroEngine(log=log, settings_path=self.path)
        with mock.patch("pomodoro_app.engine.save_settings",
                        side_effect=OSError("disk full")) as save_mock:
            engine.update_settings(Settings(focus_minutes=45))
        save_mock.assert_called_once()
        self.assertEqual(engine.settings.focus_minutes, 45)


if __name__ == "__main__":
    unittest.main()
