"""Full-entry sensor tests and coordinator/entity regression matrices."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from conftest import (
    ADMIN_KEY,
    ADMIN_SENSOR_KEYS,
    BINARY_SENSOR_KEYS,
    CUSTOMER_ID,
    PRIMARY_KEY,
    PRIMARY_SENSOR_KEYS,
)
from homeassistant import config_entries
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_API_KEY,
    CONF_SCAN_INTERVAL,
    STATE_UNAVAILABLE,
    EntityCategory,
)
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mistral_vibe_usage import _async_legacy_reload_entry
from custom_components.mistral_vibe_usage.api import (
    AdminRateLimit,
    MistralAdminAuthError,
    MistralAuthError,
    MistralClient,
    MistralConnectionError,
    MistralError,
    MistralPermissionError,
    MistralRateLimitError,
    MistralResponseError,
    UsageData,
    VibeAnalyticsDay,
    parse_budget,
    parse_subscription,
    parse_whoami,
)
from custom_components.mistral_vibe_usage.binary_sensor import (
    BINARY_SENSOR_DESCRIPTIONS,
    MistralBinarySensor,
)
from custom_components.mistral_vibe_usage.const import (
    CONF_ADMIN_API_KEY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from custom_components.mistral_vibe_usage.coordinator import (
    ADMIN_UPDATE_INTERVAL,
    AdminData,
    MistralAdminCoordinator,
    MistralCoordinator,
    _CompatUpdateFailed,
    _sanitize_retry_after,
)
from custom_components.mistral_vibe_usage.sensor import (
    ADMIN_SENSOR_DESCRIPTIONS,
    PRIMARY_SENSOR_DESCRIPTIONS,
    MistralSensor,
)

UTC = timezone.utc
NOW = datetime(2027, 2, 15, tzinfo=UTC)
RESET = datetime(2027, 3, 1, tzinfo=UTC)
MONTH_START = datetime(2027, 2, 1, tzinfo=UTC)


@pytest.fixture
def setup_integration(
    hass: Any,
    freezer: Any,
    register_primary_responses: Any,
    register_admin_responses: Any,
) -> Any:
    """Set up a real config entry with frozen time and mocked HTTP."""

    async def setup(
        entry: MockConfigEntry,
        *,
        admin: bool = False,
        primary: dict[str, Any] | None = None,
        admin_options: dict[str, Any] | None = None,
    ) -> MockConfigEntry:
        freezer.move_to(NOW)
        entry.add_to_hass(hass)
        register_primary_responses(**(primary or {}))
        if admin:
            register_admin_responses(**(admin_options or {}))
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        return entry

    return setup


@pytest.fixture
def usage_data_factory(
    whoami_payload: dict[str, Any],
    subscription_payload: dict[str, Any],
    budget_payload: dict[str, Any],
) -> Any:
    """Build deterministic UsageData directly for focused entity tests."""

    def factory(payload: dict[str, Any] | None = None) -> UsageData:
        selected_budget = budget_payload if payload is None else payload
        return UsageData(
            whoami=parse_whoami(deepcopy(whoami_payload)),
            subscription=parse_subscription(deepcopy(subscription_payload)),
            budget=parse_budget(deepcopy(selected_budget)),
            fetched_at=NOW,
        )

    return factory


def make_sensor(key: str, data: UsageData) -> MistralSensor:
    """Build an unregistered entity while supplying HA's platform context."""
    description = next(item for item in PRIMARY_SENSOR_DESCRIPTIONS if item.key == key)
    coordinator = SimpleNamespace(data=data, last_update_success=True)
    entity = MistralSensor(
        coordinator,  # type: ignore[arg-type]
        description,
        CUSTOMER_ID,
        DeviceInfo(identifiers={(DOMAIN, CUSTOMER_ID)}),
    )
    entity.entity_id = f"sensor.{key}"
    entity.platform = SimpleNamespace(
        platform_name=DOMAIN,
        domain="sensor",
        default_language_platform_translations={},
        component_translations={},
    )
    return entity


def make_binary_sensor(key: str, data: UsageData) -> MistralBinarySensor:
    """Build an unregistered binary entity around deterministic UsageData."""
    description = next(item for item in BINARY_SENSOR_DESCRIPTIONS if item.key == key)
    coordinator = SimpleNamespace(data=data, last_update_success=True)
    entity = MistralBinarySensor(
        coordinator,  # type: ignore[arg-type]
        description,
        CUSTOMER_ID,
        DeviceInfo(identifiers={(DOMAIN, CUSTOMER_ID)}),
    )
    entity.entity_id = f"binary_sensor.{key}"
    return entity


def registry_entries(hass: Any, entry: MockConfigEntry) -> list[Any]:
    """Return all registry entities belonging to one config entry."""
    return er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)


def assert_entity_keys(hass: Any, entry: MockConfigEntry, *, admin: bool) -> list[Any]:
    """Assert exact entity count and customer-scoped unique IDs."""
    entries = registry_entries(hass, entry)
    expected_keys = PRIMARY_SENSOR_KEYS | BINARY_SENSOR_KEYS
    if admin:
        expected_keys |= ADMIN_SENSOR_KEYS
    expected_unique_ids = {f"{CUSTOMER_ID}_{key}" for key in expected_keys}
    assert len(entries) == len(expected_keys) == (28 if admin else 23)
    assert {item.unique_id for item in entries} == expected_unique_ids
    return entries


def get_entity_id(
    hass: Any, entry: MockConfigEntry, key: str, platform: str = "sensor"
) -> str:
    """Resolve an entity ID through its registry unique ID."""
    del entry
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{CUSTOMER_ID}_{key}"
    )
    assert entity_id is not None
    return entity_id


def get_state(
    hass: Any, entry: MockConfigEntry, key: str, platform: str = "sensor"
) -> Any:
    """Return a present HA state for a registry entity."""
    state = hass.states.get(get_entity_id(hass, entry, key, platform))
    assert state is not None
    return state


def assert_shared_device(hass: Any, entry: MockConfigEntry, entries: list[Any]) -> None:
    """Assert all primary, binary, and Admin entities share one service device."""
    device_ids = {item.device_id for item in entries}
    assert len(device_ids) == 1
    assert None not in device_ids
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1
    device = devices[0]
    assert device.id in device_ids
    assert device.identifiers == {(DOMAIN, CUSTOMER_ID)}
    assert device.manufacturer == "Mistral AI"
    assert device.name == "Test Org"
    assert device.entry_type is DeviceEntryType.SERVICE
    assert device.configuration_url == "https://console.mistral.ai/"


def primary_reauth_flows(hass: Any) -> list[Any]:
    """Return active primary reauthentication flows without exposing entry data."""
    active = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    return [
        flow
        for flow in active
        if flow["context"].get("source") == config_entries.SOURCE_REAUTH
    ]


def assert_no_reauth(hass: Any) -> None:
    """Assert no primary reauthentication flow was started."""
    no_reauth_ok = not primary_reauth_flows(hass)
    assert no_reauth_ok


def assert_primary_healthy(hass: Any, entry: MockConfigEntry) -> None:
    """Assert primary values remain healthy during optional Admin failures."""
    assert get_state(hass, entry, "vibe_usage_percentage").state == "30.864"
    assert get_state(hass, entry, "plan_name").state == "Vibe Individual"
    assert get_state(hass, entry, "organization_name").state == "Test Org"


async def test_full_entry_without_admin_has_23_entities_and_exact_states(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
) -> None:
    entry = config_entry_factory()
    await setup_integration(entry)

    runtime = entry.runtime_data
    assert isinstance(runtime.client, MistralClient)
    assert runtime.admin_coordinator is None
    assert isinstance(runtime.coordinator.data, UsageData)
    assert runtime.coordinator.data.fetched_at == NOW
    assert runtime.coordinator.data.fetched_at.tzinfo is not None
    assert runtime.coordinator.data.budget.vibe_budget.initial_budget == Decimal(
        "400.00"
    )
    assert runtime.coordinator.update_interval == timedelta(
        seconds=DEFAULT_SCAN_INTERVAL
    )

    entries = assert_entity_keys(hass, entry, admin=False)
    assert_shared_device(hass, entry, entries)
    assert len(aioclient_mock.mock_calls) == 3
    assert all("/v1/admin" not in str(call[1]) for call in aioclient_mock.mock_calls)

    usage = get_state(hass, entry, "vibe_usage_percentage")
    assert usage.state == "30.864"
    assert usage.state != "30.86"
    assert usage.attributes["unit_of_measurement"] == "%"
    assert usage.attributes["state_class"] == "measurement"
    assert usage.attributes["counts_for"] == "customer"

    used = get_state(hass, entry, "vibe_budget_used")
    assert used.state == "123.456"
    assert used.attributes["unit_of_measurement"] == "EUR"
    assert used.attributes["device_class"] == "monetary"
    assert used.attributes["state_class"] == "total"
    assert used.attributes["last_reset"] == "2027-02-01T00:00:00+00:00"

    remaining = get_state(hass, entry, "vibe_budget_remaining")
    assert remaining.state == "276.544"
    assert remaining.attributes["unit_of_measurement"] == "EUR"
    assert remaining.attributes["device_class"] == "monetary"
    limit = get_state(hass, entry, "vibe_budget_limit")
    assert limit.state == "400.00"
    assert limit.attributes["unit_of_measurement"] == "EUR"

    reset = get_state(hass, entry, "vibe_reset_at")
    assert reset.state == "2027-03-01T00:00:00+00:00"
    assert reset.attributes["device_class"] == "timestamp"
    days = get_state(hass, entry, "vibe_days_until_reset")
    assert days.state == "14.0"
    assert days.attributes["unit_of_measurement"] == "d"

    api_usage = get_state(hass, entry, "api_usage_percentage")
    assert api_usage.state != STATE_UNAVAILABLE
    assert Decimal(api_usage.state) == Decimal(0)
    assert get_state(hass, entry, "api_budget_used").state == "0.00"
    assert get_state(hass, entry, "api_budget_limit").state == "40.00"

    elapsed = Decimal("0.5")
    expected_projection = Decimal("30.864") / elapsed
    expected_pace = Decimal("123.456") / Decimal(14)
    projection = get_state(hass, entry, "vibe_projected_percentage")
    pace = get_state(hass, entry, "vibe_pace_per_day")
    assert float(projection.state) == pytest.approx(float(expected_projection))
    assert float(pace.state) == pytest.approx(float(expected_pace))
    assert pace.attributes["unit_of_measurement"] == "EUR/d"
    for state in (days, pace, projection):
        assert "state_class" not in state.attributes

    assert get_state(hass, entry, "plan_name").state == "Vibe Individual"
    assert get_state(hass, entry, "organization_name").state == "Test Org"
    registry = er.async_get(hass)
    for key in ("plan_name", "organization_name"):
        registry_entry = registry.async_get(get_entity_id(hass, entry, key))
        assert registry_entry.entity_category is EntityCategory.DIAGNOSTIC

    assert get_state(hass, entry, "vibe_payg", "binary_sensor").state == "off"
    assert get_state(hass, entry, "api_payg", "binary_sensor").state == "off"
    assert get_state(hass, entry, "vibe_over_pace", "binary_sensor").state == "off"
    assert (
        get_state(hass, entry, "vibe_week_usage_percentage").state == STATE_UNAVAILABLE
    )
    assert get_state(hass, entry, "vibe_5h_usage_percentage").state == STATE_UNAVAILABLE


async def test_full_entry_with_admin_has_28_entities_and_latest_day_values(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
) -> None:
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )
    await setup_integration(entry, admin=True)

    runtime = entry.runtime_data
    assert runtime.admin_coordinator is not None
    assert runtime.admin_coordinator.update_interval == ADMIN_UPDATE_INTERVAL
    entries = assert_entity_keys(hass, entry, admin=True)
    assert_shared_device(hass, entry, entries)
    assert len(aioclient_mock.mock_calls) == 5
    assert_primary_healthy(hass, entry)

    expected_admin_states = {
        "admin_requests_per_second": "12",
        "admin_vibe_tokens_input": "20",
        "admin_vibe_tokens_output": "30",
        "admin_vibe_tokens_cached": "10",
        "admin_vibe_sessions": "4",
    }
    registry = er.async_get(hass)
    primary_device_id = registry.async_get(
        get_entity_id(hass, entry, "plan_name")
    ).device_id
    for key, expected in expected_admin_states.items():
        state = get_state(hass, entry, key)
        assert state.state == expected
        registry_entry = registry.async_get(get_entity_id(hass, entry, key))
        assert registry_entry.entity_category is EntityCategory.DIAGNOSTIC
        assert registry_entry.device_id == primary_device_id

    for key in (
        "admin_vibe_tokens_input",
        "admin_vibe_tokens_output",
        "admin_vibe_tokens_cached",
    ):
        assert get_state(hass, entry, key).attributes["analytics_day"] == "2027-02-13"
    assert_no_reauth(hass)


async def test_budget_403_degrades_budget_entities_but_keeps_entry_loaded(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
) -> None:
    entry = config_entry_factory()
    await setup_integration(entry, primary={"budget": {"status": 403}})

    data = entry.runtime_data.coordinator.data
    assert data.budget is None
    assert data.budget_permission_denied is True
    assert_entity_keys(hass, entry, admin=False)
    for key in PRIMARY_SENSOR_KEYS - {"plan_name", "organization_name"}:
        assert get_state(hass, entry, key).state == STATE_UNAVAILABLE, key
    assert get_state(hass, entry, "plan_name").state == "Vibe Individual"
    assert get_state(hass, entry, "organization_name").state == "Test Org"
    assert get_state(hass, entry, "vibe_payg", "binary_sensor").state == "off"
    assert get_state(hass, entry, "api_payg", "binary_sensor").state == "off"
    assert (
        get_state(hass, entry, "vibe_over_pace", "binary_sensor").state
        == STATE_UNAVAILABLE
    )
    assert_no_reauth(hass)


@pytest.mark.parametrize("status", [401, 500])
async def test_admin_initial_failure_is_isolated_from_primary(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    status: int,
) -> None:
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )
    await setup_integration(
        entry,
        admin=True,
        admin_options={"rate_limit": {"status": status}},
    )

    assert_primary_healthy(hass, entry)
    assert_entity_keys(hass, entry, admin=True)
    admin_coordinator = entry.runtime_data.admin_coordinator
    assert admin_coordinator is not None
    assert admin_coordinator.data is None
    assert admin_coordinator.last_update_success is False
    for key in ADMIN_SENSOR_KEYS:
        assert get_state(hass, entry, key).state == STATE_UNAVAILABLE
    assert_no_reauth(hass)


@pytest.mark.parametrize(
    ("retry_after", "expected_seconds"),
    [("86400", 86400), ("1", 60), ("invalid", 21600)],
    ids=["maximum", "minimum", "invalid"],
)
async def test_admin_first_refresh_429_sanitizes_initial_interval(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    retry_after: str,
    expected_seconds: int,
) -> None:
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )
    await setup_integration(
        entry,
        admin=True,
        admin_options={
            "rate_limit": {
                "status": 429,
                "headers": {"Retry-After": retry_after},
            }
        },
    )

    admin_coordinator = entry.runtime_data.admin_coordinator
    assert admin_coordinator is not None
    assert admin_coordinator.update_interval == timedelta(seconds=expected_seconds)
    assert_primary_healthy(hass, entry)
    for key in ADMIN_SENSOR_KEYS:
        assert get_state(hass, entry, key).state == STATE_UNAVAILABLE
    assert_no_reauth(hass)


async def test_admin_refresh_recovery_restores_six_hour_interval(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    register_admin_responses: Any,
) -> None:
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )
    await setup_integration(
        entry,
        admin=True,
        admin_options={"rate_limit": {"status": 429, "headers": {"Retry-After": "1"}}},
    )
    admin_coordinator = entry.runtime_data.admin_coordinator
    assert admin_coordinator.update_interval == timedelta(seconds=60)

    aioclient_mock.clear_requests()
    register_admin_responses()
    await admin_coordinator.async_refresh()
    await hass.async_block_till_done()

    assert admin_coordinator.update_interval == ADMIN_UPDATE_INTERVAL
    assert admin_coordinator.last_update_success is True
    assert admin_coordinator.data is not None
    assert get_state(hass, entry, "admin_requests_per_second").state == "12"
    assert_primary_healthy(hass, entry)
    assert_no_reauth(hass)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1, 60),
        (59, 60),
        (60, 60),
        (86400, 86400),
        (86401, 86400),
        (10**20, 86400),
        (None, None),
        ("120", None),
        (1.5, None),
        (True, None),
        (0, None),
        (-1, None),
    ],
    ids=(
        "one",
        "59",
        "60",
        "max",
        "above-max",
        "huge-int",
        "none",
        "string",
        "float",
        "bool",
        "zero",
        "negative",
    ),
)
def test_retry_after_sanitizer_table(value: Any, expected: int | None) -> None:
    assert _sanitize_retry_after(value) == expected


async def test_coordinator_3xx_maps_to_update_failed(
    hass: Any, config_entry_factory: Any
) -> None:
    client = SimpleNamespace(
        async_get_data=AsyncMock(side_effect=MistralResponseError(status=302))
    )
    coordinator = MistralCoordinator(hass, config_entry_factory(), client)
    with pytest.raises(UpdateFailed, match="invalid response"):
        await coordinator._async_update_data()


def test_used_sensor_requires_matching_period_and_keeps_static_total(
    usage_data_factory: Any, budget_payload: dict[str, Any]
) -> None:
    available = make_sensor("vibe_budget_used", usage_data_factory())
    assert available.available is True
    assert available.state == Decimal("123.456")
    assert available.state_class is SensorStateClass.TOTAL
    assert available.device_class is SensorDeviceClass.MONETARY
    assert available.last_reset == MONTH_START

    budget_payload["vibe_budget"]["windows"] = []
    unavailable_data = usage_data_factory(budget_payload)
    assert unavailable_data.budget.vibe_budget.windows == ()
    unavailable = make_sensor("vibe_budget_used", unavailable_data)
    assert unavailable.available is False
    assert unavailable.last_reset is None
    assert unavailable.state_class is SensorStateClass.TOTAL


def test_used_sensor_rejects_mismatched_or_ambiguous_periods(
    usage_data_factory: Any, budget_payload: dict[str, Any]
) -> None:
    budget_payload["vibe_budget"]["windows"][0]["resets_at"] = "2027-04-01T00:00:00Z"
    mismatched = make_sensor("vibe_budget_used", usage_data_factory(budget_payload))
    assert mismatched.available is False
    assert mismatched.last_reset is None

    budget_payload["vibe_budget"]["windows"] = [
        deepcopy(budget_payload["vibe_budget"]["windows"][0]),
        deepcopy(budget_payload["vibe_budget"]["windows"][0]),
    ]
    for window in budget_payload["vibe_budget"]["windows"]:
        window["resets_at"] = "2027-03-01T00:00:00Z"
    ambiguous = make_sensor("vibe_budget_used", usage_data_factory(budget_payload))
    assert ambiguous.available is False
    assert ambiguous.last_reset is None


def test_valid_currency_allows_monetary_and_pace_values(
    usage_data_factory: Any,
) -> None:
    data = usage_data_factory()
    used = make_sensor("vibe_budget_used", data)
    pace = make_sensor("vibe_pace_per_day", data)
    assert used.available is True
    assert used.state == Decimal("123.456")
    assert used.unit_of_measurement == "EUR"
    assert pace.available is True
    assert pace.unit_of_measurement == "EUR/d"


@pytest.mark.parametrize("currency", ["eur", "X" * 20000], ids=["lowercase", "long"])
def test_invalid_currency_gates_money_and_pace_but_not_other_values(
    usage_data_factory: Any,
    budget_payload: dict[str, Any],
    currency: str,
) -> None:
    budget_payload["vibe_budget"]["currency"] = currency
    data = usage_data_factory(budget_payload)
    for key in (
        "vibe_budget_used",
        "vibe_budget_remaining",
        "vibe_budget_limit",
        "vibe_pace_per_day",
    ):
        entity = make_sensor(key, data)
        assert entity.available is False, key
        assert entity.state is None, key

    for key in (
        "vibe_usage_percentage",
        "vibe_projected_percentage",
        "vibe_reset_at",
        "vibe_days_until_reset",
    ):
        entity = make_sensor(key, data)
        assert entity.available is True, key
    assert make_sensor("vibe_usage_percentage", data).state == 30.864


def with_vibe_usage(data: UsageData, value: Any) -> UsageData:
    """Replace a frozen budget's usage value for numeric boundary tests."""
    assert data.budget is not None
    assert data.budget.vibe_budget is not None
    vibe = replace(data.budget.vibe_budget, usage_percentage=value)
    return replace(data, budget=replace(data.budget, vibe_budget=vibe))


@pytest.mark.parametrize(
    "value",
    [
        10**309,
        10**255,
        float("1e9999"),
        Decimal("1e9999"),
        Decimal("0." + "1" * 300),
    ],
    ids=[
        "310-digit-int",
        "256-digit-int",
        "infinite-float",
        "huge-decimal",
        "300-decimals",
    ],
)
def test_oversized_numbers_are_unavailable_without_state_raising(
    usage_data_factory: Any, value: Any
) -> None:
    entity = make_sensor(
        "vibe_usage_percentage", with_vibe_usage(usage_data_factory(), value)
    )
    assert entity.available is False
    assert entity.native_value is None
    assert entity.state is None


def test_decimal_just_below_magnitude_limit_remains_available(
    usage_data_factory: Any,
) -> None:
    boundary = Decimal("999999999999999.99")
    entity = make_sensor(
        "vibe_usage_percentage", with_vibe_usage(usage_data_factory(), boundary)
    )
    assert entity.available is True
    assert entity.native_value == boundary
    assert entity.state == boundary


@pytest.mark.parametrize("mode", ["zero", "null-currency", "null-budget"])
def test_zero_or_null_allowance_never_becomes_numeric_zero_percent(
    usage_data_factory: Any,
    budget_payload: dict[str, Any],
    mode: str,
) -> None:
    if mode == "zero":
        budget_payload["vibe_budget"]["initial_budget"] = "0.00"
        budget_payload["vibe_budget"]["usage_percentage"] = 0
    elif mode == "null-currency":
        budget_payload["vibe_budget"]["currency"] = None
        budget_payload["vibe_budget"]["usage_percentage"] = 0
    else:
        budget_payload["vibe_budget"] = None
    entity = make_sensor("vibe_usage_percentage", usage_data_factory(budget_payload))
    assert entity.available is False
    assert entity.state is None


def test_overage_and_negative_remaining_are_not_clamped(
    usage_data_factory: Any, budget_payload: dict[str, Any]
) -> None:
    budget_payload["vibe_budget"]["usage_percentage"] = 125.5
    budget_payload["vibe_budget"]["windows"][0]["used"] = "500.00"
    budget_payload["vibe_budget"]["windows"][0]["usage_percentage"] = 125.5
    data = usage_data_factory(budget_payload)
    assert make_sensor("vibe_usage_percentage", data).state == 125.5
    remaining = make_sensor("vibe_budget_remaining", data)
    assert remaining.available is True
    assert remaining.state == Decimal("-100.00")


async def test_week_and_5h_windows_have_values_and_no_api_variants(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    budget_payload: dict[str, Any],
) -> None:
    budget_payload["vibe_budget"]["windows"].extend(
        [
            {"name": "week", "usage_percentage": "12.5"},
            {"name": "5h", "usage_percentage": 3.25},
        ]
    )
    entry = config_entry_factory()
    await setup_integration(entry, primary={"budget": {"json": budget_payload}})

    assert_entity_keys(hass, entry, admin=False)
    assert get_state(hass, entry, "vibe_week_usage_percentage").state == "12.5"
    assert get_state(hass, entry, "vibe_5h_usage_percentage").state == "3.25"
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id(
            "sensor", DOMAIN, f"{CUSTOMER_ID}_api_week_usage_percentage"
        )
        is None
    )
    assert (
        registry.async_get_entity_id(
            "sensor", DOMAIN, f"{CUSTOMER_ID}_api_5h_usage_percentage"
        )
        is None
    )


async def test_unload_makes_entity_states_unavailable(
    hass: Any, config_entry_factory: Any, setup_integration: Any
) -> None:
    entry = config_entry_factory()
    await setup_integration(entry)
    entity_id = get_entity_id(hass, entry, "vibe_usage_percentage")
    assert hass.states.get(entity_id) is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    restored = hass.states.get(entity_id)
    assert restored is not None
    assert restored.state == STATE_UNAVAILABLE
    assert restored.attributes["restored"] is True


async def test_options_update_uses_exactly_one_registered_legacy_reload(
    hass: Any, config_entry_factory: Any, setup_integration: Any
) -> None:
    entry = config_entry_factory()
    await setup_integration(entry)
    if not hasattr(config_entries, "OptionsFlowWithReload"):
        assert entry.update_listeners == [_async_legacy_reload_entry]

    reload_mock = AsyncMock(return_value=True)
    with patch.object(hass.config_entries, "async_reload", new=reload_mock):
        initial = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            initial["flow_id"], {CONF_SCAN_INTERVAL: 600}
        )
        await hass.async_block_till_done()

    assert result["type"] == "create_entry"
    assert entry.options.get(CONF_SCAN_INTERVAL) == 600
    assert reload_mock.await_count == 1


@pytest.mark.parametrize(
    ("usage", "expected_projection", "expected_on"),
    [
        (30.864, Decimal("61.728"), False),
        (50.0, Decimal("100.0"), False),
        (50.001, Decimal("100.002"), True),
    ],
    ids=["below-100", "exactly-100", "above-100"],
)
def test_vibe_over_pace_threshold_matrix_with_real_usage_data(
    usage_data_factory: Any,
    usage: float,
    expected_projection: Decimal,
    expected_on: bool,
) -> None:
    """Project at half elapsed and switch on only strictly above 100%."""
    data = with_vibe_usage(usage_data_factory(), usage)
    projection = make_sensor("vibe_projected_percentage", data)
    over_pace = make_binary_sensor("vibe_over_pace", data)

    assert projection.available is True
    assert projection.native_value == expected_projection
    assert over_pace.available is True
    assert over_pace.is_on is expected_on


def test_early_elapsed_projection_and_over_pace_are_unavailable(
    usage_data_factory: Any,
) -> None:
    """Do not project during the first two percent of a period."""
    early = MONTH_START + (RESET - MONTH_START) * 0.01
    data = replace(usage_data_factory(), fetched_at=early)
    projection = make_sensor("vibe_projected_percentage", data)
    over_pace = make_binary_sensor("vibe_over_pace", data)
    pace = make_sensor("vibe_pace_per_day", data)

    assert projection.available is False
    assert projection.native_value is None
    assert over_pace.available is False
    assert over_pace.is_on is None
    assert pace.available is True


@pytest.mark.parametrize(
    "fetched_at",
    [RESET, RESET + timedelta(seconds=1)],
    ids=["at-reset", "after-reset"],
)
def test_expired_period_derivations_are_unavailable(
    usage_data_factory: Any, fetched_at: datetime
) -> None:
    """Never infer a fresh period from elapsed values at or beyond reset."""
    data = replace(usage_data_factory(), fetched_at=fetched_at)
    pace = make_sensor("vibe_pace_per_day", data)
    projection = make_sensor("vibe_projected_percentage", data)
    over_pace = make_binary_sensor("vibe_over_pace", data)

    assert pace.available is False
    assert pace.native_value is None
    assert projection.available is False
    assert projection.native_value is None
    assert over_pace.available is False
    assert over_pace.is_on is None


def test_seat_month_only_period_has_complete_entity_values(
    usage_data_factory: Any, budget_payload: dict[str, Any]
) -> None:
    """Treat one seat_month window as a full monthly period context."""
    window = budget_payload["vibe_budget"]["windows"][0]
    window["name"] = "seat_month"
    window["counts_for"] = "seat"
    data = usage_data_factory(budget_payload)

    used = make_sensor("vibe_budget_used", data)
    limit = make_sensor("vibe_budget_limit", data)
    remaining = make_sensor("vibe_budget_remaining", data)
    pace = make_sensor("vibe_pace_per_day", data)
    projection = make_sensor("vibe_projected_percentage", data)
    usage = make_sensor("vibe_usage_percentage", data)

    assert used.available is True
    assert used.native_value == Decimal("123.456")
    assert used.last_reset == MONTH_START
    assert limit.native_value == Decimal("400.00")
    assert remaining.native_value == Decimal("276.544")
    assert pace.native_value == Decimal("123.456") / Decimal(14)
    assert projection.native_value == Decimal("61.728")
    assert usage.extra_state_attributes == {"counts_for": "seat"}


def test_mixed_month_and_seat_month_period_is_ambiguous(
    usage_data_factory: Any, budget_payload: dict[str, Any]
) -> None:
    """Reject pace and projection when two monthly windows match one reset."""
    month = deepcopy(budget_payload["vibe_budget"]["windows"][0])
    seat_month = deepcopy(month)
    seat_month["name"] = "seat_month"
    seat_month["counts_for"] = "seat"
    budget_payload["vibe_budget"]["windows"] = [month, seat_month]
    data = usage_data_factory(budget_payload)

    for key in ("vibe_pace_per_day", "vibe_projected_percentage"):
        entity = make_sensor(key, data)
        assert entity.available is False, key
        assert entity.native_value is None, key
    over_pace = make_binary_sensor("vibe_over_pace", data)
    assert over_pace.available is False
    assert over_pace.is_on is None


def test_matching_window_with_null_money_uses_top_level_derivation(
    usage_data_factory: Any, budget_payload: dict[str, Any]
) -> None:
    """Derive used, limit, and remaining when matching raw money is null."""
    window = budget_payload["vibe_budget"]["windows"][0]
    window["used"] = None
    window["amount"] = None
    data = usage_data_factory(budget_payload)

    used = make_sensor("vibe_budget_used", data)
    limit = make_sensor("vibe_budget_limit", data)
    remaining = make_sensor("vibe_budget_remaining", data)

    assert used.available is True
    assert used.native_value == Decimal("400.00") * Decimal("30.864") / 100
    assert used.native_value == Decimal("123.456")
    assert used.last_reset == MONTH_START
    assert limit.native_value == Decimal("400.00")
    assert remaining.native_value == Decimal("276.544")


@pytest.mark.parametrize("mode", ["absent", "mismatched-reset"])
def test_money_derivation_without_period_context_keeps_used_guard(
    usage_data_factory: Any, budget_payload: dict[str, Any], mode: str
) -> None:
    """Derive monetary values but do not expose used without a period start."""
    window = budget_payload["vibe_budget"]["windows"][0]
    if mode == "absent":
        budget_payload["vibe_budget"]["windows"] = []
    else:
        window["resets_at"] = "2027-04-01T00:00:00Z"
        window["used"] = "999.00"
        window["amount"] = "999.00"
    data = usage_data_factory(budget_payload)

    used = make_sensor("vibe_budget_used", data)
    limit = make_sensor("vibe_budget_limit", data)
    remaining = make_sensor("vibe_budget_remaining", data)

    assert used.native_value == Decimal("123.456")
    assert used.available is False
    assert used.last_reset is None
    assert limit.available is True
    assert limit.native_value == Decimal("400.00")
    assert remaining.available is True
    assert remaining.native_value == Decimal("276.544")
    assert make_sensor("vibe_pace_per_day", data).available is False
    assert make_sensor("vibe_projected_percentage", data).available is False


@pytest.mark.parametrize(
    "wall_clock",
    [
        datetime(2027, 2, 9, tzinfo=UTC),
        datetime(2027, 2, 20, tzinfo=UTC),
    ],
    ids=["wall-before-fetched", "wall-after-fetched"],
)
def test_derived_sensors_use_fetched_at_not_wall_clock(
    usage_data_factory: Any, freezer: Any, wall_clock: datetime
) -> None:
    """Keep exact derived values anchored to the snapshot, not the wall clock."""
    data = usage_data_factory()
    freezer.move_to(wall_clock)

    days = make_sensor("vibe_days_until_reset", data)
    pace = make_sensor("vibe_pace_per_day", data)
    projection = make_sensor("vibe_projected_percentage", data)
    over_pace = make_binary_sensor("vibe_over_pace", data)

    assert data.fetched_at == NOW
    assert data.fetched_at != wall_clock
    assert days.native_value == 14.0
    assert pace.native_value == Decimal("123.456") / Decimal(14)
    assert projection.native_value == Decimal("61.728")
    assert over_pace.available is True
    assert over_pace.is_on is False


@pytest.mark.parametrize(
    ("budget_flag", "subscription_flag", "expected_state"),
    [(True, False, "on"), (False, True, "off")],
    ids=[
        "budget-true-overrides-subscription-false",
        "budget-false-overrides-subscription-true",
    ],
)
async def test_budget_payg_flag_precedes_conflicting_subscription_flag(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    budget_payload: dict[str, Any],
    subscription_payload: dict[str, Any],
    budget_flag: bool,
    subscription_flag: bool,
    expected_state: str,
) -> None:
    """Prefer each budget flag over the conflicting subscription-level flag."""
    budget_payload["vibe_budget"]["payg_enabled"] = budget_flag
    budget_payload["api_budget"]["payg_enabled"] = budget_flag
    subscription_payload["vibe_payg_enabled"] = subscription_flag
    subscription_payload["payg_enabled"] = subscription_flag
    entry = config_entry_factory()

    await setup_integration(
        entry,
        primary={
            "subscription": {"json": subscription_payload},
            "budget": {"json": budget_payload},
        },
    )

    assert get_state(hass, entry, "vibe_payg", "binary_sensor").state == expected_state
    assert get_state(hass, entry, "api_payg", "binary_sensor").state == expected_state


async def test_subscription_payg_fallback_during_budget_degradation(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    subscription_payload: dict[str, Any],
) -> None:
    """Use subscription PAYG flags when a runtime budget 403 removes budget data."""
    subscription_payload["vibe_payg_enabled"] = True
    subscription_payload["payg_enabled"] = True
    entry = config_entry_factory()

    await setup_integration(
        entry,
        primary={
            "subscription": {"json": subscription_payload},
            "budget": {"status": 403},
        },
    )

    assert entry.runtime_data.coordinator.data.budget is None
    assert get_state(hass, entry, "vibe_payg", "binary_sensor").state == "on"
    assert get_state(hass, entry, "api_payg", "binary_sensor").state == "on"
    assert get_state(hass, entry, "plan_name").state == "Vibe Individual"
    assert_no_reauth(hass)


def test_plan_sensor_uses_subscription_fallback(
    usage_data_factory: Any,
    whoami_payload: dict[str, Any],
    subscription_payload: dict[str, Any],
) -> None:
    """Expose the subscription plan when whoami and organization names are null."""
    whoami_payload["plan_name"] = None
    whoami_payload["organization_name"] = None
    subscription_payload["plan_name"] = "Vibe Synthetic Team"
    data = usage_data_factory()
    plan = make_sensor("plan_name", data)

    assert plan.available is True
    assert plan.native_value == "Vibe Synthetic Team"


def test_plan_sensor_is_unavailable_when_both_plan_sources_are_missing(
    usage_data_factory: Any,
    whoami_payload: dict[str, Any],
    subscription_payload: dict[str, Any],
) -> None:
    """Keep plan and organization entities unavailable for absent labels."""
    whoami_payload["plan_name"] = None
    whoami_payload["organization_name"] = None
    subscription_payload["plan_name"] = None
    data = usage_data_factory()
    plan = make_sensor("plan_name", data)
    organization = make_sensor("organization_name", data)

    assert plan.available is False
    assert plan.native_value is None
    assert organization.available is False
    assert organization.native_value is None


async def test_coordinator_primary_401_raises_config_entry_auth_failed(
    hass: Any, config_entry_factory: Any
) -> None:
    """Map a primary authentication failure to HA's reauth exception."""
    client = SimpleNamespace(async_get_data=AsyncMock(side_effect=MistralAuthError()))
    coordinator = MistralCoordinator(hass, config_entry_factory(), client)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()

    assert coordinator.update_interval == timedelta(seconds=DEFAULT_SCAN_INTERVAL)


async def test_real_entry_initial_primary_401_starts_reauth(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    register_primary_responses: Any,
) -> None:
    """Exercise ConfigEntryAuthFailed through real initial entry setup."""
    entry = config_entry_factory()
    entry.add_to_hass(hass)
    register_primary_responses(whoami={"status": 401})

    setup_result = await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert setup_result is False
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert getattr(entry, "runtime_data", None) is None
    flows = primary_reauth_flows(hass)
    assert len(flows) == 1
    assert registry_entries(hass, entry) == []


@pytest.mark.parametrize(
    (
        "override",
        "expected_exception",
        "expected_interval",
        "expected_retry_after",
        "expect_reauth",
    ),
    [
        (
            {"whoami": {"status": 401}},
            ConfigEntryAuthFailed,
            DEFAULT_SCAN_INTERVAL,
            None,
            True,
        ),
        (
            {"whoami": {"status": 429, "headers": {"Retry-After": "1"}}},
            _CompatUpdateFailed,
            60,
            60,
            False,
        ),
        (
            {"whoami": {"status": 500}},
            UpdateFailed,
            DEFAULT_SCAN_INTERVAL,
            None,
            False,
        ),
        (
            {"whoami": {"text": "{not-json"}},
            UpdateFailed,
            DEFAULT_SCAN_INTERVAL,
            None,
            False,
        ),
    ],
    ids=["401", "429", "500", "malformed"],
)
async def test_primary_mid_life_failure_availability_reauth_and_recovery(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    register_primary_responses: Any,
    override: dict[str, Any],
    expected_exception: type[Exception],
    expected_interval: int,
    expected_retry_after: int | None,
    expect_reauth: bool,
) -> None:
    """Inject one primary failure after healthy setup, then restore success."""
    entry = config_entry_factory()
    await setup_integration(entry)
    coordinator = entry.runtime_data.coordinator
    previous_data = coordinator.data

    aioclient_mock.clear_requests()
    register_primary_responses(**override)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    assert coordinator.data is previous_data
    error_type_ok = type(coordinator.last_exception) is expected_exception
    assert error_type_ok
    retry_after = getattr(coordinator.last_exception, "retry_after", None)
    assert retry_after == expected_retry_after
    assert coordinator.update_interval == timedelta(seconds=expected_interval)

    states = [hass.states.get(item.entity_id) for item in registry_entries(hass, entry)]
    stale_entities_unavailable_ok = len(states) == 23 and all(
        state is not None and state.state == STATE_UNAVAILABLE for state in states
    )
    assert stale_entities_unavailable_ok
    flows = primary_reauth_flows(hass)
    reauth_ok = len(flows) == 1 if expect_reauth else not flows
    assert reauth_ok

    aioclient_mock.clear_requests()
    register_primary_responses()
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is True
    assert coordinator.update_interval == timedelta(seconds=DEFAULT_SCAN_INTERVAL)
    assert entry.state is ConfigEntryState.LOADED
    recovered_ok = (
        get_state(hass, entry, "vibe_usage_percentage").state == "30.864"
        and get_state(hass, entry, "plan_name").state == "Vibe Individual"
        and get_state(hass, entry, "vibe_payg", "binary_sensor").state == "off"
        and get_state(hass, entry, "vibe_pace_per_day").state != STATE_UNAVAILABLE
    )
    assert recovered_ok
    if not expect_reauth:
        assert_no_reauth(hass)


@pytest.mark.parametrize(
    "override",
    [
        {"status": 401},
        {"status": 500},
        {"text": "{not-json"},
    ],
    ids=["401", "500", "malformed"],
)
async def test_admin_post_setup_failure_is_isolated_from_primary(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    register_admin_responses: Any,
    override: dict[str, Any],
) -> None:
    """Keep primary data and entities healthy when only Admin refresh fails."""
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )
    await setup_integration(entry, admin=True)
    primary_coordinator = entry.runtime_data.coordinator
    primary_data = primary_coordinator.data
    admin_coordinator = entry.runtime_data.admin_coordinator
    assert admin_coordinator is not None

    aioclient_mock.clear_requests()
    register_admin_responses(rate_limit=override)
    await admin_coordinator.async_refresh()
    await hass.async_block_till_done()

    assert admin_coordinator.last_update_success is False
    assert primary_coordinator.last_update_success is True
    assert primary_coordinator.data is primary_data
    admin_states_unavailable_ok = all(
        get_state(hass, entry, key).state == STATE_UNAVAILABLE
        for key in ADMIN_SENSOR_KEYS
    )
    assert admin_states_unavailable_ok
    assert_primary_healthy(hass, entry)
    assert_no_reauth(hass)


async def test_admin_success_rate_limit_recovery_interval_sequence(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    register_admin_responses: Any,
) -> None:
    """Apply a sanitized Admin retry interval only until the next success."""
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )
    await setup_integration(entry, admin=True)
    admin_coordinator = entry.runtime_data.admin_coordinator
    assert admin_coordinator is not None
    assert admin_coordinator.update_interval == ADMIN_UPDATE_INTERVAL
    assert get_state(hass, entry, "admin_requests_per_second").state == "12"

    aioclient_mock.clear_requests()
    register_admin_responses(
        rate_limit={"status": 429, "headers": {"Retry-After": "1"}}
    )
    await admin_coordinator.async_refresh()
    await hass.async_block_till_done()

    assert admin_coordinator.last_update_success is False
    assert type(admin_coordinator.last_exception) is _CompatUpdateFailed
    assert admin_coordinator.last_exception.retry_after == 60
    assert admin_coordinator.update_interval == timedelta(seconds=60)
    assert (
        get_state(hass, entry, "admin_requests_per_second").state == STATE_UNAVAILABLE
    )
    assert_primary_healthy(hass, entry)
    assert_no_reauth(hass)

    aioclient_mock.clear_requests()
    register_admin_responses()
    await admin_coordinator.async_refresh()
    await hass.async_block_till_done()

    assert admin_coordinator.last_update_success is True
    assert admin_coordinator.update_interval == ADMIN_UPDATE_INTERVAL
    assert get_state(hass, entry, "admin_requests_per_second").state == "12"
    assert_primary_healthy(hass, entry)
    assert_no_reauth(hass)


def _public_attrs_surface(value: Any) -> dict[str, Any]:
    """Return every public attrs field without stringifying the object itself."""
    attributes = getattr(type(value), "__attrs_attrs__", ())
    if attributes:
        return {
            attribute.name: getattr(value, attribute.name, None)
            for attribute in attributes
            if not attribute.name.startswith("_")
        }
    return {
        field: getattr(value, field, None)
        for field in (
            "id",
            "entity_id",
            "unique_id",
            "device_id",
            "name",
            "original_name",
            "translation_key",
            "manufacturer",
            "configuration_url",
            "identifiers",
        )
    }


def _walk_strings(value: Any) -> Iterator[str]:
    """Recursively yield keys and scalar values from a nested sensor surface."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, child in value.items():
            yield from _walk_strings(key)
            yield from _walk_strings(child)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for child in value:
            yield from _walk_strings(child)
    elif value is not None:
        yield str(value)


def _sensor_surface(hass: Any, entry: MockConfigEntry) -> dict[str, Any]:
    """Collect registry, title, device, state, and attribute data for scanning."""
    entities = []
    for item in registry_entries(hass, entry):
        state = hass.states.get(item.entity_id)
        entities.append(
            {
                "registry": _public_attrs_surface(item),
                "state": (
                    None
                    if state is None
                    else {
                        "entity_id": state.entity_id,
                        "state": state.state,
                        "name": state.name,
                        "attributes": dict(state.attributes),
                    }
                ),
            }
        )
    devices = [
        _public_attrs_surface(device)
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
    ]
    return {"entry_title": entry.title, "entities": entities, "devices": devices}


@pytest.mark.parametrize(
    "scenario", ["no-admin", "admin", "admin-failure", "degraded-budget"]
)
async def test_comprehensive_sensor_surface_canary_scan(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    register_admin_responses: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
    scenario: str,
) -> None:
    """Recursively scan every exposed entity surface for both credentials."""
    caplog.set_level(logging.DEBUG)
    logging.getLogger(__name__).debug("Scanning synthetic sensor surface")
    with_admin = scenario != "no-admin"
    data = (
        {CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
        if with_admin
        else {CONF_API_KEY: PRIMARY_KEY}
    )
    entry = config_entry_factory(data=data)
    primary = {"budget": {"status": 403}} if scenario == "degraded-budget" else None
    await setup_integration(entry, admin=with_admin, primary=primary)

    if scenario == "admin-failure":
        admin_coordinator = entry.runtime_data.admin_coordinator
        assert admin_coordinator is not None
        aioclient_mock.clear_requests()
        register_admin_responses(rate_limit={"status": 401})
        await admin_coordinator.async_refresh()
        await hass.async_block_till_done()

    entries = assert_entity_keys(hass, entry, admin=with_admin)
    surface = _sensor_surface(hass, entry)
    surface["debug_log"] = caplog.text
    surface_complete_ok = len(entries) == len(surface["entities"])
    capture_ok = bool(caplog.text)
    canaries_absent_ok = all(canaries_absent(text) for text in _walk_strings(surface))

    assert surface_complete_ok
    assert capture_ok
    assert canaries_absent_ok


async def test_admin_analytics_uses_frozen_seven_day_lookback(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    admin_analytics_payload: dict[str, Any],
) -> None:
    """Send exact frozen timestamps and select the latest day within lookback."""
    latest_day = (NOW - timedelta(days=2)).date().isoformat()
    older_day = (NOW - timedelta(days=6)).date().isoformat()
    admin_analytics_payload["consumed_tokens"] = [
        {
            "day": older_day,
            "model": "old-model",
            "cached_tokens": 900,
            "input_tokens": 901,
            "output_tokens": 902,
        },
        {
            "day": latest_day,
            "model": "latest-model",
            "cached_tokens": "11",
            "input_tokens": "22",
            "output_tokens": "33",
        },
    ]
    admin_analytics_payload["sessions"] = [{"day": latest_day, "nb_sessions": "5"}]
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )

    await setup_integration(entry, admin=True)

    analytics_calls = [
        call for call in aioclient_mock.mock_calls if "/analytics/" in str(call[1])
    ]
    assert len(analytics_calls) == 1
    query = analytics_calls[0][1].query
    assert query.get("end_time") == str(int(NOW.timestamp()))
    assert query.get("start_time") == str(int((NOW - timedelta(days=7)).timestamp()))
    assert latest_day == "2027-02-13"
    assert get_state(hass, entry, "admin_vibe_tokens_cached").state == "11"
    assert get_state(hass, entry, "admin_vibe_tokens_input").state == "22"
    assert get_state(hass, entry, "admin_vibe_tokens_output").state == "33"
    assert get_state(hass, entry, "admin_vibe_sessions").state == "5"
    assert (
        get_state(hass, entry, "admin_vibe_tokens_input").attributes["analytics_day"]
        == latest_day
    )


async def test_options_change_uses_real_reload_and_applies_interval(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
) -> None:
    """Spy around, rather than replace, the real options reload path."""
    entry = config_entry_factory()
    await setup_integration(entry)
    real_reload = hass.config_entries.async_reload
    reload_spy = AsyncMock(wraps=real_reload)

    with patch.object(hass.config_entries, "async_reload", new=reload_spy):
        initial = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            initial["flow_id"], {CONF_SCAN_INTERVAL: 600}
        )
        await hass.async_block_till_done()

    assert result["type"] == "create_entry"
    assert reload_spy.await_count == 1
    assert entry.state is ConfigEntryState.LOADED
    assert entry.options.get(CONF_SCAN_INTERVAL) == 600
    assert entry.runtime_data.coordinator.update_interval == timedelta(seconds=600)
    assert get_state(hass, entry, "vibe_usage_percentage").state == "30.864"


@pytest.mark.parametrize("mode", ["absent", "mismatched-reset"])
async def test_real_entry_money_fallback_preserves_used_unavailability_guard(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    budget_payload: dict[str, Any],
    mode: str,
) -> None:
    """Verify derived money and the used guard through HA's real state machine."""
    window = budget_payload["vibe_budget"]["windows"][0]
    if mode == "absent":
        budget_payload["vibe_budget"]["windows"] = []
    else:
        window["resets_at"] = "2027-04-01T00:00:00Z"
        window["used"] = "999.00"
        window["amount"] = "999.00"
    entry = config_entry_factory()

    await setup_integration(entry, primary={"budget": {"json": budget_payload}})

    assert get_state(hass, entry, "vibe_budget_used").state == STATE_UNAVAILABLE
    assert get_state(hass, entry, "vibe_budget_limit").state == "400.00"
    remaining = get_state(hass, entry, "vibe_budget_remaining")
    assert Decimal(remaining.state) == Decimal("276.544")
    assert get_state(hass, entry, "vibe_pace_per_day").state == STATE_UNAVAILABLE
    assert (
        get_state(hass, entry, "vibe_projected_percentage").state == STATE_UNAVAILABLE
    )


def _m54_set_mode(payload: dict[str, Any], field: str, mode: str) -> None:
    if mode == "missing":
        payload.pop(field, None)
    elif mode == "null":
        payload[field] = None
    else:
        payload[field] = mode == "true"


def _m54_parsed(mode: str) -> bool | None:
    if mode in ("missing", "null"):
        return None
    return mode == "true"


def _m54_expected_state(budget_mode: str, subscription_mode: str) -> str:
    budget = _m54_parsed(budget_mode)
    if budget is not None:
        return "on" if budget else "off"
    subscription = _m54_parsed(subscription_mode)
    if subscription is None:
        return STATE_UNAVAILABLE
    return "on" if subscription else "off"


@pytest.mark.parametrize("budget_mode", ["missing", "null", "false", "true"])
@pytest.mark.parametrize("subscription_mode", ["missing", "null", "false", "true"])
async def test_m54_payg_real_ha_null_missing_true_false_matrix(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    budget_payload: dict[str, Any],
    subscription_payload: dict[str, Any],
    budget_mode: str,
    subscription_mode: str,
) -> None:
    """Exercise both PAYG binary sensors through HA's real state machine."""
    for budget in (budget_payload["vibe_budget"], budget_payload["api_budget"]):
        _m54_set_mode(budget, "payg_enabled", budget_mode)
    _m54_set_mode(subscription_payload, "vibe_payg_enabled", subscription_mode)
    _m54_set_mode(subscription_payload, "payg_enabled", subscription_mode)
    entry = config_entry_factory()

    await setup_integration(
        entry,
        primary={
            "subscription": {"json": subscription_payload},
            "budget": {"json": budget_payload},
        },
    )

    expected = _m54_expected_state(budget_mode, subscription_mode)
    actual = (
        get_state(hass, entry, "vibe_payg", "binary_sensor").state,
        get_state(hass, entry, "api_payg", "binary_sensor").state,
    )
    assert actual == (expected, expected)


@pytest.mark.parametrize("key", ["plan_name", "organization_name"])
@pytest.mark.parametrize("length", [255, 256])
def test_m55_string_native_value_boundary(
    usage_data_factory: Any,
    whoami_payload: dict[str, Any],
    key: str,
    length: int,
) -> None:
    value = "x" * length
    whoami_payload[key] = value
    entity = make_sensor(key, usage_data_factory())

    if length == 255:
        assert entity.available is True
        assert entity.native_value == value
    else:
        assert entity.available is False
        assert entity.native_value is None


@pytest.mark.parametrize("key", ["plan_name", "organization_name"])
@pytest.mark.parametrize("length", [255, 256])
async def test_m55_string_limit_on_real_ha_without_error_logs(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    whoami_payload: dict[str, Any],
    aioclient_mock: Any,
    register_primary_responses: Any,
    caplog: pytest.LogCaptureFixture,
    key: str,
    length: int,
) -> None:
    caplog.set_level(logging.DEBUG)
    value = "x" * length
    whoami_payload[key] = value
    entry = config_entry_factory()

    await setup_integration(entry, primary={"whoami": {"json": whoami_payload}})
    aioclient_mock.clear_requests()
    register_primary_responses(whoami={"json": whoami_payload})
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(get_entity_id(hass, entry, key))
    actual = None if state is None else state.state
    expected = value if length == 255 else STATE_UNAVAILABLE
    error_messages = [
        f"{record.name}: {record.getMessage()}"
        + (f" [{record.exc_info[0].__name__}]" if record.exc_info is not None else "")
        for record in caplog.records
        if record.levelno >= logging.ERROR or record.exc_info is not None
    ]
    state_ok = actual == expected
    logs_ok = not error_messages
    actual_summary = (
        actual if actual is None or len(actual) < 40 else f"<len={len(actual)}>"
    )
    assert state_ok and logs_ok, {
        "expected": expected if len(expected) < 40 else f"<len={len(expected)}>",
        "actual": actual_summary,
        "errors": error_messages,
    }


def test_m55_string_native_value_surface_audit(usage_data_factory: Any) -> None:
    """Plan/org are the only string-valued primary, admin, or binary states."""
    data = usage_data_factory()
    primary_strings = {
        description.key
        for description in PRIMARY_SENSOR_DESCRIPTIONS
        if isinstance(make_sensor(description.key, data).native_value, str)
    }
    assert primary_strings == {"plan_name", "organization_name"}

    admin_data = AdminData(
        rate_limit=AdminRateLimit(requests_per_second=12),
        analytics=(
            VibeAnalyticsDay(
                day=datetime(2027, 2, 15, tzinfo=timezone.utc).date(),
                cached_tokens=1,
                input_tokens=2,
                output_tokens=3,
                sessions=4,
            ),
        ),
        fetched_at=datetime(2027, 2, 15, tzinfo=timezone.utc),
    )
    admin_coordinator = SimpleNamespace(data=admin_data, last_update_success=True)
    for description in ADMIN_SENSOR_DESCRIPTIONS:
        entity = MistralSensor(
            admin_coordinator,  # type: ignore[arg-type]
            description,
            CUSTOMER_ID,
            DeviceInfo(identifiers={(DOMAIN, CUSTOMER_ID)}),
        )
        value = entity.native_value
        assert value is None or not isinstance(value, str)

    for key in ("vibe_payg", "api_payg", "vibe_over_pace"):
        value = make_binary_sensor(key, data).is_on
        assert value is None or isinstance(value, bool)


@pytest.mark.parametrize("window_name", ["week", "5h"])
@pytest.mark.parametrize(
    "mode",
    ["usable-zero", "usable-value", "unusable-zero", "unusable-value", "usable-null"],
)
async def test_m56_inner_window_percentage_respects_budget_usability(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    budget_payload: dict[str, Any],
    window_name: str,
    mode: str,
) -> None:
    """Exercise top-level, projected, and inner-window states in real HA."""
    usable = mode.startswith("usable")
    vibe = budget_payload["vibe_budget"]
    vibe["initial_budget"] = "400.00" if usable else "0.00"
    vibe["usage_percentage"] = 0
    if mode.endswith("null"):
        inner_percentage = None
    elif mode.endswith("value"):
        inner_percentage = 12.5
    else:
        inner_percentage = 0
    vibe["windows"].append(
        {
            "name": window_name,
            "counts_for": "customer",
            "amount": "0.00",
            "used": "0.00",
            "usage_percentage": inner_percentage,
            "resets_at": vibe["reset_at"],
        }
    )
    entry = config_entry_factory()

    await setup_integration(entry, primary={"budget": {"json": budget_payload}})

    key = f"vibe_{window_name}_usage_percentage"
    actual = get_state(hass, entry, key).state
    if not usable:
        top = get_state(hass, entry, "vibe_usage_percentage").state
        projected = get_state(hass, entry, "vibe_projected_percentage").state
        assert top == STATE_UNAVAILABLE
        assert projected == STATE_UNAVAILABLE

    if mode == "usable-value":
        expected = "12.5"
    elif mode == "usable-zero":
        expected = "0.0"
    else:
        expected = STATE_UNAVAILABLE
    assert actual == expected


_M53_COORDINATOR_LOGGER = "custom_components.mistral_vibe_usage.coordinator"
_M53_SETUP_LOGGER = "custom_components.mistral_vibe_usage"


def _m53_category_message(category: str) -> str:
    return (
        f"Mistral Admin API refresh failed (category={category}); "
        "admin sensors unavailable"
    )


def _m53_own_messages(caplog: pytest.LogCaptureFixture, logger: str) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == logger]


@pytest.mark.parametrize(
    ("scenario", "category"),
    [
        ("auth", "auth"),
        ("permission", "permission"),
        ("connection", "connection"),
        ("rate-limit", "rate_limit"),
        ("response", "response"),
        ("other", "other"),
    ],
)
async def test_m53_admin_error_logging_uses_only_fixed_category(
    hass: Any,
    config_entry_factory: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
    scenario: str,
    category: str,
) -> None:
    """Inject key material in the exception text; none may reach the log."""
    secret_text = f"underlying secret: {PRIMARY_KEY} / {ADMIN_KEY}"
    errors = {
        "auth": MistralAdminAuthError(secret_text),
        "permission": MistralPermissionError(secret_text),
        "connection": MistralConnectionError(secret_text),
        "rate-limit": MistralRateLimitError(secret_text, retry_after=120),
        "response": MistralResponseError(secret_text),
        "other": MistralError(secret_text),
    }
    client = SimpleNamespace(
        async_admin_rate_limit=AsyncMock(side_effect=errors[scenario]),
        async_admin_vibe_analytics=AsyncMock(return_value=[]),
    )
    coordinator = MistralAdminCoordinator(hass, config_entry_factory(), client)
    caplog.set_level(logging.WARNING, logger=_M53_COORDINATOR_LOGGER)

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    messages = _m53_own_messages(caplog, _M53_COORDINATOR_LOGGER)
    category_log_ok = messages == [_m53_category_message(category)]
    no_key_material = canaries_absent(caplog.text) and secret_text not in caplog.text
    no_exception_logging = all(
        record.exc_info is None
        for record in caplog.records
        if record.name == _M53_COORDINATOR_LOGGER
    )
    assert category_log_ok
    assert no_key_material
    assert no_exception_logging


@pytest.mark.parametrize(
    ("status", "category"),
    [(401, "auth"), (403, "permission"), (500, "connection")],
)
async def test_m53_admin_initial_failure_logs_category_without_keys(
    hass: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
    status: int,
    category: str,
) -> None:
    caplog.set_level(logging.WARNING)
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )

    await setup_integration(
        entry,
        admin=True,
        admin_options={"rate_limit": {"status": status}},
    )

    category_log_ok = _m53_own_messages(caplog, _M53_COORDINATOR_LOGGER) == [
        _m53_category_message(category)
    ]
    initial_log_ok = _m53_own_messages(caplog, _M53_SETUP_LOGGER) == [
        "Mistral Admin API initial refresh failed; "
        "keeping the coordinator for a later retry"
    ]
    no_key_material = canaries_absent(caplog.text)
    assert category_log_ok
    assert initial_log_ok
    assert no_key_material
    assert_primary_healthy(hass, entry)
    assert_no_reauth(hass)
    for key in ADMIN_SENSOR_KEYS:
        assert get_state(hass, entry, key).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("status", "category"),
    [(401, "auth"), (403, "permission"), (500, "connection")],
)
async def test_m53_admin_runtime_failure_logs_category_without_keys(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    register_admin_responses: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
    status: int,
    category: str,
) -> None:
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )
    await setup_integration(entry, admin=True)
    caplog.clear()
    caplog.set_level(logging.WARNING)
    aioclient_mock.clear_requests()
    register_admin_responses(rate_limit={"status": status})
    admin_coordinator = entry.runtime_data.admin_coordinator
    assert admin_coordinator is not None

    await admin_coordinator.async_refresh()
    await hass.async_block_till_done()

    category_log_ok = _m53_own_messages(caplog, _M53_COORDINATOR_LOGGER) == [
        _m53_category_message(category),
        "Error fetching Mistral Vibe Usage Admin data: Mistral Admin API update failed",
    ]
    no_key_material = canaries_absent(caplog.text)
    assert category_log_ok
    assert no_key_material
    assert admin_coordinator.last_update_success is False
    assert_primary_healthy(hass, entry)
    assert_no_reauth(hass)
    for key in ADMIN_SENSOR_KEYS:
        assert get_state(hass, entry, key).state == STATE_UNAVAILABLE


async def test_m53_admin_repeated_failure_does_not_spam_category_logs(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    setup_integration: Any,
    register_admin_responses: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    entry = config_entry_factory(
        data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY}
    )
    await setup_integration(entry, admin=True)
    admin_coordinator = entry.runtime_data.admin_coordinator
    assert admin_coordinator is not None
    caplog.set_level(logging.WARNING)

    for refresh_number in (1, 2):
        caplog.clear()
        aioclient_mock.clear_requests()
        register_admin_responses(rate_limit={"status": 401})
        await admin_coordinator.async_refresh()
        await hass.async_block_till_done()
        messages = _m53_own_messages(caplog, _M53_COORDINATOR_LOGGER)
        if refresh_number == 1:
            first_transition_ok = messages == [
                _m53_category_message("auth"),
                "Error fetching Mistral Vibe Usage Admin data: "
                "Mistral Admin API update failed",
            ]
            assert first_transition_ok
        else:
            repeated_failure_silent = messages == []
            assert repeated_failure_silent
        assert canaries_absent(caplog.text)

    assert admin_coordinator.last_update_success is False
    assert_primary_healthy(hass, entry)
    assert_no_reauth(hass)
