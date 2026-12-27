# Pomodoro Window Behavior (GNOME Shell 50)

This optional GNOME Shell extension adds the window behavior that native
GTK 4/Wayland does not expose to applications:

- places the main timer in the **bottom-right corner of the active
  monitor's work area**, with a 16-pixel margin and without resizing it;
- keeps the timer **above other windows**;
- makes the timer **visible on all workspaces**.

The work area excludes reserved desktop space such as the top bar and a
dock. Positioning happens once, when the window's first frame is ready (or
immediately for an already-running timer when the extension is enabled).
Moving the timer afterwards is left alone.

Only the main window is managed. The extension matches both application ID
`io.github.salamander16.PomodoroTimer` and the exact title `Pomodoro`, so
the **Settings** and **Report** windows are not moved or pinned.

Disabling the extension removes the above/all-workspaces states only when
the extension added them. It does not move the window again.

## Package and install

These commands are **not run automatically** by the app or its tests. From
this directory, package the extension with its helper module:

```bash
mkdir -p /tmp/pomodoro-extension
gnome-extensions pack --force \
  --extra-source=windowGeometry.js \
  --out-dir=/tmp/pomodoro-extension .
```

The `--extra-source=windowGeometry.js` argument is required: the standard
packer otherwise includes only `metadata.json` and `extension.js`.

Installing and enabling are separate, explicit steps:

```bash
gnome-extensions install --force \
  /tmp/pomodoro-extension/pomodoro-window@salamander16.github.io.shell-extension.zip
gnome-extensions enable pomodoro-window@salamander16.github.io
```

On Wayland, if GNOME Shell does not detect a newly installed extension
immediately, log out and back in, then run the `gnome-extensions enable`
command again. Restart the timer after enabling if it was already open and
you want to see the initial-placement path again; enabling also configures
an existing timer immediately.

To disable or remove it:

```bash
gnome-extensions disable pomodoro-window@salamander16.github.io
# Optional, after disabling:
gnome-extensions uninstall pomodoro-window@salamander16.github.io
```

## Checks

From the repository root:

```bash
node --check gnome-extension/extension.js
node --check gnome-extension/windowGeometry.js
node --test gnome-extension/tests/windowGeometry.test.js
python3 -m json.tool gnome-extension/metadata.json >/dev/null
```

The tests cover main-window matching, bottom-right geometry, negative
multi-monitor coordinates, size preservation, margins, and rounding. They
do **not** replace a live GNOME Shell test. After installing, verify that:

1. a new timer opens at the active monitor's bottom-right;
2. it remains visible above other windows and across workspace switches;
3. Settings and Report behave normally;
4. manually moving the timer is not undone; and
5. disabling the extension removes only the pinning it added.

## Files

- `metadata.json` — GNOME Shell 50 extension metadata.
- `extension.js` — window discovery, first-frame handling, pinning, and
  signal cleanup.
- `windowGeometry.js` — pure window matching and geometry helpers.
- `tests/windowGeometry.test.js` — dependency-free Node test suite.
