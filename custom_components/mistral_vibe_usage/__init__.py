"""Mistral Vibe Usage integration setup."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TypeAlias

from homeassistant import config_entries as _config_entries
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo

from .api import MistralClient
from .const import CONF_ADMIN_API_KEY, DOMAIN
from .coordinator import (
    MistralAdminCoordinator,
    MistralCoordinator,
    _sanitize_retry_after,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: tuple[Platform, ...] = (Platform.SENSOR, Platform.BINARY_SENSOR)


@dataclass(slots=True)
class MistralRuntimeData:
    """Clients and coordinators shared by all platforms for one entry."""

    client: MistralClient
    coordinator: MistralCoordinator
    admin_coordinator: MistralAdminCoordinator | None


MistralConfigEntry: TypeAlias = ConfigEntry[MistralRuntimeData]


def get_device_info(entry: MistralConfigEntry, customer_id: str) -> DeviceInfo:
    """Return the single service device shared by all entry entities."""
    return DeviceInfo(
        identifiers={(DOMAIN, customer_id)},
        manufacturer="Mistral AI",
        name=entry.title,
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="https://console.mistral.ai/",
    )


async def _async_legacy_reload_entry(
    hass: HomeAssistant, entry: MistralConfigEntry
) -> None:
    """Reload an entry after options changes on HA versions before 2025.8."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_setup_entry(hass: HomeAssistant, entry: MistralConfigEntry) -> bool:
    """Set up primary data and, when configured, optional Admin data."""
    admin_api_key = entry.data.get(CONF_ADMIN_API_KEY)
    client = MistralClient(
        entry.data[CONF_API_KEY],
        async_get_clientsession(hass),
        admin_api_key=admin_api_key,
    )

    coordinator = MistralCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    admin_coordinator: MistralAdminCoordinator | None = None
    if admin_api_key:
        admin_coordinator = MistralAdminCoordinator(hass, entry, client)
        try:
            await admin_coordinator.async_config_entry_first_refresh()
        except (ConfigEntryNotReady, ConfigEntryAuthFailed) as err:
            _LOGGER.warning(
                "Mistral Admin API initial refresh failed (%s); "
                "keeping the coordinator for a later retry",
                type(err).__name__,
            )
            retry = getattr(admin_coordinator.last_exception, "retry_after", None)
            sanitized = _sanitize_retry_after(retry)
            if sanitized is not None:
                admin_coordinator.update_interval = timedelta(seconds=sanitized)

    entry.runtime_data = MistralRuntimeData(
        client=client,
        coordinator=coordinator,
        admin_coordinator=admin_coordinator,
    )

    if not hasattr(_config_entries, "OptionsFlowWithReload"):
        entry.async_on_unload(entry.add_update_listener(_async_legacy_reload_entry))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MistralConfigEntry) -> bool:
    """Unload entity platforms without closing HA's shared HTTP session."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
