"""Sensor entities and deterministic budget derivations."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, DecimalException
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import MAX_LENGTH_STATE_STATE, PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MistralConfigEntry, get_device_info
from .api import BudgetDetail, BudgetWindow, UsageData, VibeAnalyticsDay
from .coordinator import AdminData, MistralAdminCoordinator, MistralCoordinator
from .helpers import (
    elapsed_fraction,
    pace_per_day,
    projected_percentage,
    window_start,
)

PARALLEL_UPDATES = 0
MONETARY = getattr(SensorDeviceClass, "MONETARY", None)

_HUNDRED = Decimal(100)
_SECONDS_PER_DAY = 86400
# Conservative product limit: numeric magnitudes must be strictly below 1e15.
_MAX_ABS_NUMBER = 10**15
_MAX_ABS_FLOAT = 1e15
_MAX_ABS_DECIMAL = Decimal(10**15)

BudgetGetter = Callable[[UsageData | None], BudgetDetail | None]
Derivation = Callable[[UsageData | None, BudgetDetail | None], Any]


@dataclass(frozen=True, kw_only=True)
class MistralSensorEntityDescription(SensorEntityDescription):
    """Describe a sensor whose value is derived from coordinator data."""

    value_fn: Callable[[Any], Any]
    unit_fn: Callable[[Any], str | None] | None = None
    attributes_fn: Callable[[Any], dict[str, Any] | None] | None = None
    last_reset_fn: Callable[[Any], datetime | None] | None = None


@dataclass(frozen=True, slots=True)
class PeriodContext:
    """A unique, unexpired monthly period used for pace and projection."""

    window: BudgetWindow
    start: datetime
    reset_at: datetime


def _finite_value(value: Any) -> Any:
    """Reject numeric values HA cannot validate or serialize safely."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return value
    if isinstance(value, int):
        if abs(value) >= _MAX_ABS_NUMBER:
            return None
    elif isinstance(value, float):
        if not math.isfinite(value) or abs(value) >= _MAX_ABS_FLOAT:
            return None
    else:
        if not value.is_finite():
            return None
        try:
            converted = float(value)
        except (DecimalException, OverflowError, TypeError, ValueError):
            return None
        if not math.isfinite(converted):
            return None
        # Magnitude is checked against the Decimal itself: float() rounds, so
        # e.g. Decimal("999999999999999.99") must not be rejected via 1e15.
        if value.copy_abs() >= _MAX_ABS_DECIMAL:
            return None
    try:
        return value if len(str(value)) <= MAX_LENGTH_STATE_STATE else None
    except (DecimalException, OverflowError, TypeError, ValueError):
        return None


def _finite_decimal(value: Any) -> Decimal | None:
    """Convert a numeric value to a finite Decimal, or return None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (DecimalException, TypeError, ValueError, OverflowError):
        return None
    if not parsed.is_finite():
        return None
    safe = _finite_value(parsed)
    return safe if isinstance(safe, Decimal) else None


def _valid_currency(value: Any) -> str | None:
    """Return a syntactically valid ISO-4217-style currency code."""
    if not isinstance(value, str) or len(value) != 3:
        return None
    return value if all("A" <= char <= "Z" for char in value) else None


def _currency(budget: BudgetDetail | None) -> str | None:
    """Return a valid budget currency without propagating malformed data."""
    return _valid_currency(None if budget is None else budget.currency)


def _usable(budget: BudgetDetail | None) -> bool:
    """Return whether the API marked this detail as a usable allowance."""
    return budget is not None and budget.usable


def get_vibe_budget(data: UsageData | None) -> BudgetDetail | None:
    """Return the optional Vibe budget from a primary snapshot."""
    if data is None or data.budget is None:
        return None
    return data.budget.vibe_budget


def get_api_budget(data: UsageData | None) -> BudgetDetail | None:
    """Return the optional API budget from a primary snapshot."""
    if data is None or data.budget is None:
        return None
    return data.budget.api_budget


def _unique_window(
    budget: BudgetDetail | None, names: tuple[str, ...]
) -> BudgetWindow | None:
    """Return one named window, rejecting absent and ambiguous matches."""
    if budget is None:
        return None
    matches = [
        window
        for window in budget.windows or ()
        if window is not None and window.name in names
    ]
    return matches[0] if len(matches) == 1 else None


def _matching_period_window(
    budget: BudgetDetail | None,
) -> BudgetWindow | None:
    """Return the unique month/seat_month window matching the top reset."""
    if budget is None or budget.reset_at is None:
        return None
    matches = [
        window
        for window in budget.windows or ()
        if window is not None
        and window.name in ("month", "seat_month")
        and window.resets_at == budget.reset_at
    ]
    return matches[0] if len(matches) == 1 else None


def _window_start(
    window: BudgetWindow | None, reset_at: datetime | None
) -> datetime | None:
    """Safely derive a start for a known window."""
    if window is None or reset_at is None:
        return None
    try:
        return window_start(reset_at, window.name)
    except (OverflowError, ValueError):
        return None


def get_period_context(
    data: UsageData | None, budget: BudgetDetail | None
) -> PeriodContext | None:
    """Return a unique matching monthly period only while it is unexpired."""
    window = _matching_period_window(budget)
    if window is None or budget is None or data is None:
        return None
    reset_at = budget.reset_at
    fetched_at = data.fetched_at
    if reset_at is None or fetched_at is None:
        return None
    try:
        if fetched_at >= reset_at:
            return None
    except TypeError:
        return None
    start = _window_start(window, reset_at)
    if start is None:
        return None
    return PeriodContext(window=window, start=start, reset_at=reset_at)


def _period_start(
    data: UsageData | None, budget: BudgetDetail | None
) -> datetime | None:
    """Return the known matching period start, including for expired periods."""
    del data
    if budget is None:
        return None
    return _window_start(_matching_period_window(budget), budget.reset_at)


def _period_attributes(
    data: UsageData | None, budget: BudgetDetail | None
) -> dict[str, Any] | None:
    """Expose counts_for only when the matching period is unambiguous."""
    del data
    window = _matching_period_window(budget)
    if window is None or window.counts_for is None:
        return None
    return {"counts_for": window.counts_for}


def _usage_percentage(data: UsageData | None, budget: BudgetDetail | None) -> Any:
    """Return unclamped top-level usage for a usable allowance."""
    del data
    if not _usable(budget):
        return None
    return _finite_value(budget.usage_percentage)


def _window_usage_percentage(
    data: UsageData | None,
    budget: BudgetDetail | None,
    window_name: str,
) -> Any:
    """Return usage from one unique named window for a usable allowance."""
    del data
    if not _usable(budget):
        return None
    window = _unique_window(budget, (window_name,))
    if window is None:
        return None
    return _finite_value(window.usage_percentage)


def _budget_used(data: UsageData | None, budget: BudgetDetail | None) -> Decimal | None:
    """Prefer raw matching-window usage, then derive it from top-level data."""
    del data
    if not _usable(budget) or _currency(budget) is None:
        return None
    window = _matching_period_window(budget)
    if window is not None and window.used is not None:
        return _finite_decimal(window.used)

    initial_budget = _finite_decimal(budget.initial_budget)
    usage_percentage = _finite_decimal(budget.usage_percentage)
    if initial_budget is None or usage_percentage is None:
        return None
    try:
        used = initial_budget * usage_percentage / _HUNDRED
    except DecimalException:
        return None
    return _finite_decimal(used)


def _budget_limit(
    data: UsageData | None, budget: BudgetDetail | None
) -> Decimal | None:
    """Prefer a matching window amount, then use the top-level allowance."""
    del data
    if not _usable(budget) or _currency(budget) is None:
        return None
    window = _matching_period_window(budget)
    if window is not None and window.amount is not None:
        return _finite_decimal(window.amount)
    return _finite_decimal(budget.initial_budget)


def _budget_remaining(
    data: UsageData | None, budget: BudgetDetail | None
) -> Decimal | None:
    """Return limit minus used without clamping PAYG overage."""
    limit = _budget_limit(data, budget)
    used = _budget_used(data, budget)
    if limit is None or used is None:
        return None
    try:
        remaining = limit - used
    except DecimalException:
        return None
    return _finite_decimal(remaining)


def _currency_unit(data: UsageData | None, budget: BudgetDetail | None) -> str | None:
    """Return the budget's ISO currency when present."""
    del data
    return _currency(budget)


def _pace_unit(data: UsageData | None, budget: BudgetDetail | None) -> str | None:
    """Return a dynamic monetary-per-day unit."""
    currency = _currency_unit(data, budget)
    return None if currency is None else f"{currency}/d"


def _reset_at(data: UsageData | None, budget: BudgetDetail | None) -> datetime | None:
    """Return only a tz-aware reset timestamp for HA TIMESTAMP sensors."""
    del data
    if budget is None or not isinstance(budget.reset_at, datetime):
        return None
    reset_at = budget.reset_at
    try:
        if reset_at.tzinfo is None or reset_at.utcoffset() is None:
            return None
    except (TypeError, ValueError):
        return None
    return reset_at


def _days_until_reset(
    data: UsageData | None, budget: BudgetDetail | None
) -> float | None:
    """Return non-negative days remaining using fetched_at as now."""
    reset_at = _reset_at(data, budget)
    if reset_at is None or data is None or data.fetched_at is None:
        return None
    try:
        seconds = (reset_at - data.fetched_at).total_seconds()
    except (OverflowError, TypeError, ValueError):
        return None
    if not math.isfinite(seconds):
        return None
    return max(0.0, seconds / _SECONDS_PER_DAY)


def _pace_value(data: UsageData | None, budget: BudgetDetail | None) -> Decimal | None:
    """Return monetary pace for a unique, unexpired matching period."""
    context = get_period_context(data, budget)
    if context is None or data is None:
        return None
    used = _budget_used(data, budget)
    if used is None:
        return None
    try:
        value = pace_per_day(used, context.start, data.fetched_at)
    except (DecimalException, OverflowError, TypeError, ValueError):
        return None
    return _finite_decimal(value)


def get_projected_percentage(
    data: UsageData | None, budget: BudgetDetail | None
) -> Decimal | None:
    """Return the shared unclamped projection for sensors and binary sensors."""
    if not _usable(budget):
        return None
    context = get_period_context(data, budget)
    if context is None or data is None:
        return None
    usage_percentage = _finite_decimal(budget.usage_percentage)
    if usage_percentage is None:
        return None
    try:
        elapsed = elapsed_fraction(context.start, context.reset_at, data.fetched_at)
        value = projected_percentage(usage_percentage, elapsed)
    except (DecimalException, OverflowError, TypeError, ValueError):
        return None
    return _finite_decimal(value)


def _present_string(value: Any) -> str | None:
    """Treat null, empty, and whitespace-only labels as unavailable."""
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def _plan_name(data: UsageData | None) -> str | None:
    """Return whoami's plan name with subscription fallback."""
    if data is None:
        return None
    plan_name = _present_string(getattr(data.whoami, "plan_name", None))
    if plan_name is not None:
        return plan_name
    return _present_string(getattr(data.subscription, "plan_name", None))


def _organization_name(data: UsageData | None) -> str | None:
    """Return the optional organization name."""
    if data is None:
        return None
    return _present_string(getattr(data.whoami, "organization_name", None))


def _latest_analytics_day(data: AdminData | None) -> VibeAnalyticsDay | None:
    """Return the latest dated analytics row, if any."""
    if data is None:
        return None
    days = [
        day
        for day in data.analytics or ()
        if day is not None and getattr(day, "day", None) is not None
    ]
    if not days:
        return None
    try:
        return max(days, key=lambda day: day.day)
    except TypeError:
        return None


def _admin_requests_per_second(data: AdminData | None) -> Any:
    """Return the optional Admin request rate, preserving zero."""
    if data is None:
        return None
    return _finite_value(getattr(data.rate_limit, "requests_per_second", None))


def _admin_day_value(field_name: str) -> Callable[[AdminData | None], Any]:
    """Build a latest-day numeric value function."""

    def value(data: AdminData | None) -> Any:
        day = _latest_analytics_day(data)
        if day is None:
            return None
        return _finite_value(getattr(day, field_name, None))

    return value


def _analytics_day_attributes(
    data: AdminData | None,
) -> dict[str, str] | None:
    """Identify the day used by latest-day analytics sensors."""
    day = _latest_analytics_day(data)
    if day is None:
        return None
    return {"analytics_day": day.day.isoformat()}


def _derived(getter: BudgetGetter, derivation: Derivation) -> Callable[[Any], Any]:
    """Bind a budget getter and pure derivation into an entity callback."""

    def value(data: UsageData | None) -> Any:
        return derivation(data, getter(data))

    return value


def _window_derivation(getter: BudgetGetter, window_name: str) -> Callable[[Any], Any]:
    """Bind a Vibe window name into a usage callback."""

    def value(data: UsageData | None) -> Any:
        return _window_usage_percentage(data, getter(data), window_name)

    return value


def _budget_descriptions(
    prefix: str, getter: BudgetGetter
) -> tuple[MistralSensorEntityDescription, ...]:
    """Build the eight mirrored sensors for one budget kind."""
    usage_key = f"{prefix}_usage_percentage"
    used_key = f"{prefix}_budget_used"
    remaining_key = f"{prefix}_budget_remaining"
    limit_key = f"{prefix}_budget_limit"
    reset_key = f"{prefix}_reset_at"
    days_key = f"{prefix}_days_until_reset"
    pace_key = f"{prefix}_pace_per_day"
    projected_key = f"{prefix}_projected_percentage"

    return (
        MistralSensorEntityDescription(
            key=usage_key,
            translation_key=usage_key,
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=2,
            value_fn=_derived(getter, _usage_percentage),
            attributes_fn=_derived(getter, _period_attributes),
        ),
        MistralSensorEntityDescription(
            key=used_key,
            translation_key=used_key,
            device_class=MONETARY,
            state_class=(SensorStateClass.TOTAL if MONETARY is not None else None),
            suggested_display_precision=2,
            value_fn=_derived(getter, _budget_used),
            unit_fn=_derived(getter, _currency_unit),
            last_reset_fn=_derived(getter, _period_start),
        ),
        MistralSensorEntityDescription(
            key=remaining_key,
            translation_key=remaining_key,
            device_class=MONETARY,
            suggested_display_precision=2,
            value_fn=_derived(getter, _budget_remaining),
            unit_fn=_derived(getter, _currency_unit),
        ),
        MistralSensorEntityDescription(
            key=limit_key,
            translation_key=limit_key,
            device_class=MONETARY,
            suggested_display_precision=2,
            value_fn=_derived(getter, _budget_limit),
            unit_fn=_derived(getter, _currency_unit),
        ),
        MistralSensorEntityDescription(
            key=reset_key,
            translation_key=reset_key,
            device_class=SensorDeviceClass.TIMESTAMP,
            value_fn=_derived(getter, _reset_at),
        ),
        MistralSensorEntityDescription(
            key=days_key,
            translation_key=days_key,
            native_unit_of_measurement="d",
            suggested_display_precision=1,
            value_fn=_derived(getter, _days_until_reset),
        ),
        MistralSensorEntityDescription(
            key=pace_key,
            translation_key=pace_key,
            suggested_display_precision=2,
            value_fn=_derived(getter, _pace_value),
            unit_fn=_derived(getter, _pace_unit),
        ),
        MistralSensorEntityDescription(
            key=projected_key,
            translation_key=projected_key,
            native_unit_of_measurement=PERCENTAGE,
            suggested_display_precision=2,
            value_fn=_derived(getter, get_projected_percentage),
        ),
    )


PRIMARY_SENSOR_DESCRIPTIONS: tuple[MistralSensorEntityDescription, ...] = (
    *_budget_descriptions("vibe", get_vibe_budget),
    *_budget_descriptions("api", get_api_budget),
    MistralSensorEntityDescription(
        key="vibe_week_usage_percentage",
        translation_key="vibe_week_usage_percentage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=_window_derivation(get_vibe_budget, "week"),
    ),
    MistralSensorEntityDescription(
        key="vibe_5h_usage_percentage",
        translation_key="vibe_5h_usage_percentage",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=_window_derivation(get_vibe_budget, "5h"),
    ),
    MistralSensorEntityDescription(
        key="plan_name",
        translation_key="plan_name",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_plan_name,
    ),
    MistralSensorEntityDescription(
        key="organization_name",
        translation_key="organization_name",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_organization_name,
    ),
)

ADMIN_SENSOR_DESCRIPTIONS: tuple[MistralSensorEntityDescription, ...] = (
    MistralSensorEntityDescription(
        key="admin_requests_per_second",
        translation_key="admin_requests_per_second",
        native_unit_of_measurement="req/s",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_admin_requests_per_second,
    ),
    MistralSensorEntityDescription(
        key="admin_vibe_tokens_input",
        translation_key="admin_vibe_tokens_input",
        native_unit_of_measurement="tokens",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_admin_day_value("input_tokens"),
        attributes_fn=_analytics_day_attributes,
    ),
    MistralSensorEntityDescription(
        key="admin_vibe_tokens_output",
        translation_key="admin_vibe_tokens_output",
        native_unit_of_measurement="tokens",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_admin_day_value("output_tokens"),
        attributes_fn=_analytics_day_attributes,
    ),
    MistralSensorEntityDescription(
        key="admin_vibe_tokens_cached",
        translation_key="admin_vibe_tokens_cached",
        native_unit_of_measurement="tokens",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_admin_day_value("cached_tokens"),
        attributes_fn=_analytics_day_attributes,
    ),
    MistralSensorEntityDescription(
        key="admin_vibe_sessions",
        translation_key="admin_vibe_sessions",
        native_unit_of_measurement="sessions",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_admin_day_value("sessions"),
    ),
)


class MistralSensor(CoordinatorEntity, SensorEntity):
    """A sensor derived from a primary or Admin coordinator snapshot."""

    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"counts_for", "analytics_day"})
    entity_description: MistralSensorEntityDescription

    def __init__(
        self,
        coordinator: MistralCoordinator | MistralAdminCoordinator,
        description: MistralSensorEntityDescription,
        customer_id: str,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize entity identity and its coordinator."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{customer_id}_{description.key}"
        self._attr_device_info = device_info

    def _value(self) -> Any:
        """Return a finite, HA-valid derived value, or None when unavailable."""
        data = self.coordinator.data
        if data is None:
            return None
        value = self.entity_description.value_fn(data)
        if isinstance(value, str) and len(value) > MAX_LENGTH_STATE_STATE:
            return None
        return _finite_value(value)

    @property
    def available(self) -> bool:
        """Return true only for a successful snapshot with a real value."""
        if not (super().available and self._value() is not None):
            return False
        if (
            MONETARY is not None
            and self.entity_description.last_reset_fn is not None
            and self.last_reset is None
        ):
            return False
        return True

    @property
    def native_value(self) -> Any:
        """Return the current derived value."""
        return self._value()

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return a dynamic unit when supplied, otherwise the static unit."""
        data = self.coordinator.data
        if data is not None and self.entity_description.unit_fn is not None:
            return self.entity_description.unit_fn(data)
        return self.entity_description.native_unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return optional derivation metadata."""
        data = self.coordinator.data
        if data is None or self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(data)

    @property
    def last_reset(self) -> datetime | None:
        """Return the dynamic or static reset used by total monetary sensors."""
        if self.entity_description.last_reset_fn is None:
            return self.entity_description.last_reset
        data = self.coordinator.data
        if data is None or MONETARY is None:
            return None
        reset = self.entity_description.last_reset_fn(data)
        if not isinstance(reset, datetime):
            return None
        try:
            if reset.tzinfo is None or reset.utcoffset() is None:
                return None
        except (TypeError, ValueError, OverflowError):
            return None
        return reset


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MistralConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create exactly 20 primary and, when configured, five Admin sensors."""
    del hass
    runtime = entry.runtime_data
    data = runtime.coordinator.data
    if data is None:
        return
    customer_id = data.whoami.customer_id
    device_info = get_device_info(entry, customer_id)

    entities = [
        MistralSensor(runtime.coordinator, description, customer_id, device_info)
        for description in PRIMARY_SENSOR_DESCRIPTIONS
    ]
    if runtime.admin_coordinator is not None:
        entities.extend(
            MistralSensor(
                runtime.admin_coordinator,
                description,
                customer_id,
                device_info,
            )
            for description in ADMIN_SENSOR_DESCRIPTIONS
        )
    async_add_entities(entities)
