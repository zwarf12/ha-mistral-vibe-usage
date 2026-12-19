"""Async Mistral API client and deterministic response parsers."""

import asyncio
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from .const import ADMIN_API_BASE, BUDGET_URL, SUBSCRIPTION_URL, WHOAMI_URL

MAX_RESPONSE_BYTES = 10 * 1024 * 1024
_RETRY_MIN_SECONDS = 60
_RETRY_MAX_SECONDS = 86400

__all__ = [
    "AdminRateLimit",
    "Budget",
    "BudgetDetail",
    "BudgetWindow",
    "MistralAdminAuthError",
    "MistralAuthError",
    "MistralClient",
    "MistralConnectionError",
    "MistralError",
    "MistralPermissionError",
    "MistralRateLimitError",
    "MistralResponseError",
    "Subscription",
    "UsageData",
    "VibeAnalyticsDay",
    "WhoAmI",
    "parse_budget",
    "parse_subscription",
    "parse_whoami",
]


class MistralError(Exception):
    """Base class for all Mistral client errors."""


class MistralAuthError(MistralError):
    """The primary API key was rejected."""


class MistralAdminAuthError(MistralAuthError):
    """The admin API key was rejected."""

    def __init__(self, message: str = "Mistral ADMIN key was rejected") -> None:
        super().__init__(message)


class MistralPermissionError(MistralError):
    """The API key lacks permission for the requested endpoint."""


class MistralConnectionError(MistralError):
    """The request failed because of a network, timeout, or server error."""


class MistralRateLimitError(MistralError):
    """The endpoint rate limited the request."""

    def __init__(
        self,
        message: str = "Mistral API rate limit exceeded",
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class MistralResponseError(MistralError):
    """The endpoint returned an invalid response or an unmapped status."""

    def __init__(
        self,
        message: str = "Invalid Mistral response",
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status


def _sanitize_retry_after(value: object) -> int | None:
    """Return a positive integer retry delay clamped to [60 seconds, 24 hours]."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    try:
        normalized = int(value)
        if normalized <= 0:
            return None
        sanitized = max(_RETRY_MIN_SECONDS, min(_RETRY_MAX_SECONDS, normalized))
        # The floor matches the Vibe CLI refresh limit; the ceiling is policy.
        timedelta(seconds=sanitized)
    except (OverflowError, TypeError, ValueError):
        return None
    return sanitized


def _raise_endpoint_errors(results: tuple[Any, ...]) -> None:
    """Raise one deterministic error from gathered endpoint results.

    Cancellation and other BaseExceptions retain priority. Authentication then
    rate limiting take precedence over other failures; ties retain endpoint order.
    """
    errors = tuple(result for result in results if isinstance(result, BaseException))
    for error in errors:
        if not isinstance(error, Exception):
            raise error

    for error in errors:
        if isinstance(error, MistralAuthError):
            raise error

    rate_limits = tuple(
        error for error in errors if isinstance(error, MistralRateLimitError)
    )
    if rate_limits:
        selected = rate_limits[0]
        selected_retry = _sanitize_retry_after(selected.retry_after)
        for candidate in rate_limits[1:]:
            candidate_retry = _sanitize_retry_after(candidate.retry_after)
            if candidate_retry is not None and (
                selected_retry is None or candidate_retry > selected_retry
            ):
                selected = candidate
                selected_retry = candidate_retry
        raise MistralRateLimitError(str(selected), retry_after=selected_retry) from None

    if errors:
        raise errors[0]


@dataclass(frozen=True, slots=True)
class WhoAmI:
    """Identity and plan information for the primary API key."""

    plan_type: str | None
    plan_name: str | None
    customer_id: str
    organization_id: str | None = None
    organization_name: str | None = None
    workspace_id: str | None = None
    workspace_name: str | None = None
    is_vibe_api_key: bool = False


@dataclass(frozen=True, slots=True)
class Subscription:
    """Subscription-level billing flags."""

    plan_name: str | None
    payg_enabled: bool | None = None
    vibe_payg_enabled: bool | None = None
    enterprise: bool | None = None


@dataclass(frozen=True, slots=True)
class BudgetWindow:
    """One named allowance window within a budget."""

    name: str
    counts_for: str | None = None
    amount: Decimal | None = None
    used: Decimal | None = None
    usage_percentage: float | None = None
    resets_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class BudgetDetail:
    """A Vibe or API monetary allowance."""

    usage_percentage: float | None = None
    initial_budget: Decimal | None = None
    currency: str | None = None
    reset_at: datetime | None = None
    payg_enabled: bool | None = None
    windows: tuple[BudgetWindow, ...] = ()
    usable: bool = False

    def window_named(self, name: str) -> BudgetWindow | None:
        """Return the first window with this name, never a positional match."""
        for window in self.windows:
            if window.name == name:
                return window
        return None


@dataclass(frozen=True, slots=True)
class Budget:
    """The optional Vibe and API budgets."""

    vibe_budget: BudgetDetail | None = None
    api_budget: BudgetDetail | None = None


@dataclass(frozen=True, slots=True)
class UsageData:
    """A complete primary-api snapshot, possibly without budget permission."""

    whoami: WhoAmI
    subscription: Subscription
    budget: Budget | None
    fetched_at: datetime
    budget_permission_denied: bool = False


@dataclass(frozen=True, slots=True)
class AdminRateLimit:
    """Admin API request and per-model token limits."""

    requests_per_second: int | None = None
    tokens_limits_by_model: Mapping[str, Mapping[str, int | None]] = field(
        default_factory=dict
    )


@dataclass(frozen=True, slots=True)
class VibeAnalyticsDay:
    """Aggregated Vibe token consumption and sessions for one UTC day."""

    day: date
    cached_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    sessions: int = 0


def _invalid_field(path: str, status: int | None = None) -> MistralResponseError:
    """Build a schema error without including any response values."""
    return MistralResponseError(f"Invalid Mistral response field: {path}", status)


def _require_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _invalid_field(path)
    return value


def _as_str(value: Any, path: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _invalid_field(path)
    return value


def _as_bool(value: Any, path: str) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1"):
            return True
        if normalized in ("false", "0"):
            return False
    raise _invalid_field(path)


def _as_decimal(value: Any, path: str) -> Decimal | None:
    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError, OverflowError, RecursionError):
        raise _invalid_field(path) from None
    if not parsed.is_finite():
        raise _invalid_field(path)
    return parsed


def _as_float(value: Any, path: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise _invalid_field(path)
    try:
        parsed = float(value)
    except (ValueError, TypeError, OverflowError):
        raise _invalid_field(path) from None
    if not math.isfinite(parsed):
        raise _invalid_field(path)
    return parsed


def _as_int(value: Any, path: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise _invalid_field(path)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise _invalid_field(path)
        return int(value)
    if isinstance(value, Decimal):
        if not value.is_finite() or value != value.to_integral_value():
            raise _invalid_field(path)
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip(), 10)
        except (ValueError, TypeError, OverflowError):
            raise _invalid_field(path) from None
    raise _invalid_field(path)


def _as_datetime(value: Any, path: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _invalid_field(path)
    text = value.strip()
    if not text:
        raise _invalid_field(path)
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        else:
            parsed = parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        raise _invalid_field(path) from None
    return parsed


def _as_date(value: Any, path: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed_datetime = _as_datetime(value.isoformat(), path)
        if parsed_datetime is None:
            raise _invalid_field(path)
        return parsed_datetime.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise _invalid_field(path)
    text = value.strip()
    if not text:
        raise _invalid_field(path)
    try:
        return date.fromisoformat(text)
    except ValueError:
        parsed_datetime = _as_datetime(text, path)
        if parsed_datetime is None:
            raise _invalid_field(path) from None
        return parsed_datetime.date()


def _retry_after_seconds(value: Any, now: datetime) -> int | None:
    """Parse delta seconds or an HTTP date into non-negative seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None

    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = int(text, 10)
    except (ValueError, TypeError, OverflowError):
        pass
    else:
        return seconds if seconds >= 0 else None

    try:
        retry_at = parsedate_to_datetime(text)
        if retry_at.tzinfo is None or retry_at.utcoffset() is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        else:
            retry_at = retry_at.astimezone(timezone.utc)
        if now.tzinfo is None or now.utcoffset() is None:
            now = now.replace(tzinfo=timezone.utc)
        else:
            now = now.astimezone(timezone.utc)
        return max(0, math.ceil((retry_at - now).total_seconds()))
    except (TypeError, ValueError, OverflowError, IndexError):
        return None


def parse_whoami(payload: Any) -> WhoAmI:
    """Parse the public whoami response without performing I/O."""
    data = _require_mapping(payload, "payload")
    customer_id = _as_str(data.get("customer_id"), "customer_id")
    if customer_id is None or not customer_id.strip():
        raise _invalid_field("customer_id")
    return WhoAmI(
        plan_type=_as_str(data.get("plan_type"), "plan_type"),
        plan_name=_as_str(data.get("plan_name"), "plan_name"),
        customer_id=customer_id,
        organization_id=_as_str(data.get("organization_id"), "organization_id"),
        organization_name=_as_str(data.get("organization_name"), "organization_name"),
        workspace_id=_as_str(data.get("workspace_id"), "workspace_id"),
        workspace_name=_as_str(data.get("workspace_name"), "workspace_name"),
        is_vibe_api_key=bool(_as_bool(data.get("is_vibe_api_key"), "is_vibe_api_key")),
    )


def parse_subscription(payload: Any) -> Subscription:
    """Parse the public subscription response without performing I/O."""
    data = _require_mapping(payload, "payload")
    return Subscription(
        plan_name=_as_str(data.get("plan_name"), "plan_name"),
        payg_enabled=_as_bool(data.get("payg_enabled"), "payg_enabled"),
        vibe_payg_enabled=_as_bool(data.get("vibe_payg_enabled"), "vibe_payg_enabled"),
        enterprise=_as_bool(data.get("enterprise"), "enterprise"),
    )


def _parse_budget_window(payload: Any, path: str) -> BudgetWindow:
    data = _require_mapping(payload, path)
    name = _as_str(data.get("name"), f"{path}.name")
    if name is None:
        raise _invalid_field(f"{path}.name")
    return BudgetWindow(
        name=name,
        counts_for=_as_str(data.get("counts_for"), f"{path}.counts_for"),
        amount=_as_decimal(data.get("amount"), f"{path}.amount"),
        used=_as_decimal(data.get("used"), f"{path}.used"),
        usage_percentage=_as_float(
            data.get("usage_percentage"), f"{path}.usage_percentage"
        ),
        resets_at=_as_datetime(data.get("resets_at"), f"{path}.resets_at"),
    )


def _parse_budget_detail(payload: Any, path: str = "budget") -> BudgetDetail:
    data = _require_mapping(payload, path)
    raw_windows = data.get("windows")
    if raw_windows is None:
        windows: tuple[BudgetWindow, ...] = ()
    else:
        if not isinstance(raw_windows, list):
            raise _invalid_field(f"{path}.windows")
        windows = tuple(
            _parse_budget_window(window, f"{path}.windows[{index}]")
            for index, window in enumerate(raw_windows)
        )

    initial_budget = _as_decimal(data.get("initial_budget"), f"{path}.initial_budget")
    currency = _as_str(data.get("currency"), f"{path}.currency")
    usable = (
        initial_budget is not None
        and initial_budget > 0
        and currency is not None
        and bool(currency.strip())
    )
    return BudgetDetail(
        usage_percentage=_as_float(
            data.get("usage_percentage"), f"{path}.usage_percentage"
        ),
        initial_budget=initial_budget,
        currency=currency,
        reset_at=_as_datetime(data.get("reset_at"), f"{path}.reset_at"),
        payg_enabled=_as_bool(data.get("payg_enabled"), f"{path}.payg_enabled"),
        windows=windows,
        usable=usable,
    )


def parse_budget(payload: Any) -> Budget:
    """Parse both optional budgets, ignoring undocumented top-level fields."""
    data = _require_mapping(payload, "payload")
    vibe_payload = data.get("vibe_budget")
    api_payload = data.get("api_budget")
    return Budget(
        vibe_budget=(
            None
            if vibe_payload is None
            else _parse_budget_detail(vibe_payload, "vibe_budget")
        ),
        api_budget=(
            None
            if api_payload is None
            else _parse_budget_detail(api_payload, "api_budget")
        ),
    )


def _parse_admin_rate_limit(payload: Any) -> AdminRateLimit:
    data = _require_mapping(payload, "payload")
    raw_models = data.get("tokens_limits_by_model")
    models: dict[str, Mapping[str, int | None]] = {}
    if raw_models is not None:
        model_map = _require_mapping(raw_models, "tokens_limits_by_model")
        for index, (model, raw_limits) in enumerate(model_map.items()):
            path = f"tokens_limits_by_model[{index}]"
            if not isinstance(model, str):
                raise _invalid_field(path)
            limits = _require_mapping(raw_limits, path)
            models[model] = {
                "tokens_per_minute": _as_int(
                    limits.get("tokens_per_minute"), f"{path}.tokens_per_minute"
                ),
                "tokens_per_month": _as_int(
                    limits.get("tokens_per_month"), f"{path}.tokens_per_month"
                ),
            }
    return AdminRateLimit(
        requests_per_second=_as_int(
            data.get("requests_per_second"), "requests_per_second"
        ),
        tokens_limits_by_model=models,
    )


def _analytics_day(row: Mapping[str, Any], path: str) -> date:
    if "day" in row:
        value = row.get("day")
        day_path = f"{path}.day"
    elif "date" in row:
        value = row.get("date")
        day_path = f"{path}.date"
    else:
        raise _invalid_field(f"{path}.day")
    parsed = _as_date(value, day_path)
    if parsed is None:
        raise _invalid_field(day_path)
    return parsed


def _parse_vibe_analytics(payload: Any) -> list[VibeAnalyticsDay]:
    data = _require_mapping(payload, "payload")
    totals: dict[date, dict[str, int]] = {}

    def bucket(day: date) -> dict[str, int]:
        return totals.setdefault(
            day,
            {
                "cached_tokens": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "sessions": 0,
            },
        )

    raw_tokens = data.get("consumed_tokens")
    if raw_tokens is not None:
        if not isinstance(raw_tokens, list):
            raise _invalid_field("consumed_tokens")
        for index, raw_row in enumerate(raw_tokens):
            path = f"consumed_tokens[{index}]"
            row = _require_mapping(raw_row, path)
            day_bucket = bucket(_analytics_day(row, path))
            for field_name in ("cached_tokens", "input_tokens", "output_tokens"):
                value = _as_int(row.get(field_name), f"{path}.{field_name}")
                day_bucket[field_name] += value if value is not None else 0

    raw_sessions = data.get("sessions")
    if raw_sessions is not None:
        if not isinstance(raw_sessions, list):
            raise _invalid_field("sessions")
        for index, raw_row in enumerate(raw_sessions):
            path = f"sessions[{index}]"
            row = _require_mapping(raw_row, path)
            day_bucket = bucket(_analytics_day(row, path))
            value = _as_int(row.get("nb_sessions"), f"{path}.nb_sessions")
            day_bucket["sessions"] += value if value is not None else 0

    return [VibeAnalyticsDay(day=day, **totals[day]) for day in sorted(totals)]


def _endpoint_path(url: str) -> str:
    return urlsplit(url).path or "/"


class MistralClient:
    """Small async client using an injected, caller-owned aiohttp session."""

    def __init__(
        self,
        api_key: str,
        session: aiohttp.ClientSession,
        admin_api_key: str | None = None,
    ) -> None:
        self._api_key = api_key
        self._session = session
        self._admin_api_key = admin_api_key

    async def _get_json(
        self,
        url: str,
        *,
        admin: bool = False,
        params: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        path = _endpoint_path(url)
        if admin:
            if not self._admin_api_key:
                raise MistralError("Mistral admin API key is not configured")
            headers = {"x-api-key": self._admin_api_key}
        else:
            headers = {"Authorization": f"Bearer {self._api_key}"}

        try:
            async with self._session.get(
                url,
                headers=headers,
                params=params,
                timeout=aiohttp.ClientTimeout(total=10),
                allow_redirects=False,
            ) as response:
                status = response.status
                if status == 401:
                    if admin:
                        raise MistralAdminAuthError(
                            f"Mistral ADMIN key rejected at {path} (status 401)"
                        )
                    raise MistralAuthError(
                        f"Mistral API key rejected at {path} (status 401)"
                    )
                if status == 403:
                    raise MistralPermissionError(
                        f"Mistral permission denied at {path} (status 403)"
                    )
                if status == 429:
                    retry_after = _retry_after_seconds(
                        response.headers.get("Retry-After"),
                        datetime.now(timezone.utc),
                    )
                    raise MistralRateLimitError(
                        f"Mistral rate limit exceeded at {path} (status 429)",
                        retry_after=retry_after,
                    )
                if 500 <= status <= 599:
                    raise MistralConnectionError(
                        f"Mistral server failure at {path} (status {status})"
                    )
                if not 200 <= status <= 299:
                    raise MistralResponseError(
                        f"Unmapped Mistral response at {path} (status {status})",
                        status=status,
                    )

                try:
                    content_length = getattr(response, "content_length", None)
                    if (
                        content_length is not None
                        and content_length > MAX_RESPONSE_BYTES
                    ):
                        raise MistralResponseError(
                            f"Mistral response body exceeds {MAX_RESPONSE_BYTES} "
                            f"bytes at {path} (status {status})",
                            status=status,
                        )
                    chunks: list[bytes] = []
                    total_bytes = 0
                    async for chunk in response.content.iter_chunked(65536):
                        total_bytes += len(chunk)
                        if total_bytes > MAX_RESPONSE_BYTES:
                            raise MistralResponseError(
                                f"Mistral response body exceeds {MAX_RESPONSE_BYTES} "
                                f"bytes at {path} (status {status})",
                                status=status,
                            )
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    del chunks
                except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError):
                    raise MistralConnectionError(
                        f"Mistral connection failure at {path}"
                    ) from None
                try:
                    payload = json.loads(body)
                except (ValueError, TypeError, RecursionError):
                    raise MistralResponseError(
                        f"Invalid JSON from Mistral at {path}", status=status
                    ) from None
                if not isinstance(payload, Mapping):
                    raise MistralResponseError(
                        f"Invalid Mistral top-level response at {path}",
                        status=status,
                    )
                return payload
        except (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError):
            raise MistralConnectionError(
                f"Mistral connection failure at {path}"
            ) from None

    async def async_whoami(self) -> WhoAmI:
        """Fetch identity and plan information with the primary key."""
        return parse_whoami(await self._get_json(WHOAMI_URL))

    async def async_subscription(self) -> Subscription:
        """Fetch subscription flags with the primary key."""
        return parse_subscription(await self._get_json(SUBSCRIPTION_URL))

    async def async_budget(self) -> Budget:
        """Fetch both budgets; a direct 403 remains an exception."""
        return parse_budget(await self._get_json(BUDGET_URL))

    async def async_get_data(self) -> UsageData:
        """Fetch all primary endpoints, degrading only a budget 403."""
        whoami_result, subscription_result, budget_result = await asyncio.gather(
            self.async_whoami(),
            self.async_subscription(),
            self.async_budget(),
            return_exceptions=True,
        )

        budget_failure = (
            budget_result
            if isinstance(budget_result, BaseException)
            and not isinstance(budget_result, MistralPermissionError)
            else None
        )
        _raise_endpoint_errors((whoami_result, subscription_result, budget_failure))

        fetched_at = datetime.now(timezone.utc)
        if isinstance(budget_result, MistralPermissionError):
            return UsageData(
                whoami=whoami_result,
                subscription=subscription_result,
                budget=None,
                fetched_at=fetched_at,
                budget_permission_denied=True,
            )
        return UsageData(
            whoami=whoami_result,
            subscription=subscription_result,
            budget=budget_result,
            fetched_at=fetched_at,
            budget_permission_denied=False,
        )

    async def async_admin_rate_limit(self) -> AdminRateLimit:
        """Fetch admin rate limits using only the admin key."""
        if not self._admin_api_key:
            raise MistralError("Mistral admin API key is not configured")
        payload = await self._get_json(f"{ADMIN_API_BASE}/rate-limit", admin=True)
        return _parse_admin_rate_limit(payload)

    async def async_admin_vibe_analytics(
        self, start_ts: int, end_ts: int
    ) -> list[VibeAnalyticsDay]:
        """Fetch daily Vibe analytics, falling back only when the route is 404."""
        if not self._admin_api_key:
            raise MistralError("Mistral admin API key is not configured")
        params = {"start_time": start_ts, "end_time": end_ts}
        primary_url = f"{ADMIN_API_BASE}/analytics/vibe/code/usage/by_workspace"
        fallback_url = f"{ADMIN_API_BASE}/analytics/vibe/usage/by_workspace"
        try:
            payload = await self._get_json(primary_url, admin=True, params=params)
        except MistralResponseError as err:
            if err.status != 404:
                raise
        else:
            return _parse_vibe_analytics(payload)

        payload = await self._get_json(fallback_url, admin=True, params=params)
        return _parse_vibe_analytics(payload)
