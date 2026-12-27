"""Notification sound fallback chain."""
from __future__ import annotations

import os
import shutil
import subprocess
from typing import Callable, Optional


SOUND_CANDIDATES = [
    (["canberra-gtk-play", "-i", "bell"], None),
    (["paplay", "/usr/share/sounds/freedesktop/stereo/bell.oga"],
     "/usr/share/sounds/freedesktop/stereo/bell.oga"),
    (["aplay", "/usr/share/sounds/freedesktop/stereo/bell.wav"],
     "/usr/share/sounds/freedesktop/stereo/bell.wav"),
]


def play_notification_sound(
    bell: Optional[Callable[[], None]] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
    runner: Callable = subprocess.run,
    file_exists: Callable[[str], bool] = os.path.exists,
) -> Optional[str]:
    """Play the end-of-period sound using the first working candidate.

    Returns the command name that played the sound, or None when the bell
    fallback was used. All collaborators are injectable for testing.
    """
    for argv, required_file in SOUND_CANDIDATES:
        if which(argv[0]) is None:
            continue
        if required_file is not None and not file_exists(required_file):
            continue
        try:
            result = runner(argv, capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if getattr(result, "returncode", 0) == 0:
            return argv[0]
    if bell is not None:
        bell()
    return None
