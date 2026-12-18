"""Pure pace and projection math for Mistral Vibe Usage."""

import calendar
from datetime import datetime, timedelta
from decimal import Decimal

__all__ = [
    "elapsed_fraction",
    "pace_per_day",
    "projected_percentage",
    "window_start",
]

_ZERO = Decimal(0)
_PROJECTION_MINIMUM_ELAPSED = Decimal("0.02")
_SECONDS_PER_DAY = Decimal(86400)
_MICROSECONDS_PER_SECOND = Decimal(1_000_000)


def _seconds(delta: timedelta) -> Decimal:
    """Return the exact number of seconds in a timedelta."""
    return (
        Decimal(delta.days * 86400 + delta.seconds)
        + Decimal(delta.microseconds) / _MICROSECONDS_PER_SECOND
    )


def window_start(
    resets_at: datetime | None, window_name: str | None
) -> datetime | None:
    """Derive a window start from its name and reset timestamp."""
    if resets_at is None or window_name is None:
        return None

    if window_name in ("month", "seat_month"):
        year = resets_at.year
        month = resets_at.month - 1
        if month == 0:
            year -= 1
            month = 12
        day = min(resets_at.day, calendar.monthrange(year, month)[1])
        return resets_at.replace(year=year, month=month, day=day)
    if window_name == "week":
        return resets_at - timedelta(days=7)
    if window_name == "5h":
        return resets_at - timedelta(hours=5)
    return None


def elapsed_fraction(
    start: datetime | None,
    reset: datetime | None,
    now: datetime | None,
) -> Decimal | None:
    """Return the elapsed portion of a window, clamped only at zero."""
    if start is None or reset is None or now is None:
        return None
    duration = _seconds(reset - start)
    if duration <= 0:
        return None
    elapsed = _seconds(now - start) / duration
    return max(_ZERO, elapsed)


def projected_percentage(
    usage_pct: Decimal | None, elapsed: Decimal | None
) -> Decimal | None:
    """Project period-end usage without clamping the result."""
    if usage_pct is None or elapsed is None or elapsed < _PROJECTION_MINIMUM_ELAPSED:
        return None
    return usage_pct / elapsed


def pace_per_day(
    used: Decimal | None,
    start: datetime | None,
    now: datetime | None,
) -> Decimal | None:
    """Return average usage per elapsed day."""
    if used is None or start is None or now is None:
        return None
    elapsed_seconds = _seconds(now - start)
    if elapsed_seconds <= 0:
        return None
    return used * _SECONDS_PER_DAY / elapsed_seconds
