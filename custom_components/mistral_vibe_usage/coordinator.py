"""Data update coordinators for primary and Admin Mistral APIs."""

import asyncio
import inspect
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .api import (
    AdminRateLimit,
    MistralAuthError,
    MistralClient,
    MistralConnectionError,
    MistralError,
    MistralPermissionError,
    MistralRateLimitError,
    MistralResponseError,
    UsageData,
    VibeAnalyticsDay,
)
from .const import DEFAULT_SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)

ADMIN_UPDATE_INTERVAL = timedelta(hours=6)
ADMIN_ANALYTICS_LOOKBACK = timedelta(days=7)
_RETRY_MIN_SECONDS = 60
_RETRY_MAX_SECONDS = 86400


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


_NATIVE_RETRY_AFTER = (
    "retry_after" in inspect.signature(UpdateFailed.__init__).parameters
)
_DataT = TypeVar("_DataT")


@dataclass(slots=True)
class AdminData:
    """One combined Admin API snapshot."""

    rate_limit: AdminRateLimit
    analytics: tuple[VibeAnalyticsDay, ...]
    fetched_at: datetime


class _CompatUpdateFailed(UpdateFailed):
    """UpdateFailed with retry_after support on every HA version."""

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class _BaseCoordinator(DataUpdateCoordinator[_DataT]):
    """Shared client, interval, and rate-limit compatibility behavior."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: MistralClient,
        *,
        name: str,
        update_interval: timedelta,
    ) -> None:
        self.client = client
        self._default_interval = update_interval
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=name,
            update_interval=update_interval,
        )

    def _reset_interval(self) -> None:
        """Restore the configured interval after a non-rate-limit result."""
        self.update_interval = self._default_interval

    def _rate_limit_error(self, err: MistralRateLimitError) -> _CompatUpdateFailed:
        """Build a safe error and apply the old-HA retry interval fallback."""
        retry_after = _sanitize_retry_after(err.retry_after)

        if not _NATIVE_RETRY_AFTER and retry_after is not None:
            self.update_interval = timedelta(seconds=retry_after)
        else:
            self._reset_interval()
        return _CompatUpdateFailed("Mistral API rate limited", retry_after)


class MistralCoordinator(_BaseCoordinator[UsageData]):
    """Coordinate whoami, subscription, and optional budget data."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: MistralClient,
    ) -> None:
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            entry,
            client,
            name="Mistral Vibe Usage",
            update_interval=timedelta(seconds=interval),
        )

    async def _async_update_data(self) -> UsageData:
        """Fetch primary data, preserving successful partial budget results."""
        try:
            data = await self.client.async_get_data()
        except MistralRateLimitError as err:
            raise self._rate_limit_error(err) from None
        except MistralAuthError:
            self._reset_interval()
            raise ConfigEntryAuthFailed("Mistral API key rejected") from None
        except MistralPermissionError:
            self._reset_interval()
            raise UpdateFailed("Mistral API permission denied") from None
        except MistralConnectionError:
            self._reset_interval()
            raise UpdateFailed("Mistral API connection failed") from None
        except MistralResponseError:
            self._reset_interval()
            raise UpdateFailed("Mistral API returned an invalid response") from None
        except MistralError:
            self._reset_interval()
            raise UpdateFailed("Mistral API update failed") from None
        except Exception:
            self._reset_interval()
            raise
        else:
            self._reset_interval()
            return data


class MistralAdminCoordinator(_BaseCoordinator[AdminData]):
    """Coordinate optional Admin API data without triggering primary reauth."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: MistralClient,
    ) -> None:
        super().__init__(
            hass,
            entry,
            client,
            name="Mistral Vibe Usage Admin",
            update_interval=ADMIN_UPDATE_INTERVAL,
        )

    async def _async_update_data(self) -> AdminData:
        """Fetch rate limits and seven-day analytics as one snapshot."""
        now = dt_util.utcnow()
        start_ts = int((now - ADMIN_ANALYTICS_LOOKBACK).timestamp())
        end_ts = int(now.timestamp())
        try:
            rate_limit, analytics = await asyncio.gather(
                self.client.async_admin_rate_limit(),
                self.client.async_admin_vibe_analytics(start_ts, end_ts),
            )
        except MistralRateLimitError as err:
            raise self._rate_limit_error(err) from None
        except MistralError:
            self._reset_interval()
            raise UpdateFailed("Mistral Admin API update failed") from None
        except Exception:
            self._reset_interval()
            raise
        else:
            self._reset_interval()
            return AdminData(
                rate_limit=rate_limit,
                analytics=tuple(analytics),
                fetched_at=now,
            )
