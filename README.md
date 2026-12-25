# Pomodoro Timer (Linux)

A compact, frameless Pomodoro widget for Linux. **Python 3 + GTK 4
(PyGObject)** for the GUI; the timer logic core is pure stdlib, with
deviations from `spec.md` noted below.

## Run

```bash
python3 pomodoro.py
```

Requires GTK 4 + PyGObject (Debian/Ubuntu: `sudo apt install python3-gi
gir1.2-gtk-4.0` — already present on most Ubuntu desktops). Runs natively
on Wayland. The window starts at 250×160.

## Test

```bash
python3 -m unittest test_pomodoro -v   # or: pytest test_pomodoro.py
```

74 tests cover the entire logic core (settings, session log, report, timer
engine, sound chain). The GTK GUI is intentionally excluded from the suite;
it is a thin view with no implementation code.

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
- **Always-on-top is not available**: GTK4 removed `set_keep_above()` and
  GNOME/Wayland's `xdg-toplevel` protocol has no always-on-top for native
  apps (it only works for X11/XWayland windows). This is an approved
  deviation from spec §2.6 — a GNOME extension can pin the window
  user-side if wanted.
- Dark theme with period colours (Focus blue, Short Break green, Long
  Break purple) on the status dot and label. Closing the window fully
  quits the app.

## Features

- Focus 25 min / short break 5 min / long break 15 min; long break after
  N = 4 focus sessions (all configurable); cycle restarts at Focus.
- Start/Pause toggle: resuming keeps the remaining time; only completed
  sessions are logged (a paused, unfinished session never reaches the log).
- Hide-time toggle shows `--:--` while the timer keeps running.
- End of period: log the session, play a sound (`canberra-gtk-play` →
  `paplay` → `aplay` → desktop bell), show "Time is up, `<period>` starts
  now" for ~4 s, then switch period and auto-start or wait per settings.
- Settings panel holds everything else: durations, sessions before long
  break, auto-start breaks (default on) and auto-start focus periods
  (default off), the opacity slider (20–100 %; live-previews on both the
  main window and the settings dialog, OK keeps it, Cancel/Esc reverts)
  and the daily report (per day the focus session count and each
  session's start/end time; breaks are stored but not shown).
  **All settings — including opacity — are saved automatically** when you
  click OK and restored on the next start.

## Data

Completed sessions are appended to `~/.local/share/pomodoro/sessions.json`
(`$XDG_DATA_HOME` is respected). Each entry:
`{date: YYYY-MM-DD, start: HH:MM:SS, end: HH:MM:SS, period, minutes}`.

Settings are stored in `~/.config/pomodoro/settings.json`
(`$XDG_CONFIG_HOME` is respected) whenever you confirm the settings panel;
missing or corrupt files fall back to the defaults.

## Architecture

`pomodoro.py` has two sections (see its module docstring):

1. **Logic core** — `Period`, `Settings`, `SessionEntry`, `SessionLog`,
   `PomodoroEngine`, `play_notification_sound`, `format_report`. Pure
   stdlib, no GUI toolkit; clocks and notifier are injectable, so
   everything is deterministically unit-tested.
2. **GUI** — `PomodoroApp` / `PomodoroWindow` / `CountdownLabel`, a thin
   GTK 4 view that only builds widgets, renders engine state and forwards
   events to the engine. Polling uses `GLib.timeout_add`; styling uses a
   GTK CSS provider.
