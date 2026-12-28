"""Install the tomato icon and matching freedesktop launcher."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Optional, Tuple

from . import APPLICATION_ICON, APPLICATION_ID


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ICON_SOURCE = PROJECT_ROOT / "assets" / f"{APPLICATION_ICON}.svg"
_RESERVED_CHARACTERS = set(" \t\n\"'\\><~|&;$*?#()`")


def _quote_argument(value: str) -> str:
    """Quote one Exec argument using desktop-entry escaping rules."""
    if value and not any(char in _RESERVED_CHARACTERS for char in value):
        return value
    escaped = value
    for char in ("\\", '"', "`", "$"):
        escaped = escaped.replace(char, "\\" + char)
    return f'"{escaped}"'


def _desktop_entry(python: str, launcher: Path, icon_path: Path) -> str:
    command = " ".join((
        _quote_argument(python), _quote_argument(str(launcher))))
    return f"""[Desktop Entry]
Type=Application
Name=Pomodoro Timer
Comment=Compact Pomodoro focus timer
Exec={command}
Icon={icon_path}
Terminal=false
Categories=Utility;
Keywords=pomodoro;timer;focus;tomato;
StartupNotify=true
StartupWMClass={APPLICATION_ID}
"""


def _refresh_caches(applications_dir: Path, icon_theme_dir: Path) -> None:
    """Refresh desktop caches when the optional tools are available."""
    commands = []
    desktop_tool = shutil.which("update-desktop-database")
    if desktop_tool is not None:
        commands.append([desktop_tool, str(applications_dir)])
    icon_tool = (shutil.which("gtk4-update-icon-cache")
                 or shutil.which("gtk-update-icon-cache"))
    if icon_tool is not None and (icon_theme_dir / "index.theme").is_file():
        commands.append([icon_tool, "-f", "-t", str(icon_theme_dir)])
    for command in commands:
        try:
            subprocess.run(
                command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=False)
        except OSError:
            pass  # the desktop entry and icon are already installed


def install_desktop_entry(
        data_home: Optional[Path] = None) -> Tuple[Path, Path]:
    """Install for the current user and return the desktop/icon paths."""
    if data_home is None:
        configured_home = os.environ.get("XDG_DATA_HOME")
        data_home = (Path(configured_home) if configured_home
                     else Path.home() / ".local" / "share")
    applications_dir = data_home / "applications"
    icon_theme_dir = data_home / "icons" / "hicolor"
    icon_dir = icon_theme_dir / "scalable" / "apps"
    applications_dir.mkdir(parents=True, exist_ok=True)
    icon_dir.mkdir(parents=True, exist_ok=True)

    icon_path = icon_dir / ICON_SOURCE.name
    desktop_path = applications_dir / f"{APPLICATION_ID}.desktop"
    shutil.copyfile(ICON_SOURCE, icon_path)
    desktop_path.write_text(
        _desktop_entry(sys.executable, PROJECT_ROOT / "pomodoro.py",
                       icon_path),
        encoding="utf-8")
    _refresh_caches(applications_dir, icon_theme_dir)
    return desktop_path, icon_path


def main() -> None:
    desktop_path, icon_path = install_desktop_entry()
    print(f"Desktop entry: {desktop_path}")
    print(f"Tomato icon: {icon_path}")
    print("Restart the timer if it is running, then launch it from Activities.")


if __name__ == "__main__":
    main()
