"""Config and options flows for Mistral Vibe Usage."""

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_API_KEY, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    MistralAdminAuthError,
    MistralAuthError,
    MistralClient,
    MistralConnectionError,
    MistralPermissionError,
    MistralRateLimitError,
    MistralResponseError,
)
from .const import (
    CONF_ADMIN_API_KEY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)
_VALIDATION_TIMEOUT = 15

_OPTIONS_FLOW_BASE: type[config_entries.OptionsFlow] = getattr(
    config_entries, "OptionsFlowWithReload", config_entries.OptionsFlow
)


class _ValidationFailed(Exception):
    """A validation failure with a safe form error and target field."""

    def __init__(self, error: str, field: str = "base") -> None:
        super().__init__(error)
        self.error = error
        self.field = field


def _password_selector() -> TextSelector:
    """Return a password selector for an API key field."""
    return TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_API_KEY): _password_selector(),
        vol.Optional(CONF_ADMIN_API_KEY, default=""): _password_selector(),
    }
)
_REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_API_KEY): _password_selector()})


class OptionsFlowHandler(_OPTIONS_FLOW_BASE):
    """Handle Mistral Vibe Usage options."""

    def __init__(self, scan_interval: int) -> None:
        self._scan_interval = scan_interval

    async def async_step_init(
        self, user_input: Mapping[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Manage the polling interval option."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL, default=self._scan_interval
                    ): vol.All(
                        vol.Coerce(int),
                        vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL),
                    )
                }
            ),
        )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a Mistral Vibe Usage config flow."""

    VERSION = 1
    MINOR_VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> OptionsFlowHandler:
        """Create the options flow without retaining the config entry."""
        return OptionsFlowHandler(
            config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )

    async def _async_validate_account(
        self, api_key: str, admin_api_key: str | None = None
    ) -> tuple[str, str]:
        """Validate both configured keys and return customer ID and title."""
        try:
            async with asyncio.timeout(_VALIDATION_TIMEOUT):
                client = MistralClient(
                    api_key,
                    async_get_clientsession(self.hass),
                    admin_api_key=admin_api_key,
                )
                whoami = await client.async_whoami()
                subscription = await client.async_subscription()
                await client.async_budget()

                if admin_api_key is not None:
                    try:
                        await client.async_admin_rate_limit()
                    except MistralAdminAuthError:
                        raise _ValidationFailed(
                            "invalid_admin_auth", CONF_ADMIN_API_KEY
                        ) from None
                    except MistralAuthError:
                        raise _ValidationFailed(
                            "invalid_admin_auth", CONF_ADMIN_API_KEY
                        ) from None
                    except MistralPermissionError:
                        raise _ValidationFailed(
                            "missing_permission", CONF_ADMIN_API_KEY
                        ) from None

            customer_id = (whoami.customer_id or "").strip()
            organization_name = (whoami.organization_name or "").strip()
            plan_name = (whoami.plan_name or "").strip() or (
                subscription.plan_name or ""
            ).strip()
            if not customer_id or not (organization_name or plan_name):
                raise _ValidationFailed("unknown")

            title = organization_name or f"Mistral {plan_name}"
            return customer_id, title
        except _ValidationFailed:
            raise
        except MistralAuthError:
            raise _ValidationFailed("invalid_auth", CONF_API_KEY) from None
        except MistralPermissionError:
            raise _ValidationFailed("missing_permission") from None
        except MistralResponseError:
            raise _ValidationFailed("unknown") from None
        except (MistralConnectionError, MistralRateLimitError, TimeoutError):
            raise _ValidationFailed("cannot_connect") from None
        except Exception as err:
            _LOGGER.warning(
                "Unexpected Mistral validation error type: %s",
                type(err).__name__,
            )
            raise _ValidationFailed("unknown") from None

    async def async_step_user(
        self, user_input: Mapping[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle initial account configuration."""
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            admin_api_key = user_input.get(CONF_ADMIN_API_KEY, "").strip() or None

            if not api_key:
                return self.async_show_form(
                    step_id="user",
                    data_schema=_USER_SCHEMA,
                    errors={CONF_API_KEY: "invalid_auth"},
                )

            try:
                customer_id, title = await self._async_validate_account(
                    api_key, admin_api_key
                )
            except _ValidationFailed as err:
                return self.async_show_form(
                    step_id="user",
                    data_schema=_USER_SCHEMA,
                    errors={err.field: err.error},
                )

            data = {CONF_API_KEY: api_key}
            if admin_api_key is not None:
                data[CONF_ADMIN_API_KEY] = admin_api_key

            await self.async_set_unique_id(customer_id)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=title,
                data=data,
                options={CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL},
            )

        return self.async_show_form(step_id="user", data_schema=_USER_SCHEMA)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Start reauthentication without logging or mutating existing credentials.

        HA retains them in entry.data and in the active flow's init_data.
        """
        del entry_data  # Remove only this local reference, not HA's reference.
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: Mapping[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Validate and store a replacement primary API key."""
        if user_input is not None:
            api_key = user_input[CONF_API_KEY].strip()
            if not api_key:
                return self.async_show_form(
                    step_id="reauth_confirm",
                    data_schema=_REAUTH_SCHEMA,
                    errors={CONF_API_KEY: "invalid_auth"},
                )

            try:
                customer_id, title = await self._async_validate_account(
                    api_key, admin_api_key=None
                )
            except _ValidationFailed as err:
                return self.async_show_form(
                    step_id="reauth_confirm",
                    data_schema=_REAUTH_SCHEMA,
                    errors={err.field: err.error},
                )

            await self.async_set_unique_id(customer_id)
            self._abort_if_unique_id_mismatch()
            entry = self._get_reauth_entry()
            data_updates = {CONF_API_KEY: api_key}

            if entry.update_listeners:
                entry_updated = self.hass.config_entries.async_update_entry(
                    entry=entry,
                    title=title,
                    data=entry.data | data_updates,
                )
                if not entry_updated:
                    self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")

            return self.async_update_reload_and_abort(
                entry, title=title, data_updates=data_updates
            )

        return self.async_show_form(
            step_id="reauth_confirm", data_schema=_REAUTH_SCHEMA
        )
