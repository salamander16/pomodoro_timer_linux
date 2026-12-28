# Pomodoro Timer (Linux)

A compact, frameless Pomodoro widget for Linux. **Python 3 + GTK 4
(PyGObject)** for the GUI; the timer logic core is pure stdlib, with
deviations from `spec.md` noted below.

## Run

```bash
python3 pomodoro.py
# or, from the repository root:
python3 -m pomodoro_app
```

Requires GTK 4 + PyGObject (Debian/Ubuntu: `sudo apt install python3-gi
gir1.2-gtk-4.0` — already present on most Ubuntu desktops). Runs natively
on Wayland. The window starts at 250×160.

### Tomato dock icon

On GNOME, the sidebar icon comes from a freedesktop desktop entry. Install
the tomato icon and matching launcher for the current user (no `sudo`) with:

```bash
python3 -m pomodoro_app.desktop_entry
```

Restart the timer if it is already running, then launch **Pomodoro Timer**
from Activities. Re-run the installer after moving the checkout so the
launcher points to the new location.

## Compatibility

| Component | Target | Not supported as-is |
| --- | --- | --- |
| Timer application | Linux with Python 3, GTK 4, PyGObject, and cairo | Windows and macOS |
| Optional window-behavior extension | Linux distributions running GNOME Shell 50 | Windows, macOS, non-GNOME desktops, and other GNOME versions |

The timer can run on non-GNOME Linux desktops, such as KDE Plasma or XFCE,
when its dependencies are available. The extension cannot provide
bottom-right positioning, always-on-top, or all-workspace visibility there.
Other GNOME versions may need code and metadata changes and must be tested
separately.

Automated tests cover window matching and geometry, but they do not replace
a live test in the target GNOME Shell session. See the
[extension guide](gnome-extension/README.md) for installation and
verification steps.

## Test

```bash
python3 -m unittest test_pomodoro -v   # or: pytest test_pomodoro.py
```

141 tests cover the entire logic core (settings, session log, report
formatting, report statistics, timer engine, sound chain). The GTK GUI is
intentionally excluded from this suite.

## The window

- **Frameless** (no title bar): drag anywhere on the window to move it,
  the small **×** button in the top-right corner quits, and the subtle
  **◢** grip in the bottom-right corner resizes.
- Layout: the top bar holds the period dot + name, **Hide time**, the
  **⚙ Settings** button (upper right, with tooltip) and **×**; the
  **Start/Pause** button sits centered in the bottom row. Settings-dialog
  buttons keep a fixed size while the main window's buttons scale.
- Compact and resizable down to **220×140**; the **whole UI scales** with
  the window — compact buttons and labels (CSS regenerated at 0.6–1.8×
  scale) and a large cairo-drawn countdown that always fits its cell.
- **Session progress dots** under the countdown: one dot per focus session
  before the long break — filled as you complete them, empty = still to
  come; all filled during the long break, reset afterwards.
- **Native always-on-top is not available**: GTK4 removed
  `set_keep_above()` and GNOME/Wayland's `xdg-toplevel` protocol has no
  always-on-top for native apps (it only works for X11/XWayland windows).
  An optional [GNOME Shell extension](gnome-extension/README.md) adds
  bottom-right startup, always-on-top, and all-workspace visibility.
- Dark theme with period colours (Focus blue, Short Break green, Long
  Break purple) on the status dot and label. Closing the window fully
  quits the app.

## Features

- Focus 25 min / short break 5 min / long break 15 min; long break after
  N = 4 focus sessions (all configurable); cycle restarts at Focus.
- Start/Pause toggle: resuming keeps the remaining time; pausing and
  resuming do not write or remove partial log entries.
- Window close: an unfinished focus session is saved once with its elapsed
  time rounded down to whole minutes, whether it is running or paused.
  Completed sessions are logged once.
- Hide-time toggle shows `--:--` while the timer keeps running.
- End of period: log the session, play a sound (`canberra-gtk-play` →
  `paplay` → `aplay` → desktop bell), show "Time is up, `<period>` starts
  now" for ~4 s, then switch period and auto-start or wait per settings.
- Settings panel holds everything else: durations, sessions before long
  break, auto-start breaks (default on) and auto-start focus periods
  (default off), the opacity slider (20–100 %; live-previews on both the
  main window and the settings dialog, OK keeps it, Cancel/Esc reverts)
  and the **Report…** button.
  **All settings — including opacity — are saved automatically** when you
  click OK and restored on the next start.

## Report window (spec §5)

The **Report…** button inside the settings panel opens a separate window
with a time-window dropdown (**Today / Last 7 days / Last 30 days / All
time**) and two cairo-drawn bar charts, focus sessions only (breaks are
stored but not charted):

- **Average focus time per hour of day** — 24 bars (hours 00–23). Each
  session's minutes are distributed over the hour buckets its start/end
  times overlap (a 09:50–10:15 session gives 10 min to hour 9 and 15 min
  to hour 10), then averaged per day over the whole window; days without
  sessions count as zero. "All time" spans the earliest to the latest
  logged day.
- **Focus time per day** — one bar per day in **hours** (scrolls
  horizontally for long ranges); for example, 90 focused minutes appears
  as 1.5 hours.

Both charts overlay an amber **trend line**:

- per-day chart: **linear regression** (least squares) — the direction of
  your focus time across the window;
- per-hour chart: **circular Gaussian kernel smoothing** — hours wrap at
  midnight (23:00 is adjacent to 00:00), so a straight line would be
  meaningless there; the curve shows the smoothed shape of a typical day.
  (Splines were considered but they interpolate rather than trend and
  need matrix solvers; stdlib-only Gaussian smoothing gives the same
  smooth curve.)

A summary line under the charts shows the window's date range, day count
and total focus minutes.

## Data

Completed sessions and partial focus time are stored in
`~/.local/share/pomodoro/sessions.json` (`$XDG_DATA_HOME` is respected).
Each entry:
`{date: YYYY-MM-DD, start: HH:MM:SS, end: HH:MM:SS, period, minutes}`.
Partial entries use whole minutes rounded down from the focused elapsed
time; completed sessions retain their configured whole-minute durations.

Settings are stored in `~/.config/pomodoro/settings.json`
(`$XDG_CONFIG_HOME` is respected) whenever you confirm the settings panel;
missing or corrupt files fall back to the defaults.

## Architecture

The implementation lives in `pomodoro_app/`; the root `pomodoro.py` is a
compatibility launcher that preserves `python3 pomodoro.py` and the
`from pomodoro import ...` compatibility path. This replaces the original
single-file layout without changing the existing command or public imports.

- `models.py` — shared period, settings, session, and report data models.
- `storage.py` — JSON settings and session-log persistence.
- `engine.py` — timer state, period transitions, and close-time persistence.
- `reports.py` — report formatting, statistics, and trend calculations.
- `formatting.py` and `sound.py` — countdown formatting and sound fallback.
- `launcher.py` and `__main__.py` — startup and `python3 -m pomodoro_app`.
- `gui/` — guarded GTK modules for the application, main window, report
  window, CSS, and cairo charts. `gui/gtk.py` centralizes optional imports.

The logic modules remain pure stdlib and importable without GTK. GUI
imports and class definitions are guarded by `GTK_AVAILABLE`. Existing
tests import through the root compatibility module; settings-save mocks
target the engine module's own namespace.
