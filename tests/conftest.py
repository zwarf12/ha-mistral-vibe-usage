"""Shared fixtures for the Mistral Vibe Usage test suite."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import Any

import pytest
from homeassistant.const import CONF_API_KEY, CONF_SCAN_INTERVAL
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mistral_vibe_usage.const import (
    ADMIN_API_BASE,
    BUDGET_URL,
    CONF_ADMIN_API_KEY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SUBSCRIPTION_URL,
    WHOAMI_URL,
)

PRIMARY_KEY = "primary-test-canary"
ADMIN_KEY = "admin-test-canary"
CUSTOMER_ID = "cus_test_123"
RESET_AT = "2027-03-01T00:00:00Z"

ADMIN_RATE_LIMIT_URL = f"{ADMIN_API_BASE}/rate-limit"
ADMIN_ANALYTICS_URL = f"{ADMIN_API_BASE}/analytics/vibe/code/usage/by_workspace"
ADMIN_ANALYTICS_FALLBACK_URL = f"{ADMIN_API_BASE}/analytics/vibe/usage/by_workspace"

PRIMARY_SENSOR_KEYS = frozenset(
    {
        "vibe_usage_percentage",
        "vibe_budget_used",
        "vibe_budget_remaining",
        "vibe_budget_limit",
        "vibe_reset_at",
        "vibe_days_until_reset",
        "vibe_pace_per_day",
        "vibe_projected_percentage",
        "api_usage_percentage",
        "api_budget_used",
        "api_budget_remaining",
        "api_budget_limit",
        "api_reset_at",
        "api_days_until_reset",
        "api_pace_per_day",
        "api_projected_percentage",
        "vibe_week_usage_percentage",
        "vibe_5h_usage_percentage",
        "plan_name",
        "organization_name",
    }
)
ADMIN_SENSOR_KEYS = frozenset(
    {
        "admin_requests_per_second",
        "admin_vibe_tokens_input",
        "admin_vibe_tokens_output",
        "admin_vibe_tokens_cached",
        "admin_vibe_sessions",
    }
)
BINARY_SENSOR_KEYS = frozenset({"vibe_payg", "api_payg", "vibe_over_pace"})

WHOAMI_PAYLOAD = {
    "plan_type": "INDIVIDUAL",
    "plan_name": "Vibe Individual",
    "customer_id": CUSTOMER_ID,
    "organization_id": "org_test_123",
    "organization_name": "Test Org",
    "workspace_id": "wrk_test_123",
    "workspace_name": "Test Workspace",
    "organization_kind": "individual",
    "api_base": "https://api.mistral.ai",
    "vibe_base": "https://console.mistral.ai",
    "primitive_access_scope": "vibe",
    "is_vibe_api_key": True,
}

SUBSCRIPTION_PAYLOAD = {
    "plan_name": "Vibe Individual",
    "payg_enabled": False,
    "vibe_payg_enabled": False,
    "enterprise": False,
}

BUDGET_PAYLOAD = {
    "vibe_budget": {
        "usage_percentage": 30.864,
        "initial_budget": "400.00",
        "currency": "EUR",
        "reset_at": RESET_AT,
        "payg_enabled": False,
        "windows": [
            {
                "name": "month",
                "counts_for": "customer",
                "amount": "400.00",
                "used": "123.456",
                "usage_percentage": "30.864",
                "resets_at": RESET_AT,
            }
        ],
    },
    "api_budget": {
        "usage_percentage": 0,
        "initial_budget": "40.00",
        "currency": "EUR",
        "reset_at": RESET_AT,
        "payg_enabled": False,
        "windows": [
            {
                "name": "month",
                "counts_for": "customer",
                "amount": "40.00",
                "used": "0.00",
                "usage_percentage": "0",
                "resets_at": RESET_AT,
            }
        ],
    },
    "merged": {"usage_percentage": 999, "initial_budget": "999999"},
}

ADMIN_RATE_LIMIT_PAYLOAD = {
    "requests_per_second": "12",
    "tokens_limits_by_model": {
        "mistral-large": {
            "tokens_per_minute": "120000",
            "tokens_per_month": 1000000,
        }
    },
}

ADMIN_ANALYTICS_PAYLOAD = {
    "consumed_tokens": [
        {
            "day": "2027-02-13",
            "model": "mistral-large",
            "cached_tokens": "10",
            "input_tokens": "20",
            "output_tokens": "30",
        },
        {
            "day": "2027-02-12",
            "model": "mistral-small",
            "cached_tokens": 1,
            "input_tokens": 2,
            "output_tokens": 3,
        },
    ],
    "sessions": [{"day": "2027-02-13", "nb_sessions": "4"}],
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: Any) -> Any:
    """Enable custom integrations using the pinned harness's legacy fixture."""
    yield


@pytest.fixture
def whoami_payload() -> dict[str, Any]:
    """Return an isolated whoami payload."""
    return deepcopy(WHOAMI_PAYLOAD)


@pytest.fixture
def subscription_payload() -> dict[str, Any]:
    """Return an isolated subscription payload."""
    return deepcopy(SUBSCRIPTION_PAYLOAD)


@pytest.fixture
def budget_payload() -> dict[str, Any]:
    """Return an isolated budget payload, including the ignored merged field."""
    return deepcopy(BUDGET_PAYLOAD)


@pytest.fixture
def admin_rate_limit_payload() -> dict[str, Any]:
    """Return an isolated Admin rate-limit payload."""
    return deepcopy(ADMIN_RATE_LIMIT_PAYLOAD)


@pytest.fixture
def admin_analytics_payload() -> dict[str, Any]:
    """Return an isolated Admin analytics payload."""
    return deepcopy(ADMIN_ANALYTICS_PAYLOAD)


@pytest.fixture
def config_entry_factory() -> Callable[..., MockConfigEntry]:
    """Build a synthetic config entry with selective overrides."""

    def factory(**overrides: Any) -> MockConfigEntry:
        values: dict[str, Any] = {
            "domain": DOMAIN,
            "title": "Test Org",
            "unique_id": CUSTOMER_ID,
            "data": {CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: None},
            "options": {CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL},
            "version": 1,
            "minor_version": 1,
        }
        values.update(overrides)
        return MockConfigEntry(**values)

    return factory


@pytest.fixture
def register_response() -> Callable[..., None]:
    """Register one ordered aiohttp mock response."""

    def register(
        aioclient_mock: Any,
        url: str,
        *,
        status: int = 200,
        payload: Any = None,
        text: str | None = None,
        exc: Exception | None = None,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        if payload is not None:
            kwargs["json"] = payload
        if text is not None:
            kwargs["text"] = text
        if exc is not None:
            kwargs["exc"] = exc
        if headers is not None:
            kwargs["headers"] = headers
        aioclient_mock.get(url, status=status, **kwargs)

    return register


@pytest.fixture
def register_primary_responses(
    aioclient_mock: Any,
    whoami_payload: dict[str, Any],
    subscription_payload: dict[str, Any],
    budget_payload: dict[str, Any],
) -> Callable[..., None]:
    """Register primary endpoint defaults, overridden per endpoint by kwargs.

    Each override accepts normal ``AiohttpClientMocker.get`` keyword arguments,
    for example ``budget={"status": 403}`` or ``whoami={"exc": TimeoutError()}``.
    """

    def register(
        *,
        whoami: dict[str, Any] | None = None,
        subscription: dict[str, Any] | None = None,
        budget: dict[str, Any] | None = None,
    ) -> None:
        endpoints = (
            (WHOAMI_URL, whoami_payload, whoami),
            (SUBSCRIPTION_URL, subscription_payload, subscription),
            (BUDGET_URL, budget_payload, budget),
        )
        for url, default_payload, override in endpoints:
            kwargs: dict[str, Any] = {
                "status": 200,
                "json": deepcopy(default_payload),
            }
            options = override or {}
            kwargs.update(options)
            if "text" in options and "json" not in options:
                kwargs.pop("json")
            aioclient_mock.get(url, **kwargs)

    return register


@pytest.fixture
def register_admin_responses(
    aioclient_mock: Any,
    admin_rate_limit_payload: dict[str, Any],
    admin_analytics_payload: dict[str, Any],
) -> Callable[..., None]:
    """Register successful Admin rate-limit and primary analytics routes."""

    def register(
        *,
        rate_limit: dict[str, Any] | None = None,
        analytics: dict[str, Any] | None = None,
        analytics_url: str = ADMIN_ANALYTICS_URL,
    ) -> None:
        rate_kwargs: dict[str, Any] = {
            "status": 200,
            "json": deepcopy(admin_rate_limit_payload),
        }
        rate_options = rate_limit or {}
        rate_kwargs.update(rate_options)
        if "text" in rate_options and "json" not in rate_options:
            rate_kwargs.pop("json")
        aioclient_mock.get(ADMIN_RATE_LIMIT_URL, **rate_kwargs)

        analytics_kwargs: dict[str, Any] = {
            "status": 200,
            "json": deepcopy(admin_analytics_payload),
        }
        analytics_options = analytics or {}
        analytics_kwargs.update(analytics_options)
        if "text" in analytics_options and "json" not in analytics_options:
            analytics_kwargs.pop("json")
        aioclient_mock.get(analytics_url, **analytics_kwargs)

    return register


@pytest.fixture
def canaries_absent() -> Callable[[str], bool]:
    """Return a boolean-only canary check suitable for scoped assertions."""

    def absent(value: str) -> bool:
        return PRIMARY_KEY not in value and ADMIN_KEY not in value

    return absent
