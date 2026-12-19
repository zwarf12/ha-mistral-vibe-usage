"""Tests for pure calendar, pace, and projection helpers."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from custom_components.mistral_vibe_usage.helpers import (
    elapsed_fraction,
    pace_per_day,
    projected_percentage,
    window_start,
)


def dt(value: str) -> datetime:
    """Parse an ISO timestamp as an aware test datetime."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@pytest.mark.parametrize("name", ["month", "seat_month"])
def test_window_start_subtracts_one_calendar_month(name: str) -> None:
    assert window_start(dt("2027-04-01T00:00:00Z"), name) == dt("2027-03-01T00:00:00Z")


def test_window_start_clamps_non_leap_february_day() -> None:
    assert window_start(dt("2027-03-31T12:30:00Z"), "month") == dt(
        "2027-02-28T12:30:00Z"
    )


def test_window_start_clamps_leap_february_day() -> None:
    assert window_start(dt("2028-03-31T12:30:00Z"), "month") == dt(
        "2028-02-29T12:30:00Z"
    )


def test_window_start_preserves_timezone_and_time() -> None:
    reset = dt("2027-05-31T23:15:00+02:00")
    assert window_start(reset, "seat_month") == dt("2027-04-30T23:15:00+02:00")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("week", dt("2027-03-25T00:00:00Z")),
        ("5h", dt("2027-03-31T19:00:00Z")),
    ],
)
def test_window_start_fixed_duration_windows(name: str, expected: datetime) -> None:
    assert window_start(dt("2027-04-01T00:00:00Z"), name) == expected


@pytest.mark.parametrize("name", [None, "", "unknown", "day", "MONTH"])
def test_window_start_unknown_or_empty_name_returns_none(name: str | None) -> None:
    assert window_start(dt("2027-04-01T00:00:00Z"), name) is None


def test_window_start_null_reset_returns_none() -> None:
    assert window_start(None, "month") is None


def test_elapsed_fraction_half_window() -> None:
    start = dt("2027-03-01T00:00:00Z")
    reset = dt("2027-04-01T00:00:00Z")
    now = start + (reset - start) / 2
    assert elapsed_fraction(start, reset, now) == Decimal("0.5")


@pytest.mark.parametrize(
    ("start", "reset"),
    [
        (dt("2027-04-01T00:00:00Z"), dt("2027-04-01T00:00:00Z")),
        (dt("2027-04-02T00:00:00Z"), dt("2027-04-01T00:00:00Z")),
    ],
)
def test_elapsed_fraction_non_positive_duration_returns_none(
    start: datetime, reset: datetime
) -> None:
    assert elapsed_fraction(start, reset, start) is None


def test_elapsed_fraction_pre_start_is_clamped_to_zero() -> None:
    start = dt("2027-03-01T00:00:00Z")
    assert elapsed_fraction(
        start,
        dt("2027-04-01T00:00:00Z"),
        start - timedelta(days=1),
    ) == Decimal(0)


@pytest.mark.parametrize("missing_index", [0, 1, 2])
def test_elapsed_fraction_missing_datetime_returns_none(missing_index: int) -> None:
    values: list[datetime | None] = [
        dt("2027-03-01T00:00:00Z"),
        dt("2027-04-01T00:00:00Z"),
        dt("2027-03-15T00:00:00Z"),
    ]
    values[missing_index] = None
    assert elapsed_fraction(*values) is None


@pytest.mark.parametrize(
    ("usage", "elapsed"),
    [
        (None, Decimal("0.5")),
        (Decimal("60"), None),
        (Decimal("60"), Decimal("-0.1")),
        (Decimal("60"), Decimal(0)),
        (Decimal("60"), Decimal("0.019999")),
    ],
)
def test_projected_percentage_ineligible_returns_none(
    usage: Decimal | None, elapsed: Decimal | None
) -> None:
    assert projected_percentage(usage, elapsed) is None


def test_projected_percentage_exact_threshold_is_eligible() -> None:
    assert projected_percentage(Decimal("60"), Decimal("0.02")) == Decimal("3000")


def test_projected_percentage_half_elapsed() -> None:
    assert projected_percentage(Decimal("60"), Decimal("0.5")) == Decimal("120")


def test_projected_percentage_preserves_overage() -> None:
    assert projected_percentage(Decimal("125.5"), Decimal("0.5")) == Decimal("251")


def test_pace_per_day_exact_ten_days() -> None:
    start = dt("2027-03-01T00:00:00Z")
    assert pace_per_day(
        Decimal("123.456"), start, start + timedelta(days=10)
    ) == Decimal("12.3456")


def test_pace_per_day_fractional_seconds_without_float() -> None:
    start = dt("2027-03-01T00:00:00Z")
    now = start + timedelta(seconds=1, microseconds=500000)
    assert pace_per_day(Decimal("1"), start, now) == Decimal("57600")


def test_pace_per_day_fractional_day() -> None:
    start = dt("2027-03-01T00:00:00Z")
    assert pace_per_day(Decimal("15"), start, start + timedelta(hours=18)) == Decimal(
        "20"
    )


@pytest.mark.parametrize("elapsed", [timedelta(0), timedelta(seconds=-1)])
def test_pace_per_day_non_positive_elapsed_returns_none(elapsed: timedelta) -> None:
    start = dt("2027-03-01T00:00:00Z")
    assert pace_per_day(Decimal("15"), start, start + elapsed) is None


@pytest.mark.parametrize("missing_index", [0, 1, 2])
def test_pace_per_day_missing_value_returns_none(missing_index: int) -> None:
    start = dt("2027-03-01T00:00:00Z")
    values: list[Any] = [Decimal("15"), start, start + timedelta(days=1)]
    values[missing_index] = None
    assert pace_per_day(*values) is None
