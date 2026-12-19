"""Parser and mocked-transport tests for the Mistral API client."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import format_datetime
from typing import Any

import aiohttp
import pytest
from conftest import (
    ADMIN_ANALYTICS_FALLBACK_URL,
    ADMIN_ANALYTICS_URL,
    ADMIN_KEY,
    ADMIN_RATE_LIMIT_URL,
    CUSTOMER_ID,
    PRIMARY_KEY,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mistral_vibe_usage.api import (
    MAX_RESPONSE_BYTES,
    MistralAdminAuthError,
    MistralAuthError,
    MistralClient,
    MistralConnectionError,
    MistralError,
    MistralPermissionError,
    MistralRateLimitError,
    MistralResponseError,
    parse_budget,
    parse_subscription,
    parse_whoami,
)
from custom_components.mistral_vibe_usage.const import (
    SUBSCRIPTION_URL,
    WHOAMI_URL,
)

UTC = timezone.utc
UNSET = object()


class TrackingContent:
    """Minimal streamed response body with iteration tracking."""

    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.iterated = False

    def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        """Return an async chunk iterator, ignoring the requested chunk size."""
        del size
        self.iterated = True
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            yield chunk


class FakeResponse:
    """Minimal aiohttp response context manager for transport edge tests."""

    def __init__(
        self,
        *,
        status: int = 200,
        body: bytes = b"{}",
        content_length: Any = UNSET,
        content: TrackingContent | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self.content_length = len(body) if content_length is UNSET else content_length
        self.content = content or TrackingContent(body)
        self.headers = headers or {}

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class SpySession:
    """Record get calls and return a fake response without following redirects."""

    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((url, kwargs))
        return self.response


def make_client(hass: Any, *, admin: bool = True) -> MistralClient:
    """Build a client around HA's aioclient-mock-compatible session."""
    return MistralClient(
        PRIMARY_KEY,
        async_get_clientsession(hass),
        admin_api_key=ADMIN_KEY if admin else None,
    )


def assert_exception_canaries_absent(
    err: Exception, caplog: pytest.LogCaptureFixture, canaries_absent: Any
) -> None:
    """Check only exception display and captured logs for credential leaks."""
    str_ok = canaries_absent(str(err))
    repr_ok = canaries_absent(repr(err))
    log_ok = canaries_absent(caplog.text)
    assert str_ok
    assert repr_ok
    assert log_ok


def minimal_budget_payload() -> dict[str, Any]:
    """Return a mutable minimal budget payload for parser edge cases."""
    return {
        "vibe_budget": {
            "usage_percentage": 1,
            "initial_budget": "10.00",
            "currency": "EUR",
            "reset_at": "2027-04-01T00:00:00Z",
            "windows": [{"name": "month", "resets_at": "2027-04-01T00:00:00Z"}],
        },
        "api_budget": None,
    }


def test_parse_whoami_happy_path(whoami_payload: dict[str, Any]) -> None:
    result = parse_whoami(whoami_payload)
    assert result.plan_type == "INDIVIDUAL"
    assert result.plan_name == "Vibe Individual"
    assert result.customer_id == CUSTOMER_ID
    assert result.organization_id == "org_test_123"
    assert result.organization_name == "Test Org"
    assert result.workspace_id == "wrk_test_123"
    assert result.workspace_name == "Test Workspace"
    assert result.is_vibe_api_key is True


def test_parse_subscription_happy_path(
    subscription_payload: dict[str, Any],
) -> None:
    result = parse_subscription(subscription_payload)
    assert result.plan_name == "Vibe Individual"
    assert result.payg_enabled is False
    assert result.vibe_payg_enabled is False
    assert result.enterprise is False


def test_parse_budget_happy_path(budget_payload: dict[str, Any]) -> None:
    result = parse_budget(budget_payload)
    vibe = result.vibe_budget
    api = result.api_budget
    assert vibe is not None
    assert api is not None

    assert vibe.usage_percentage == 30.864
    assert vibe.initial_budget == Decimal("400.00")
    assert vibe.currency == "EUR"
    assert vibe.reset_at == datetime(2027, 3, 1, tzinfo=UTC)
    assert vibe.reset_at.tzinfo is not None
    assert vibe.usable is True
    assert len(vibe.windows) == 1
    month = vibe.window_named("month")
    assert month is not None
    assert month.amount == Decimal("400.00")
    assert month.used == Decimal("123.456")
    assert month.usage_percentage == 30.864
    assert month.resets_at == vibe.reset_at

    assert api.usage_percentage == 0
    assert api.initial_budget == Decimal("40.00")
    assert api.windows[0].used == Decimal("0.00")
    assert api.windows[0].amount == Decimal("40.00")
    assert api.usable is True
    assert not hasattr(result, "merged")
    assert vibe.usage_percentage != 999


def test_parse_budget_does_not_clamp_over_100_percent(
    budget_payload: dict[str, Any],
) -> None:
    budget_payload["vibe_budget"]["usage_percentage"] = "125.5"
    budget_payload["vibe_budget"]["windows"][0]["usage_percentage"] = 150.25
    vibe = parse_budget(budget_payload).vibe_budget
    assert vibe is not None
    assert vibe.usage_percentage == 125.5
    assert vibe.windows[0].usage_percentage == 150.25


@pytest.mark.parametrize("windows", [None, []])
def test_parse_budget_null_or_empty_windows(windows: Any) -> None:
    payload = minimal_budget_payload()
    payload["vibe_budget"]["windows"] = windows
    vibe = parse_budget(payload).vibe_budget
    assert vibe is not None
    assert vibe.windows == ()


def test_parse_budget_missing_windows_and_null_budgets() -> None:
    result = parse_budget({"vibe_budget": {"initial_budget": "1"}})
    assert result.vibe_budget is not None
    assert result.vibe_budget.windows == ()
    assert result.api_budget is None
    assert parse_budget({}).vibe_budget is None
    assert parse_budget({"vibe_budget": None, "api_budget": None}).api_budget is None


def test_window_names_are_preserved_and_found_by_name() -> None:
    names = ["unknown", "5h", "week", "seat_month", "month"]
    payload = minimal_budget_payload()
    payload["vibe_budget"]["windows"] = [{"name": name} for name in names]
    vibe = parse_budget(payload).vibe_budget
    assert vibe is not None
    assert tuple(window.name for window in vibe.windows) == tuple(names)
    for name in names:
        window = vibe.window_named(name)
        assert window is not None
        assert window.name == name
    assert vibe.window_named("missing") is None


def test_numeric_strings_keep_full_decimal_precision() -> None:
    payload = minimal_budget_payload()
    payload["vibe_budget"]["initial_budget"] = "0.1000000000000000000001"
    payload["vibe_budget"]["windows"][0]["used"] = "0.0000000000000000000002"
    payload["vibe_budget"]["windows"][0]["amount"] = 25
    vibe = parse_budget(payload).vibe_budget
    assert vibe is not None
    assert vibe.initial_budget == Decimal("0.1000000000000000000001")
    assert vibe.windows[0].used == Decimal("0.0000000000000000000002")
    assert vibe.windows[0].amount == Decimal("25")


def test_null_currency_is_not_usable() -> None:
    payload = minimal_budget_payload()
    payload["vibe_budget"]["currency"] = None
    vibe = parse_budget(payload).vibe_budget
    assert vibe is not None
    assert vibe.currency is None
    assert vibe.usable is False


@pytest.mark.parametrize("initial_budget", [None, 0, "0.00", -1, "-0.01"])
def test_non_positive_or_missing_budget_is_not_usable(initial_budget: Any) -> None:
    payload = minimal_budget_payload()
    payload["vibe_budget"]["initial_budget"] = initial_budget
    vibe = parse_budget(payload).vibe_budget
    assert vibe is not None
    assert vibe.usable is False
    assert vibe.usage_percentage == 1


def test_null_reset_timestamps_are_none() -> None:
    payload = minimal_budget_payload()
    payload["vibe_budget"]["reset_at"] = None
    payload["vibe_budget"]["windows"][0]["resets_at"] = None
    vibe = parse_budget(payload).vibe_budget
    assert vibe is not None
    assert vibe.reset_at is None
    assert vibe.windows[0].resets_at is None


def test_naive_timestamps_are_accepted_as_utc() -> None:
    payload = minimal_budget_payload()
    payload["vibe_budget"]["reset_at"] = "2027-04-01T00:00:00"
    payload["vibe_budget"]["windows"][0]["resets_at"] = "2027-03-31 23:00:00"
    vibe = parse_budget(payload).vibe_budget
    assert vibe is not None
    assert vibe.reset_at == datetime(2027, 4, 1, tzinfo=UTC)
    assert vibe.windows[0].resets_at == datetime(2027, 3, 31, 23, tzinfo=UTC)


def test_aware_timestamps_are_normalized_to_utc() -> None:
    payload = minimal_budget_payload()
    payload["vibe_budget"]["reset_at"] = "2027-04-01T02:30:00+02:30"
    vibe = parse_budget(payload).vibe_budget
    assert vibe is not None
    assert vibe.reset_at == datetime(2027, 4, 1, tzinfo=UTC)
    assert vibe.reset_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "timestamp",
    ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"],
)
@pytest.mark.parametrize("field", ["reset_at", "resets_at"])
def test_boundary_timestamp_overflow_is_field_specific(
    timestamp: str, field: str
) -> None:
    payload = minimal_budget_payload()
    if field == "reset_at":
        payload["vibe_budget"][field] = timestamp
        path = "vibe_budget.reset_at"
    else:
        payload["vibe_budget"]["windows"][0][field] = timestamp
        path = "vibe_budget.windows[0].resets_at"
    with pytest.raises(MistralResponseError, match=re.escape(path)):
        parse_budget(payload)


@pytest.mark.parametrize("timestamp", ["not-a-time", "", 123, [], {}])
def test_invalid_or_wrong_type_timestamps_raise_response_error(
    timestamp: Any,
) -> None:
    payload = minimal_budget_payload()
    payload["vibe_budget"]["reset_at"] = timestamp
    with pytest.raises(MistralResponseError, match=re.escape("vibe_budget.reset_at")):
        parse_budget(payload)


@pytest.mark.parametrize(
    ("payload", "path"),
    [
        (None, "payload"),
        ([], "payload"),
        ("bad", "payload"),
        ({"vibe_budget": []}, "vibe_budget"),
        ({"vibe_budget": {"windows": {}}}, "vibe_budget.windows"),
        ({"vibe_budget": {"windows": [None]}}, "vibe_budget.windows[0]"),
        ({"vibe_budget": {"windows": [{}]}}, "vibe_budget.windows[0].name"),
        (
            {"vibe_budget": {"initial_budget": "not-money"}},
            "vibe_budget.initial_budget",
        ),
        (
            {"vibe_budget": {"windows": [{"name": "month", "used": "bad"}]}},
            "vibe_budget.windows[0].used",
        ),
        (
            {"vibe_budget": {"usage_percentage": "bad"}},
            "vibe_budget.usage_percentage",
        ),
        ({"vibe_budget": {"initial_budget": "NaN"}}, "vibe_budget.initial_budget"),
        (
            {"vibe_budget": {"initial_budget": "Infinity"}},
            "vibe_budget.initial_budget",
        ),
    ],
)
def test_malformed_budget_structures_raise_response_error(
    payload: Any, path: str
) -> None:
    with pytest.raises(MistralResponseError, match=re.escape(path)):
        parse_budget(payload)


@pytest.mark.parametrize("payload", [None, [], {}, {"customer_id": 4}])
def test_malformed_whoami_raises_response_error(payload: Any) -> None:
    with pytest.raises(MistralResponseError):
        parse_whoami(payload)


def test_malformed_subscription_raises_response_error() -> None:
    with pytest.raises(MistralResponseError, match="payload"):
        parse_subscription([])


def test_deep_decimal_recursion_error_is_wrapped() -> None:
    value: Any = None
    for _ in range(2000):
        value = [value]
    payload = minimal_budget_payload()
    payload["vibe_budget"]["initial_budget"] = value
    with pytest.raises(
        MistralResponseError, match=re.escape("vibe_budget.initial_budget")
    ) as caught:
        parse_budget(payload)
    assert not isinstance(caught.value, RecursionError)


async def test_primary_401_raises_auth_error(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    caplog.set_level(logging.DEBUG)
    register_primary_responses(whoami={"status": 401})
    with pytest.raises(MistralAuthError) as caught:
        await make_client(hass).async_whoami()
    assert not isinstance(caught.value, MistralAdminAuthError)
    assert_exception_canaries_absent(caught.value, caplog, canaries_absent)


async def test_direct_budget_403_raises_permission_error(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    register_primary_responses(budget={"status": 403})
    with pytest.raises(MistralPermissionError):
        await make_client(hass).async_budget()


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Retry-After": "120"}, 120),
        ({}, None),
        ({"Retry-After": "invalid"}, None),
        ({"Retry-After": "-1"}, None),
    ],
)
async def test_429_retry_after_delta_seconds(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    headers: dict[str, str],
    expected: int | None,
) -> None:
    register_primary_responses(whoami={"status": 429, "headers": headers})
    with pytest.raises(MistralRateLimitError) as caught:
        await make_client(hass).async_whoami()
    assert caught.value.retry_after == expected


async def test_429_retry_after_http_date(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    freezer: Any,
) -> None:
    now = datetime(2026, 12, 18, tzinfo=UTC)
    freezer.move_to(now)
    retry_at = now + timedelta(seconds=120)
    headers = {"Retry-After": format_datetime(retry_at, usegmt=True)}
    register_primary_responses(whoami={"status": 429, "headers": headers})
    with pytest.raises(MistralRateLimitError) as caught:
        await make_client(hass).async_whoami()
    assert caught.value.retry_after == 120


async def test_500_raises_connection_error(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    register_primary_responses(whoami={"status": 500})
    with pytest.raises(MistralConnectionError):
        await make_client(hass).async_whoami()


@pytest.mark.parametrize(
    "error", [asyncio.TimeoutError(), aiohttp.ClientConnectionError()]
)
async def test_timeout_and_connection_errors_are_wrapped(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    error: Exception,
) -> None:
    register_primary_responses(whoami={"exc": error})
    with pytest.raises(MistralConnectionError):
        await make_client(hass).async_whoami()


async def test_malformed_json_raises_response_error(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    register_primary_responses(whoami={"text": "{not-json"})
    with pytest.raises(MistralResponseError) as caught:
        await make_client(hass).async_whoami()
    assert caught.value.status == 200


async def test_non_mapping_json_raises_response_error(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    register_primary_responses(whoami={"json": []})
    with pytest.raises(MistralResponseError, match="top-level"):
        await make_client(hass).async_whoami()


async def test_invalid_schema_raises_response_error(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    register_primary_responses(whoami={"json": {}})
    with pytest.raises(MistralResponseError, match="customer_id"):
        await make_client(hass).async_whoami()


async def test_deep_json_recursion_error_is_wrapped(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    deep_json = "[" * 10000 + "]" * 10000
    register_primary_responses(whoami={"text": deep_json})
    with pytest.raises(MistralResponseError) as caught:
        await make_client(hass).async_whoami()
    assert caught.value.status == 200
    assert not isinstance(caught.value, RecursionError)


async def test_admin_401_is_distinguishable_and_safe(
    hass: Any,
    aioclient_mock: Any,
    register_admin_responses: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    caplog.set_level(logging.DEBUG)
    register_admin_responses(rate_limit={"status": 401})
    with pytest.raises(MistralAdminAuthError) as caught:
        await make_client(hass).async_admin_rate_limit()
    assert isinstance(caught.value, MistralAuthError)
    assert type(caught.value) is MistralAdminAuthError
    admin_label_ok = "ADMIN" in str(caught.value)
    assert admin_label_ok
    assert_exception_canaries_absent(caught.value, caplog, canaries_absent)


async def test_async_get_data_degrades_only_budget_403(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    register_primary_responses(budget={"status": 403})
    data = await make_client(hass).async_get_data()
    assert data.whoami.customer_id == CUSTOMER_ID
    assert data.budget is None
    assert data.budget_permission_denied is True
    assert data.fetched_at.tzinfo is not None
    assert data.fetched_at.utcoffset() == timedelta(0)


async def test_async_get_data_whoami_401_takes_precedence_over_budget_403(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    register_primary_responses(whoami={"status": 401}, budget={"status": 403})
    with pytest.raises(MistralAuthError) as caught:
        await make_client(hass).async_get_data()
    assert not isinstance(caught.value, MistralAdminAuthError)


async def test_primary_and_admin_headers_are_isolated(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    register_admin_responses: Any,
) -> None:
    register_primary_responses()
    register_admin_responses()
    client = make_client(hass)
    await client.async_whoami()
    await client.async_admin_rate_limit()

    assert len(aioclient_mock.mock_calls) == 2
    primary_headers = aioclient_mock.mock_calls[0][3]
    admin_headers = aioclient_mock.mock_calls[1][3]
    primary_ok = (
        primary_headers.get("Authorization") == f"Bearer {PRIMARY_KEY}"
        and "x-api-key" not in primary_headers
        and ADMIN_KEY not in str(primary_headers)
    )
    admin_ok = (
        admin_headers.get("x-api-key") == ADMIN_KEY
        and "Authorization" not in admin_headers
        and PRIMARY_KEY not in str(admin_headers)
    )
    assert primary_ok
    assert admin_ok


async def test_admin_method_without_key_makes_no_http_call(
    hass: Any, aioclient_mock: Any
) -> None:
    with pytest.raises(MistralError, match="not configured"):
        await make_client(hass, admin=False).async_admin_rate_limit()
    assert aioclient_mock.call_count == 0


async def test_admin_analytics_404_fallback_and_aggregation(
    hass: Any, aioclient_mock: Any
) -> None:
    payload = {
        "consumed_tokens": [
            {
                "day": "2026-12-17",
                "model": "one",
                "cached_tokens": "1",
                "input_tokens": "2",
                "output_tokens": 3,
                "nb_sessions": 100,
            },
            {
                "date": "2026-12-17",
                "model": "two",
                "cached_tokens": 4,
                "input_tokens": "5",
                "output_tokens": "6",
                "nb_sessions": 100,
            },
            {
                "day": "2026-12-16",
                "cached_tokens": 7,
                "input_tokens": 8,
                "output_tokens": 9,
            },
        ],
        "sessions": [
            {"day": "2026-12-17", "nb_sessions": "7"},
            {"day": "2026-12-17", "nb_sessions": 2},
        ],
    }
    aioclient_mock.get(ADMIN_ANALYTICS_URL, status=404, json={})
    aioclient_mock.get(ADMIN_ANALYTICS_FALLBACK_URL, status=200, json=payload)

    days = await make_client(hass).async_admin_vibe_analytics(100, 200)
    assert len(days) == 2
    latest, older = days[1], days[0]
    assert latest.day.isoformat() == "2026-12-17"
    assert latest.cached_tokens == 5
    assert latest.input_tokens == 7
    assert latest.output_tokens == 9
    assert latest.sessions == 9
    assert older.input_tokens == 8
    assert older.sessions == 0

    assert aioclient_mock.call_count == 2
    for call in aioclient_mock.mock_calls:
        url = call[1]
        assert url.query.get("start_time") == "100"
        assert url.query.get("end_time") == "200"


@pytest.mark.parametrize(
    ("status", "exception_type"),
    [
        (401, MistralAdminAuthError),
        (500, MistralConnectionError),
        (302, MistralResponseError),
    ],
)
async def test_admin_analytics_falls_back_only_on_404(
    hass: Any,
    aioclient_mock: Any,
    status: int,
    exception_type: type[Exception],
) -> None:
    aioclient_mock.get(ADMIN_ANALYTICS_URL, status=status, json={})
    aioclient_mock.get(ADMIN_ANALYTICS_FALLBACK_URL, status=200, json={})
    with pytest.raises(exception_type):
        await make_client(hass).async_admin_vibe_analytics(100, 200)
    assert aioclient_mock.call_count == 1


def exact_cap_subscription_body() -> bytes:
    """Build valid subscription JSON whose encoded size is exactly the cap."""
    prefix = b'{"plan_name":"Vibe","padding":"'
    suffix = b'"}'
    body = prefix + b"x" * (MAX_RESPONSE_BYTES - len(prefix) - len(suffix)) + suffix
    assert len(body) == MAX_RESPONSE_BYTES
    return body


@pytest.mark.parametrize("declare_length", [True, False])
async def test_response_size_exact_cap_is_accepted(declare_length: bool) -> None:
    assert MAX_RESPONSE_BYTES == 10485760
    body = exact_cap_subscription_body()
    content = TrackingContent(body)
    response = FakeResponse(
        body=body,
        content=content,
        content_length=len(body) if declare_length else None,
    )
    session = SpySession(response)
    client = MistralClient(PRIMARY_KEY, session)  # type: ignore[arg-type]
    result = await client.async_subscription()
    assert result.plan_name == "Vibe"
    assert content.iterated is True


async def test_response_size_cap_plus_one_content_length_rejects_before_body() -> None:
    content = TrackingContent(b"{}")
    response = FakeResponse(
        status=200,
        content=content,
        content_length=MAX_RESPONSE_BYTES + 1,
    )
    session = SpySession(response)
    client = MistralClient(PRIMARY_KEY, session)  # type: ignore[arg-type]
    with pytest.raises(MistralResponseError) as caught:
        await client._get_json(SUBSCRIPTION_URL)
    assert caught.value.status == 200
    size_in_error_ok = str(MAX_RESPONSE_BYTES) in str(caught.value)
    assert size_in_error_ok
    assert content.iterated is False


async def test_response_size_cap_plus_one_chunked_stream_is_rejected() -> None:
    content = TrackingContent(b"x" * MAX_RESPONSE_BYTES, b"x")
    response = FakeResponse(status=200, content=content, content_length=None)
    session = SpySession(response)
    client = MistralClient(PRIMARY_KEY, session)  # type: ignore[arg-type]
    with pytest.raises(MistralResponseError) as caught:
        await client._get_json(SUBSCRIPTION_URL)
    assert caught.value.status == 200
    size_in_error_ok = str(MAX_RESPONSE_BYTES) in str(caught.value)
    assert size_in_error_ok
    assert content.iterated is True


@pytest.mark.parametrize("admin", [False, True])
async def test_redirect_is_not_followed_and_credentials_are_not_forwarded(
    admin: bool,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    caplog.set_level(logging.DEBUG)
    target = "https://example.invalid/credential-collector"
    response = FakeResponse(
        status=302,
        body=b"",
        content_length=0,
        headers={"Location": target},
    )
    session = SpySession(response)
    client = MistralClient(
        PRIMARY_KEY,
        session,  # type: ignore[arg-type]
        admin_api_key=ADMIN_KEY,
    )
    with pytest.raises(MistralResponseError) as caught:
        await client._get_json(WHOAMI_URL, admin=admin)

    assert caught.value.status == 302
    assert len(session.calls) == 1
    called_url, kwargs = session.calls[0]
    assert called_url == WHOAMI_URL
    assert all(call[0] != target for call in session.calls)
    assert kwargs["allow_redirects"] is False
    headers = kwargs["headers"]
    if admin:
        headers_ok = (
            headers.get("x-api-key") == ADMIN_KEY and "Authorization" not in headers
        )
    else:
        headers_ok = (
            headers.get("Authorization") == f"Bearer {PRIMARY_KEY}"
            and "x-api-key" not in headers
        )
    assert headers_ok
    assert_exception_canaries_absent(caught.value, caplog, canaries_absent)


async def test_3xx_maps_to_response_error_with_status(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    register_primary_responses(
        whoami={"status": 307, "headers": {"Location": "https://example.invalid"}}
    )
    with pytest.raises(MistralResponseError) as caught:
        await make_client(hass).async_whoami()
    assert caught.value.status == 307


@pytest.mark.parametrize(
    ("payload", "field", "expected"),
    [
        ({"payg_enabled": True}, "payg_enabled", True),
        ({"payg_enabled": "false"}, "payg_enabled", False),
        ({"vibe_payg_enabled": "true"}, "vibe_payg_enabled", True),
        ({"vibe_payg_enabled": 0}, "vibe_payg_enabled", False),
        ({"enterprise": 1}, "enterprise", True),
        ({"enterprise": "0"}, "enterprise", False),
    ],
)
def test_parse_subscription_boolean_flags(
    payload: dict[str, Any], field: str, expected: bool
) -> None:
    """Parse true and false boolean representations without truthiness bugs."""
    result = parse_subscription(payload)
    assert getattr(result, field) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (True, True),
        ("true", True),
        (1, True),
        (False, False),
        ("false", False),
        (0, False),
    ],
)
def test_parse_budget_payg_boolean_flag(raw: Any, expected: bool) -> None:
    """Parse the budget-level PAYG flag used ahead of subscription flags."""
    payload = minimal_budget_payload()
    payload["vibe_budget"]["payg_enabled"] = raw
    vibe = parse_budget(payload).vibe_budget
    assert vibe is not None
    assert vibe.payg_enabled is expected


@pytest.mark.parametrize("raw", ["yes", 2, [], {}])
def test_parse_subscription_rejects_invalid_booleans(raw: Any) -> None:
    """Reject invalid subscription booleans instead of coercing them."""
    with pytest.raises(MistralResponseError, match="payg_enabled"):
        parse_subscription({"payg_enabled": raw})


@pytest.mark.parametrize("raw", ["invalid", 2, [], {}])
def test_parse_budget_rejects_invalid_booleans(raw: Any) -> None:
    """Reject invalid budget booleans with a field-specific safe error."""
    payload = minimal_budget_payload()
    payload["vibe_budget"]["payg_enabled"] = raw
    with pytest.raises(MistralResponseError, match="vibe_budget.payg_enabled"):
        parse_budget(payload)


async def test_async_admin_rate_limit_complete_model_map(
    hass: Any, aioclient_mock: Any
) -> None:
    """Preserve every model and distinguish null from missing numeric fields."""
    aioclient_mock.get(
        ADMIN_RATE_LIMIT_URL,
        json={
            "requests_per_second": "12",
            "tokens_limits_by_model": {
                "mistral-large": {
                    "tokens_per_minute": "120000",
                    "tokens_per_month": 1000000,
                },
                "mistral-small": {
                    "tokens_per_minute": None,
                    "tokens_per_month": "4000",
                },
                "codestral": {"tokens_per_month": "8000"},
                "embed": {"tokens_per_minute": "300"},
            },
        },
    )

    result = await make_client(hass).async_admin_rate_limit()

    assert result.requests_per_second == 12
    assert result.tokens_limits_by_model == {
        "mistral-large": {
            "tokens_per_minute": 120000,
            "tokens_per_month": 1000000,
        },
        "mistral-small": {"tokens_per_minute": None, "tokens_per_month": 4000},
        "codestral": {"tokens_per_minute": None, "tokens_per_month": 8000},
        "embed": {"tokens_per_minute": 300, "tokens_per_month": None},
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"tokens_limits_by_model": []},
        {"tokens_limits_by_model": {"model": None}},
        {"tokens_limits_by_model": {"model": []}},
        {"tokens_limits_by_model": {"model": {"tokens_per_minute": "not-a-number"}}},
        {"tokens_limits_by_model": {"model": {"tokens_per_month": True}}},
        {"tokens_limits_by_model": {"model": {"tokens_per_minute": 1.5}}},
    ],
    ids=(
        "map-not-mapping",
        "null-model",
        "model-not-mapping",
        "bad-numeric-string",
        "boolean-number",
        "fractional-number",
    ),
)
async def test_async_admin_rate_limit_rejects_malformed_nested_structures(
    hass: Any, aioclient_mock: Any, payload: dict[str, Any]
) -> None:
    """Return safe response errors for malformed Admin model-limit data."""
    aioclient_mock.get(ADMIN_RATE_LIMIT_URL, json=payload)
    with pytest.raises(MistralResponseError):
        await make_client(hass).async_admin_rate_limit()


@pytest.mark.parametrize("endpoint", ["subscription", "budget"])
@pytest.mark.parametrize(
    ("override", "expected_type"),
    [
        ({"status": 401}, MistralAuthError),
        ({"status": 429}, MistralRateLimitError),
        ({"status": 500}, MistralConnectionError),
        ({"text": "{not-json"}, MistralResponseError),
    ],
    ids=["401", "429", "500", "malformed"],
)
async def test_async_get_data_endpoint_failures_propagate(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    endpoint: str,
    override: dict[str, Any],
    expected_type: type[Exception],
) -> None:
    """Propagate every non-degradable subscription and budget failure."""
    register_primary_responses(**{endpoint: override})
    with pytest.raises(expected_type) as caught:
        await make_client(hass).async_get_data()
    error_type_ok = type(caught.value) is expected_type
    assert error_type_ok


async def test_async_get_data_subscription_403_does_not_degrade(
    hass: Any, aioclient_mock: Any, register_primary_responses: Any
) -> None:
    """Only a budget 403 has the documented partial-data behavior."""
    register_primary_responses(subscription={"status": 403})
    with pytest.raises(MistralPermissionError):
        await make_client(hass).async_get_data()


@pytest.mark.parametrize(
    ("overrides", "expected_type"),
    [
        (
            {
                "whoami": {"text": "{bad"},
                "subscription": {"status": 500},
                "budget": {"status": 500},
            },
            MistralResponseError,
        ),
        (
            {
                "subscription": {"status": 429},
                "budget": {"status": 500},
            },
            MistralRateLimitError,
        ),
        (
            {
                "whoami": {"status": 401},
                "subscription": {"status": 500},
                "budget": {"status": 403},
            },
            MistralAuthError,
        ),
    ],
    ids=["whoami-first", "subscription-before-budget", "auth-before-degradation"],
)
async def test_async_get_data_simultaneous_failure_precedence(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    overrides: dict[str, dict[str, Any]],
    expected_type: type[Exception],
) -> None:
    """Keep endpoint precedence when no auth or rate-limit error needs priority."""
    register_primary_responses(**overrides)
    with pytest.raises(expected_type) as caught:
        await make_client(hass).async_get_data()
    error_type_ok = type(caught.value) is expected_type
    assert error_type_ok


async def test_http_mock_set_uses_independent_literal_urls(
    hass: Any,
    aioclient_mock: Any,
    whoami_payload: dict[str, Any],
    subscription_payload: dict[str, Any],
    budget_payload: dict[str, Any],
) -> None:
    """Exercise the client with literals rather than imported URL constants."""
    aioclient_mock.get(
        "https://console.mistral.ai/api/vibe/whoami", json=whoami_payload
    )
    aioclient_mock.get(
        "https://api.mistral.ai/v1/billing/subscription",
        json=subscription_payload,
    )
    aioclient_mock.get("https://api.mistral.ai/v1/billing/budget", json=budget_payload)

    data = await make_client(hass, admin=False).async_get_data()

    assert data.whoami.customer_id == CUSTOMER_ID
    assert data.budget is not None
    assert data.budget.vibe_budget is not None
    assert data.budget.vibe_budget.initial_budget == Decimal("400.00")


def _m54_set_mode(payload: dict[str, Any], field: str, mode: str) -> None:
    if mode == "missing":
        payload.pop(field, None)
    elif mode == "null":
        payload[field] = None
    else:
        payload[field] = mode == "true"


@pytest.mark.parametrize("field", ["payg_enabled", "vibe_payg_enabled", "enterprise"])
@pytest.mark.parametrize("mode", ["missing", "null"])
def test_m54_subscription_unknown_boolean_stays_none(
    subscription_payload: dict[str, Any], field: str, mode: str
) -> None:
    _m54_set_mode(subscription_payload, field, mode)
    result = parse_subscription(subscription_payload)
    assert getattr(result, field) is None


@pytest.mark.parametrize("mode", ["missing", "null"])
def test_m54_budget_unknown_payg_stays_none(
    budget_payload: dict[str, Any], mode: str
) -> None:
    _m54_set_mode(budget_payload["vibe_budget"], "payg_enabled", mode)
    result = parse_budget(budget_payload).vibe_budget
    assert result is not None
    assert result.payg_enabled is None
