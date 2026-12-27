"""Pure countdown formatting helpers."""
from __future__ import annotations

import math


def format_clock(total_seconds: float) -> str:
    """Format seconds as 'MM:SS', rounding up so a fresh 25 min shows 25:00."""
    total = max(0, math.ceil(total_seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


HIDDEN_TIME_TEXT = "--:--"


def format_display(remaining_seconds: float, hide: bool) -> str:
    """Countdown text; hidden as '--:--' while the timer keeps running."""
    return HIDDEN_TIME_TEXT if hide else format_clock(remaining_seconds)
