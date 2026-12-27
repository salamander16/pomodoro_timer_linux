"""JSON persistence for settings and session entries."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, fields
from pathlib import Path
from typing import Dict, List, Optional

from .models import Period, SessionEntry, Settings


def default_settings_path() -> Path:
    """XDG-compliant settings path: $XDG_CONFIG_HOME/pomodoro/settings.json,
    defaulting to ~/.config/pomodoro/settings.json."""
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "pomodoro" / "settings.json"


def load_settings(path: Path) -> Settings:
    """Load settings from a JSON file.

    Missing, corrupt, or invalid files yield the defaults; unknown fields are
    ignored and missing fields keep their defaults, so older/newer files
    still load.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return Settings()
    if not isinstance(data, dict):
        return Settings()
    known = {f.name for f in fields(Settings)}
    kwargs = {name: data[name] for name in known if name in data}
    try:
        settings = Settings(**kwargs)
        settings.validate()
    except (TypeError, ValueError):
        return Settings()
    return settings


def save_settings(settings: Settings, path: Path) -> None:
    """Persist settings as JSON, creating parent directories as needed."""
    settings.validate()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")


def default_log_path() -> Path:
    """XDG-compliant log path: $XDG_DATA_HOME/pomodoro/sessions.json,
    defaulting to ~/.local/share/pomodoro/sessions.json (spec §2.5)."""
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    return base / "pomodoro" / "sessions.json"


class SessionLog:
    """JSON file store for completed sessions and partial focus time."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path is not None else default_log_path()

    def load(self) -> List[SessionEntry]:
        """Read all entries; missing/corrupt files yield an empty list."""
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        if not isinstance(data, list):
            return []
        entries = []
        for item in data:
            try:
                entries.append(SessionEntry.from_dict(item))
            except (KeyError, TypeError, ValueError):
                continue  # skip malformed entries, keep the rest
        return entries

    def append(self, entry: SessionEntry) -> None:
        """Append one session and persist the log."""
        entries = self.load()
        entries.append(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps([e.to_dict() for e in entries], indent=2)
        self.path.write_text(payload, encoding="utf-8")

    def focus_sessions_by_day(self) -> Dict[str, List[SessionEntry]]:
        """Focus sessions grouped by date (days ascending, sessions by start
        time). Breaks are stored but excluded here (spec §2.5)."""
        by_day: Dict[str, List[SessionEntry]] = {}
        for entry in self.load():
            if entry.period != Period.FOCUS:
                continue
            by_day.setdefault(entry.date, []).append(entry)
        for sessions in by_day.values():
            sessions.sort(key=lambda e: e.start)
        return dict(sorted(by_day.items()))
