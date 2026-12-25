# Pomodoro Timer (Linux)

A compact, always-on-top Pomodoro widget for Linux. **Python 3.8+, stdlib +
Tkinter only** — no third-party packages. Built to `spec.md`.

## Run

```bash
python3 pomodoro.py
```

Requires Tkinter (Debian/Ubuntu: `sudo apt install python3-tk`, Fedora:
`sudo dnf install python3-tkinter`). The opacity slider needs a compositing
window manager; without one it is silently ignored.

## Test

```bash
python3 -m unittest test_pomodoro -v   # or: pytest test_pomodoro.py
```

74 tests cover the entire logic core (settings, session log, report, timer
engine, sound chain). The Tkinter GUI is intentionally excluded from the
suite; it is a thin view with no implementation code.

## Features

- Focus 25 min / short break 5 min / long break 15 min; long break after
  N = 4 focus sessions (all configurable); cycle restarts at Focus.
- Start/Pause toggle: resuming keeps the remaining time; only completed
  sessions are logged (a paused, unfinished session never reaches the log).
- Hide-time checkbox shows `--:--` while the timer keeps running.
- Settings panel: durations, sessions before long break, auto-start breaks
  (default on) and auto-start focus periods (default off).
- End of period: log the session, play a sound (`canberra-gtk-play` →
  `paplay` → `aplay` → Tk bell), show "Time is up, `<period>` starts now"
  for ~4 s, then switch period and auto-start or wait per settings.
- Daily report: per day the focus session count and each session's
  start/end time (breaks are stored but not shown).
- Always on top, resizable (min 300×180), opacity slider 20–100 %, dark
  theme with period colours (Focus blue, Short Break green, Long Break
  purple). Closing the window fully quits the app.

## Data

Completed sessions are appended to `~/.local/share/pomodoro/sessions.json`
(`$XDG_DATA_HOME` is respected). Each entry:
`{date: YYYY-MM-DD, start: HH:MM:SS, end: HH:MM:SS, period, minutes}`.

## Architecture

`pomodoro.py` has two sections (see its module docstring):

1. **Logic core** — `Period`, `Settings`, `SessionEntry`, `SessionLog`,
   `PomodoroEngine`, `play_notification_sound`, `format_report`. No
   Tkinter; clocks and notifier are injectable, so everything is
   deterministically unit-tested.
2. **GUI** — `PomodoroApp`, a thin view that only builds widgets, renders
   engine state and forwards events to the engine.
