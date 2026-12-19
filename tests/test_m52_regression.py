"""M5-2 mixed-failure regression tests."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import PRIMARY_KEY
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.mistral_vibe_usage.api import (
    MistralAdminAuthError,
    MistralAuthError,
    MistralClient,
    MistralConnectionError,
    MistralPermissionError,
    MistralRateLimitError,
    MistralResponseError,
)
from custom_components.mistral_vibe_usage.coordinator import (
    ADMIN_UPDATE_INTERVAL,
    MistralAdminCoordinator,
    MistralCoordinator,
    _CompatUpdateFailed,
)


def _client() -> MistralClient:
    return MistralClient("synthetic-primary", object(), admin_api_key="synthetic-admin")


async def test_primary_collects_all_and_preserves_max_sanitized_retry(
    monkeypatch: Any,
) -> None:
    client = _client()
    release = asyncio.Event()
    all_started = asyncio.Event()
    started: list[str] = []

    async def whoami() -> Any:
        raise MistralConnectionError("whoami-500")

    async def slow_error(name: str, error: Exception) -> Any:
        started.append(name)
        if len(started) == 2:
            all_started.set()
        await release.wait()
        raise error

    async def subscription() -> Any:
        return await slow_error(
            "subscription", MistralRateLimitError("subscription-429", 120)
        )

    async def budget() -> Any:
        return await slow_error("budget", MistralRateLimitError("budget-429", 86400))

    monkeypatch.setattr(client, "async_whoami", whoami)
    monkeypatch.setattr(client, "async_subscription", subscription)
    monkeypatch.setattr(client, "async_budget", budget)
    task = asyncio.create_task(client.async_get_data())
    await asyncio.wait_for(all_started.wait(), 1)
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(MistralRateLimitError) as caught:
        await task
    assert caught.value.retry_after == 86400
    assert str(caught.value) == "budget-429"


async def test_primary_auth_precedes_rate_limit_and_other_errors(
    monkeypatch: Any,
) -> None:
    client = _client()

    async def whoami() -> Any:
        raise MistralConnectionError("whoami-500")

    async def subscription() -> Any:
        raise MistralRateLimitError("subscription-429", 86400)

    async def budget() -> Any:
        raise MistralAuthError("budget-401")

    monkeypatch.setattr(client, "async_whoami", whoami)
    monkeypatch.setattr(client, "async_subscription", subscription)
    monkeypatch.setattr(client, "async_budget", budget)
    with pytest.raises(MistralAuthError) as caught:
        await client.async_get_data()
    assert type(caught.value) is MistralAuthError
    assert str(caught.value) == "budget-401"


@pytest.mark.parametrize(
    ("whoami_error", "subscription_error", "budget_error", "expected_type"),
    [
        (
            MistralResponseError("whoami-malformed"),
            MistralConnectionError("subscription-500"),
            MistralConnectionError("budget-500"),
            MistralResponseError,
        ),
        (
            MistralConnectionError("whoami-500"),
            None,
            MistralPermissionError("budget-403"),
            MistralConnectionError,
        ),
        (
            None,
            MistralRateLimitError("subscription-429", 120),
            MistralPermissionError("budget-403"),
            MistralRateLimitError,
        ),
    ],
    ids=["original-precedence", "budget-403-not-sole-error", "429-beats-budget-403"],
)
async def test_primary_precedence_and_budget_403_contract(
    monkeypatch: Any,
    whoami_error: Exception | None,
    subscription_error: Exception | None,
    budget_error: Exception | None,
    expected_type: type[Exception],
) -> None:
    client = _client()

    def endpoint(error: Exception | None) -> Any:
        async def call() -> Any:
            if error is not None:
                raise error
            return object()

        return call

    monkeypatch.setattr(client, "async_whoami", endpoint(whoami_error))
    monkeypatch.setattr(client, "async_subscription", endpoint(subscription_error))
    monkeypatch.setattr(client, "async_budget", endpoint(budget_error))
    with pytest.raises(expected_type):
        await client.async_get_data()


async def test_primary_coordinator_maps_preserved_429(
    hass: Any, config_entry_factory: Any
) -> None:
    client = SimpleNamespace(
        async_get_data=AsyncMockSideEffect(MistralRateLimitError("combined-429", 86400))
    )
    coordinator = MistralCoordinator(hass, config_entry_factory(), client)
    with pytest.raises(_CompatUpdateFailed) as caught:
        await coordinator._async_update_data()
    assert caught.value.retry_after == 86400
    assert coordinator.update_interval == timedelta(seconds=86400)


class AsyncMockSideEffect:
    """Minimal async callable used without mock assertion reprs."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def __call__(self) -> Any:
        raise self.error


async def test_admin_fast_500_cannot_mask_slow_429(
    hass: Any, config_entry_factory: Any
) -> None:
    release = asyncio.Event()
    analytics_started = asyncio.Event()

    async def rate_limit() -> Any:
        await release.wait()
        raise MistralRateLimitError("rate-429", 86400)

    async def analytics(start_ts: int, end_ts: int) -> Any:
        del start_ts, end_ts
        analytics_started.set()
        raise MistralConnectionError("analytics-500")

    client = SimpleNamespace(
        async_admin_rate_limit=rate_limit,
        async_admin_vibe_analytics=analytics,
    )
    coordinator = MistralAdminCoordinator(hass, config_entry_factory(), client)
    task = asyncio.create_task(coordinator._async_update_data())
    await asyncio.wait_for(analytics_started.wait(), 1)
    for _ in range(5):
        await asyncio.sleep(0)
    completed_before_slow_429 = task.done()
    release.set()
    caught: Exception | None = None
    try:
        await task
    except Exception as err:
        caught = err
    for _ in range(3):
        await asyncio.sleep(0)
    print(
        "M52_ADMIN_TIMING "
        + json.dumps(
            {
                "completed_before_slow_429": completed_before_slow_429,
                "final_error": type(caught).__name__ if caught else None,
            }
        )
    )
    assert not completed_before_slow_429
    assert type(caught) is _CompatUpdateFailed
    assert caught.retry_after == 86400
    assert coordinator.update_interval == timedelta(seconds=86400)


async def test_admin_auth_beats_fast_429_and_does_not_use_retry_interval(
    hass: Any, config_entry_factory: Any
) -> None:
    release = asyncio.Event()

    async def rate_limit() -> Any:
        raise MistralRateLimitError("rate-429", 86400)

    async def analytics(start_ts: int, end_ts: int) -> Any:
        del start_ts, end_ts
        await release.wait()
        raise MistralAdminAuthError("analytics-admin-401")

    client = SimpleNamespace(
        async_admin_rate_limit=rate_limit,
        async_admin_vibe_analytics=analytics,
    )
    coordinator = MistralAdminCoordinator(hass, config_entry_factory(), client)
    task = asyncio.create_task(coordinator._async_update_data())
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    caught: Exception | None = None
    try:
        await task
    except Exception as err:
        caught = err
    assert type(caught) is UpdateFailed
    assert coordinator.update_interval == ADMIN_UPDATE_INTERVAL


async def test_admin_two_429s_use_max_regardless_of_completion_order(
    hass: Any, config_entry_factory: Any
) -> None:
    release = asyncio.Event()

    async def rate_limit() -> Any:
        raise MistralRateLimitError("rate-429", 1)

    async def analytics(start_ts: int, end_ts: int) -> Any:
        del start_ts, end_ts
        await release.wait()
        raise MistralRateLimitError("analytics-429", 86400)

    client = SimpleNamespace(
        async_admin_rate_limit=rate_limit,
        async_admin_vibe_analytics=analytics,
    )
    coordinator = MistralAdminCoordinator(hass, config_entry_factory(), client)
    task = asyncio.create_task(coordinator._async_update_data())
    for _ in range(5):
        await asyncio.sleep(0)
    release.set()
    with pytest.raises(_CompatUpdateFailed) as caught:
        await task
    assert caught.value.retry_after == 86400
    assert coordinator.update_interval == timedelta(seconds=86400)


async def test_primary_real_transport_mixed_failures_preserve_429(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
) -> None:
    """Exercise status/header parsing through the real client transport path."""
    register_primary_responses(
        whoami={"status": 500},
        subscription={"status": 429, "headers": {"Retry-After": "120"}},
        budget={"status": 429, "headers": {"Retry-After": "86400"}},
    )
    client = MistralClient(PRIMARY_KEY, async_get_clientsession(hass))
    with pytest.raises(MistralRateLimitError) as caught:
        await client.async_get_data()
    assert caught.value.retry_after == 86400
    assert "/v1/billing/budget" in str(caught.value)


@pytest.mark.parametrize(
    ("retry_values", "expected"),
    [
        ((None, 120), 120),
        ((None, None), None),
        ((0, 1), 60),
        ((10**20, 86401), 86400),
    ],
    ids=["none-and-valid", "all-none", "zero-and-floor", "ceiling-tie"],
)
async def test_primary_rate_limit_retry_reduction_edges(
    monkeypatch: Any,
    retry_values: tuple[int | None, int | None],
    expected: int | None,
) -> None:
    client = _client()

    def rate_limited(value: int | None) -> Any:
        async def call() -> Any:
            raise MistralRateLimitError("rate-limit", value)

        return call

    async def budget() -> Any:
        return object()

    monkeypatch.setattr(client, "async_whoami", rate_limited(retry_values[0]))
    monkeypatch.setattr(client, "async_subscription", rate_limited(retry_values[1]))
    monkeypatch.setattr(client, "async_budget", budget)
    with pytest.raises(MistralRateLimitError) as caught:
        await client.async_get_data()
    assert caught.value.retry_after == expected


async def test_primary_cancellation_is_not_reduced_to_429(monkeypatch: Any) -> None:
    client = _client()

    async def whoami() -> Any:
        raise asyncio.CancelledError

    async def subscription() -> Any:
        raise MistralRateLimitError("subscription-429", 86400)

    async def budget() -> Any:
        return object()

    monkeypatch.setattr(client, "async_whoami", whoami)
    monkeypatch.setattr(client, "async_subscription", subscription)
    monkeypatch.setattr(client, "async_budget", budget)
    with pytest.raises(asyncio.CancelledError):
        await client.async_get_data()


_M5_ROUND2_LOGGER = "custom_components.mistral_vibe_usage.coordinator"
_M5_ROUND2_ADMIN_CATEGORY = (
    "Mistral Admin API refresh failed (category=other); admin sensors unavailable"
)
_M5_ROUND2_ADMIN_GENERIC = (
    "Error fetching Mistral Vibe Usage Admin data: Mistral Admin API update failed"
)
_M5_ROUND2_PRIMARY_GENERIC = (
    "Error fetching Mistral Vibe Usage data: Mistral API update failed"
)


def _m5_round2_records(
    caplog: pytest.LogCaptureFixture,
) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == _M5_ROUND2_LOGGER]


def _assert_m5_round2_logs_safe(
    caplog: pytest.LogCaptureFixture,
    canary: str,
    canaries_absent: Any,
) -> None:
    """Assert safe logging without printing sensitive values on failure."""
    no_canary = canary not in caplog.text and canaries_absent(caplog.text)
    no_exc_info = all(
        record.exc_info is None and record.exc_text is None
        for record in _m5_round2_records(caplog)
    )
    no_traceback = "Traceback (most recent call last)" not in caplog.text
    assert no_canary
    assert no_exc_info
    assert no_traceback


def _m5_round2_admin_client(canary: str) -> SimpleNamespace:
    async def rate_limit() -> Any:
        raise ValueError(canary)

    async def analytics(start_ts: int, end_ts: int) -> Any:
        del start_ts, end_ts
        return []

    return SimpleNamespace(
        async_admin_rate_limit=rate_limit,
        async_admin_vibe_analytics=analytics,
    )


async def test_m5_round2_admin_initial_unexpected_error_is_safe(
    hass: Any,
    config_entry_factory: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    """An unexpected Admin error becomes one fixed, categorized failure."""
    canary = "m5-round2-admin-initial-canary"
    client = _m5_round2_admin_client(canary)
    coordinator = MistralAdminCoordinator(hass, config_entry_factory(), client)
    caplog.set_level(logging.WARNING, logger=_M5_ROUND2_LOGGER)

    await coordinator.async_refresh()

    _assert_m5_round2_logs_safe(caplog, canary, canaries_absent)
    messages = [record.getMessage() for record in _m5_round2_records(caplog)]
    error = coordinator.last_exception
    logs_ok = messages == [_M5_ROUND2_ADMIN_CATEGORY, _M5_ROUND2_ADMIN_GENERIC]
    error_type_ok = type(error) is UpdateFailed
    fixed_message_ok = str(error) == "Mistral Admin API update failed"
    unchained_ok = (
        error is not None and error.__cause__ is None and error.__suppress_context__
    )
    assert logs_ok
    assert error_type_ok
    assert fixed_message_ok
    assert unchained_ok
    assert coordinator.last_update_success is False


async def test_m5_round2_admin_repeated_unexpected_error_is_silent(
    hass: Any,
    config_entry_factory: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    """The second consecutive unexpected Admin failure emits no logs."""
    canary = "m5-round2-admin-repeated-canary"
    client = _m5_round2_admin_client(canary)
    coordinator = MistralAdminCoordinator(hass, config_entry_factory(), client)
    caplog.set_level(logging.WARNING, logger=_M5_ROUND2_LOGGER)

    await coordinator.async_refresh()
    first_records = _m5_round2_records(caplog)
    first_messages = [record.getMessage() for record in first_records]
    await coordinator.async_refresh()

    _assert_m5_round2_logs_safe(caplog, canary, canaries_absent)
    second_records = _m5_round2_records(caplog)
    second_messages = [record.getMessage() for record in second_records]
    error = coordinator.last_exception
    first_poll_ok = first_messages == [
        _M5_ROUND2_ADMIN_CATEGORY,
        _M5_ROUND2_ADMIN_GENERIC,
    ]
    second_poll_silent = (
        len(second_records) == len(first_records) and second_messages == first_messages
    )
    fixed_message_ok = str(error) == "Mistral Admin API update failed"
    assert first_poll_ok
    assert second_poll_silent
    assert fixed_message_ok
    assert coordinator.last_update_success is False


async def test_m5_round2_admin_slow_unexpected_error_is_safe(
    hass: Any,
    config_entry_factory: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    """Endpoint order selects a slow ValueError over a fast connection error."""
    canary = "m5-round2-admin-mixed-canary"
    rate_limit_started = asyncio.Event()
    release_rate_limit = asyncio.Event()
    completion_order: list[str] = []

    async def rate_limit() -> Any:
        rate_limit_started.set()
        await release_rate_limit.wait()
        completion_order.append("value-error")
        raise ValueError(canary)

    async def analytics(start_ts: int, end_ts: int) -> Any:
        del start_ts, end_ts
        await rate_limit_started.wait()
        release_rate_limit.set()
        completion_order.append("connection")
        raise MistralConnectionError("fast-analytics-connection")

    client = SimpleNamespace(
        async_admin_rate_limit=rate_limit,
        async_admin_vibe_analytics=analytics,
    )
    coordinator = MistralAdminCoordinator(hass, config_entry_factory(), client)
    caplog.set_level(logging.WARNING, logger=_M5_ROUND2_LOGGER)

    await coordinator.async_refresh()

    _assert_m5_round2_logs_safe(caplog, canary, canaries_absent)
    messages = [record.getMessage() for record in _m5_round2_records(caplog)]
    error = coordinator.last_exception
    timing_ok = completion_order == ["connection", "value-error"]
    logs_ok = messages == [_M5_ROUND2_ADMIN_CATEGORY, _M5_ROUND2_ADMIN_GENERIC]
    error_type_ok = type(error) is UpdateFailed
    fixed_message_ok = str(error) == "Mistral Admin API update failed"
    assert timing_ok
    assert logs_ok
    assert error_type_ok
    assert fixed_message_ok
    assert coordinator.last_update_success is False


async def test_m5_round2_admin_cancellation_still_propagates(
    hass: Any,
    config_entry_factory: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    """The new Exception handler does not swallow CancelledError."""
    canary = "m5-round2-admin-cancellation-canary"

    async def rate_limit() -> Any:
        raise ValueError(canary)

    async def analytics(start_ts: int, end_ts: int) -> Any:
        del start_ts, end_ts
        raise asyncio.CancelledError

    client = SimpleNamespace(
        async_admin_rate_limit=rate_limit,
        async_admin_vibe_analytics=analytics,
    )
    coordinator = MistralAdminCoordinator(hass, config_entry_factory(), client)
    caplog.set_level(logging.WARNING, logger=_M5_ROUND2_LOGGER)

    with pytest.raises(asyncio.CancelledError):
        await coordinator.async_refresh()

    _assert_m5_round2_logs_safe(caplog, canary, canaries_absent)


async def test_m5_round2_primary_unexpected_error_is_safe(
    hass: Any,
    config_entry_factory: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    """An unexpected primary error cannot reach HA's exception logger."""
    canary = "m5-round2-primary-canary"

    async def get_data() -> Any:
        raise ValueError(canary)

    client = SimpleNamespace(async_get_data=get_data)
    coordinator = MistralCoordinator(hass, config_entry_factory(), client)
    caplog.set_level(logging.WARNING, logger=_M5_ROUND2_LOGGER)

    await coordinator.async_refresh()

    _assert_m5_round2_logs_safe(caplog, canary, canaries_absent)
    messages = [record.getMessage() for record in _m5_round2_records(caplog)]
    error = coordinator.last_exception
    logs_ok = messages == [_M5_ROUND2_PRIMARY_GENERIC]
    error_type_ok = type(error) is UpdateFailed
    fixed_message_ok = str(error) == "Mistral API update failed"
    unchained_ok = (
        error is not None and error.__cause__ is None and error.__suppress_context__
    )
    assert logs_ok
    assert error_type_ok
    assert fixed_message_ok
    assert unchained_ok
    assert coordinator.last_update_success is False
