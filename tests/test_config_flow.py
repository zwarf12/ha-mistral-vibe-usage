"""Config, reauthentication, and options flow tests on the pinned HA version."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest
from conftest import (
    ADMIN_KEY,
    ADMIN_RATE_LIMIT_URL,
    CUSTOMER_ID,
    PRIMARY_KEY,
)
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_SCAN_INTERVAL
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er
from packaging.version import Version
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mistral_vibe_usage import _async_legacy_reload_entry
from custom_components.mistral_vibe_usage.const import (
    CONF_ADMIN_API_KEY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

REPLACEMENT_KEY = f"{PRIMARY_KEY}-rotated"
FLOW_NOW = datetime(2027, 2, 15, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def capture_debug_logs(caplog: pytest.LogCaptureFixture) -> None:
    """Capture debug logs so credential-leak assertions are meaningful."""
    caplog.set_level(logging.DEBUG)


@pytest.fixture
def setup_entry_mock() -> Any:
    """Prevent real entry setup during config-flow creation tests."""
    with patch(
        "custom_components.mistral_vibe_usage.async_setup_entry",
        return_value=True,
    ) as mock:
        yield mock


def assert_flow_canaries_absent(
    result: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    """Check logs always, but serialize only FORM/ABORT results, never credentials."""
    result_ok = True
    if result["type"] in (FlowResultType.FORM, FlowResultType.ABORT):
        result_ok = canaries_absent(repr(result))
    log_ok = canaries_absent(caplog.text)
    assert result_ok
    assert log_ok


async def init_user_flow(hass: Any) -> dict[str, Any]:
    """Start a user flow and return its initial form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


async def start_reauth(hass: Any, entry: MockConfigEntry) -> dict[str, Any]:
    """Start reauth for an existing entry and return the confirmation form."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_REAUTH,
            "entry_id": entry.entry_id,
            "unique_id": entry.unique_id,
        },
        data=dict(entry.data),
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    return result


def add_existing_entry(hass: Any, entry: MockConfigEntry) -> MockConfigEntry:
    """Add an entry without setting up its integration."""
    entry.add_to_hass(hass)
    return entry


def get_entity_state(hass: Any, key: str) -> Any:
    """Return a real post-setup state through its registry unique ID."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{CUSTOMER_ID}_{key}"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def test_user_success_without_admin(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    setup_entry_mock: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    register_primary_responses()
    initial = await init_user_flow(hass)
    assert_flow_canaries_absent(initial, caplog, canaries_absent)

    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"],
        {CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ""},
    )
    await hass.async_block_till_done()

    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.title == "Test Org"
    assert entry.unique_id == CUSTOMER_ID
    assert entry.options.get(CONF_SCAN_INTERVAL) == DEFAULT_SCAN_INTERVAL == 900
    entry_data_ok = (
        entry.data.get(CONF_API_KEY) == PRIMARY_KEY
        and CONF_ADMIN_API_KEY not in entry.data
        and set(entry.data) == {CONF_API_KEY}
    )
    assert entry_data_ok
    assert len(aioclient_mock.mock_calls) == 3
    assert all(
        ADMIN_RATE_LIMIT_URL not in str(call[1]) for call in aioclient_mock.mock_calls
    )
    setup_mock_ok = setup_entry_mock.await_count == 1
    assert setup_mock_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def test_user_success_with_admin(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    register_admin_responses: Any,
    setup_entry_mock: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    register_primary_responses()
    register_admin_responses()
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"],
        {CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY},
    )
    await hass.async_block_till_done()

    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    entry_data_ok = (
        entry.data.get(CONF_API_KEY) == PRIMARY_KEY
        and entry.data.get(CONF_ADMIN_API_KEY) == ADMIN_KEY
    )
    assert entry_data_ok
    assert entry.unique_id == CUSTOMER_ID
    assert len(aioclient_mock.mock_calls) == 4
    admin_call = aioclient_mock.mock_calls[-1]
    assert str(admin_call[1]).startswith(ADMIN_RATE_LIMIT_URL)
    admin_headers_ok = (
        admin_call[3].get("x-api-key") == ADMIN_KEY
        and "Authorization" not in admin_call[3]
    )
    assert admin_headers_ok
    setup_mock_ok = setup_entry_mock.await_count == 1
    assert setup_mock_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def test_user_title_falls_back_to_plan(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    setup_entry_mock: Any,
    whoami_payload: dict[str, Any],
) -> None:
    whoami_payload["organization_name"] = "  "
    register_primary_responses(whoami={"json": whoami_payload})
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], {CONF_API_KEY: PRIMARY_KEY}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "Mistral Vibe Individual"
    setup_mock_ok = setup_entry_mock.await_count == 1
    assert setup_mock_ok


async def test_duplicate_customer_aborts_without_touching_entry(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    config_entry_factory: Any,
    setup_entry_mock: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    entry = add_existing_entry(hass, config_entry_factory())
    register_primary_responses()
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"],
        {CONF_API_KEY: REPLACEMENT_KEY, CONF_ADMIN_API_KEY: ""},
    )

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    entry_data_ok = (
        entry.data.get(CONF_API_KEY) == PRIMARY_KEY
        and entry.data.get(CONF_ADMIN_API_KEY) is None
    )
    assert entry_data_ok
    assert entry.unique_id == CUSTOMER_ID
    setup_mock_ok = setup_entry_mock.await_count == 0
    assert setup_mock_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def test_primary_401_shows_invalid_auth_and_creates_no_entry(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    setup_entry_mock: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    register_primary_responses(whoami={"status": 401})
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], {CONF_API_KEY: PRIMARY_KEY}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_API_KEY: "invalid_auth"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    setup_mock_ok = setup_entry_mock.await_count == 0
    assert setup_mock_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def test_budget_403_shows_missing_permission_and_creates_no_entry(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    setup_entry_mock: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    register_primary_responses(budget={"status": 403})
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], {CONF_API_KEY: PRIMARY_KEY}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "missing_permission"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    setup_mock_ok = setup_entry_mock.await_count == 0
    assert setup_mock_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def test_admin_401_has_distinct_error_and_no_entry_or_reauth(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    register_admin_responses: Any,
    setup_entry_mock: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    register_primary_responses()
    register_admin_responses(rate_limit={"status": 401})
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"],
        {CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_ADMIN_API_KEY: "invalid_admin_auth"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    active_flows = list(hass.config_entries.flow.async_progress_by_handler(DOMAIN))
    assert all(
        flow["context"].get("source") != config_entries.SOURCE_REAUTH
        for flow in active_flows
    )
    setup_mock_ok = setup_entry_mock.await_count == 0
    assert setup_mock_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def test_admin_403_maps_to_missing_permission_on_admin_field(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    register_admin_responses: Any,
    setup_entry_mock: Any,
) -> None:
    register_primary_responses()
    register_admin_responses(rate_limit={"status": 403})
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"],
        {CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY},
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_ADMIN_API_KEY: "missing_permission"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    setup_mock_ok = setup_entry_mock.await_count == 0
    assert setup_mock_ok


@pytest.mark.parametrize(
    "override",
    [
        {"exc": asyncio.TimeoutError()},
        {"exc": aiohttp.ClientConnectionError()},
        {"status": 500},
        {"status": 429},
    ],
    ids=["timeout", "connection", "server", "rate-limit"],
)
async def test_connection_failures_show_cannot_connect(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    setup_entry_mock: Any,
    override: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    register_primary_responses(whoami=override)
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], {CONF_API_KEY: PRIMARY_KEY}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    setup_mock_ok = setup_entry_mock.await_count == 0
    assert setup_mock_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


@pytest.mark.parametrize(
    "override",
    [
        {"text": "{malformed"},
        {"json": {}},
        {"status": 302, "headers": {"Location": "https://example.invalid"}},
    ],
    ids=["malformed-json", "invalid-schema", "redirect"],
)
async def test_malformed_and_3xx_show_unknown_not_cannot_connect(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    setup_entry_mock: Any,
    override: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    register_primary_responses(whoami=override)
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], {CONF_API_KEY: PRIMARY_KEY}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}
    assert result["errors"] != {"base": "cannot_connect"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    setup_mock_ok = setup_entry_mock.await_count == 0
    assert setup_mock_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def test_blank_primary_key_is_invalid_without_http(
    hass: Any,
    aioclient_mock: Any,
    setup_entry_mock: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], {CONF_API_KEY: "   "}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {CONF_API_KEY: "invalid_auth"}
    assert aioclient_mock.call_count == 0
    setup_mock_ok = setup_entry_mock.await_count == 0
    assert setup_mock_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


@pytest.mark.parametrize("changed", [True, False], ids=["changed", "unchanged"])
@pytest.mark.parametrize(
    "with_listener", [True, False], ids=["listener", "no-listener"]
)
async def test_reauth_reload_matrix(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    config_entry_factory: Any,
    changed: bool,
    with_listener: bool,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    entry = add_existing_entry(
        hass,
        config_entry_factory(
            data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY},
            options={CONF_SCAN_INTERVAL: 600},
        ),
    )
    register_primary_responses()
    reload_mock = AsyncMock(return_value=True)

    if with_listener:

        async def d_style_listener(hass: Any, updated_entry: MockConfigEntry) -> None:
            await hass.config_entries.async_reload(updated_entry.entry_id)

        entry.add_update_listener(d_style_listener)

    with patch.object(hass.config_entries, "async_reload", reload_mock):
        initial = await start_reauth(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            initial["flow_id"],
            {CONF_API_KEY: REPLACEMENT_KEY if changed else PRIMARY_KEY},
        )
        await hass.async_block_till_done()

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert reload_mock.await_count == 1
    assert entry.unique_id == CUSTOMER_ID
    entry_data_ok = (
        entry.data.get(CONF_API_KEY) == (REPLACEMENT_KEY if changed else PRIMARY_KEY)
        and entry.data.get(CONF_ADMIN_API_KEY) == ADMIN_KEY
    )
    assert entry_data_ok
    assert entry.options.get(CONF_SCAN_INTERVAL) == 600
    assert entry.title == "Test Org"
    assert all(
        ADMIN_RATE_LIMIT_URL not in str(call[1]) for call in aioclient_mock.mock_calls
    )
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def test_reauth_wrong_customer_leaves_entry_untouched(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    config_entry_factory: Any,
    whoami_payload: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    entry = add_existing_entry(
        hass,
        config_entry_factory(
            data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY},
            options={CONF_SCAN_INTERVAL: 600},
        ),
    )
    whoami_payload["customer_id"] = "cus_different_123"
    register_primary_responses(whoami={"json": whoami_payload})
    reload_mock = AsyncMock(return_value=True)

    with patch.object(hass.config_entries, "async_reload", reload_mock):
        initial = await start_reauth(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            initial["flow_id"], {CONF_API_KEY: REPLACEMENT_KEY}
        )
        await hass.async_block_till_done()

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.unique_id == CUSTOMER_ID
    entry_data_ok = (
        entry.data.get(CONF_API_KEY) == PRIMARY_KEY
        and entry.data.get(CONF_ADMIN_API_KEY) == ADMIN_KEY
    )
    assert entry_data_ok
    assert entry.options.get(CONF_SCAN_INTERVAL) == 600
    assert entry.title == "Test Org"
    zero_reloads_ok = reload_mock.await_count == 0
    assert zero_reloads_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def test_pending_reauth_blocks_user_flow_for_same_customer(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    config_entry_factory: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    entry = add_existing_entry(hass, config_entry_factory())
    register_primary_responses()
    pending = await start_reauth(hass, entry)
    assert pending["type"] == FlowResultType.FORM

    initial = await init_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], {CONF_API_KEY: REPLACEMENT_KEY}
    )

    expected = (
        "already_in_progress"
        if Version(HA_VERSION) < Version("2025.8")
        else "already_configured"
    )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == expected
    if Version(HA_VERSION) < Version("2025.8"):
        assert result["reason"] == "already_in_progress"
    primary_key_unchanged_ok = entry.data.get(CONF_API_KEY) == PRIMARY_KEY
    assert primary_key_unchanged_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


async def start_options_flow(hass: Any, entry: MockConfigEntry) -> dict[str, Any]:
    """Start an options flow for an existing entry."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "init"
    return result


@pytest.mark.parametrize("interval", [300, 600, 86400])
async def test_options_valid_boundaries_store_and_reload_exactly_once(
    hass: Any,
    config_entry_factory: Any,
    interval: int,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    entry = add_existing_entry(hass, config_entry_factory())
    reload_mock = AsyncMock(return_value=True)
    if not hasattr(config_entries, "OptionsFlowWithReload"):
        entry.add_update_listener(_async_legacy_reload_entry)

    with patch.object(hass.config_entries, "async_reload", reload_mock):
        initial = await start_options_flow(hass, entry)
        result = await hass.config_entries.options.async_configure(
            initial["flow_id"], {CONF_SCAN_INTERVAL: interval}
        )
        await hass.async_block_till_done()

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options.get(CONF_SCAN_INTERVAL) == interval
    assert reload_mock.await_count == 1
    assert_flow_canaries_absent(result, caplog, canaries_absent)


@pytest.mark.parametrize("interval", [299, 86401])
async def test_options_out_of_range_boundaries_are_rejected(
    hass: Any,
    config_entry_factory: Any,
    interval: int,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    entry = add_existing_entry(hass, config_entry_factory())
    reload_mock = AsyncMock(return_value=True)
    if not hasattr(config_entries, "OptionsFlowWithReload"):
        entry.add_update_listener(_async_legacy_reload_entry)

    with patch.object(hass.config_entries, "async_reload", reload_mock):
        initial = await start_options_flow(hass, entry)
        with pytest.raises(InvalidData):
            await hass.config_entries.options.async_configure(
                initial["flow_id"], {CONF_SCAN_INTERVAL: interval}
            )
        await hass.async_block_till_done()
        current_form = hass.config_entries.options.async_progress_by_handler(
            entry.entry_id
        )
        assert list(current_form)
        hass.config_entries.options.async_abort(initial["flow_id"])

    assert entry.options.get(CONF_SCAN_INTERVAL) == DEFAULT_SCAN_INTERVAL
    zero_reloads_ok = reload_mock.await_count == 0
    assert zero_reloads_ok
    log_ok = canaries_absent(caplog.text)
    assert log_ok


@pytest.mark.parametrize(
    "scenario",
    [
        "blank",
        "primary-401",
        "budget-403",
        "timeout",
        "connection",
        "429",
        "malformed",
        "3xx",
    ],
    ids=(
        "blank",
        "primary-401",
        "budget-403",
        "timeout",
        "connection",
        "429",
        "malformed",
        "3xx",
    ),
)
async def test_reauth_validation_errors_preserve_entry_and_never_reload(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    config_entry_factory: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
    scenario: str,
) -> None:
    """Map each reauth validation failure without mutation or reload side effects."""
    override, expected_errors = {
        "blank": (None, {CONF_API_KEY: "invalid_auth"}),
        "primary-401": (
            {"whoami": {"status": 401}},
            {CONF_API_KEY: "invalid_auth"},
        ),
        "budget-403": (
            {"budget": {"status": 403}},
            {"base": "missing_permission"},
        ),
        "timeout": (
            {"whoami": {"exc": asyncio.TimeoutError()}},
            {"base": "cannot_connect"},
        ),
        "connection": (
            {"whoami": {"exc": aiohttp.ClientConnectionError()}},
            {"base": "cannot_connect"},
        ),
        "429": (
            {"whoami": {"status": 429}},
            {"base": "cannot_connect"},
        ),
        "malformed": (
            {"whoami": {"text": "{not-json"}},
            {"base": "unknown"},
        ),
        "3xx": (
            {
                "whoami": {
                    "status": 302,
                    "headers": {"Location": "https://example.invalid"},
                }
            },
            {"base": "unknown"},
        ),
    }[scenario]
    submitted_key = "   " if scenario == "blank" else REPLACEMENT_KEY
    entry = add_existing_entry(
        hass,
        config_entry_factory(
            data={CONF_API_KEY: PRIMARY_KEY, CONF_ADMIN_API_KEY: ADMIN_KEY},
            options={CONF_SCAN_INTERVAL: 600},
        ),
    )
    if override is not None:
        register_primary_responses(**override)
    reload_mock = AsyncMock(return_value=True)
    schedule_reload_mock = Mock()

    with (
        patch.object(hass.config_entries, "async_reload", reload_mock),
        patch.object(
            hass.config_entries, "async_schedule_reload", schedule_reload_mock
        ),
    ):
        initial = await start_reauth(hass, entry)
        result = await hass.config_entries.flow.async_configure(
            initial["flow_id"], {CONF_API_KEY: submitted_key}
        )
        await hass.async_block_till_done()

    result_errors_ok = result.get("errors") == expected_errors
    # Keep the scan in this frame; a helper argument could be printed on failure.
    result_canaries_absent_ok = canaries_absent(caplog.text)
    if result.get("type") in (FlowResultType.FORM, FlowResultType.ABORT):
        result_canaries_absent_ok = (
            canaries_absent(repr(result)) and result_canaries_absent_ok
        )
    assert result_canaries_absent_ok
    result_type_ok = result.get("type") == FlowResultType.FORM
    result_step_ok = result.get("step_id") == "reauth_confirm"
    assert result_type_ok
    assert result_step_ok
    assert result_errors_ok
    entry_data_ok = (
        entry.data.get(CONF_API_KEY) == PRIMARY_KEY
        and entry.data.get(CONF_ADMIN_API_KEY) == ADMIN_KEY
        and set(entry.data) == {CONF_API_KEY, CONF_ADMIN_API_KEY}
    )
    options_unchanged_ok = entry.options == {CONF_SCAN_INTERVAL: 600}
    identity_unchanged_ok = entry.unique_id == CUSTOMER_ID and entry.title == "Test Org"
    zero_reloads_ok = (
        reload_mock.await_count == 0 and schedule_reload_mock.call_count == 0
    )
    assert entry_data_ok
    assert options_unchanged_ok
    assert identity_unchanged_ok
    assert zero_reloads_ok
    if submitted_key.strip() == "":
        assert aioclient_mock.call_count == 0


async def test_user_title_uses_subscription_plan_fallback(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    setup_entry_mock: Any,
    whoami_payload: dict[str, Any],
    subscription_payload: dict[str, Any],
) -> None:
    """Fall back to the subscription plan when whoami plan and org are null."""
    whoami_payload["plan_name"] = None
    whoami_payload["organization_name"] = None
    subscription_payload["plan_name"] = "Vibe Synthetic Team"
    register_primary_responses(
        whoami={"json": whoami_payload},
        subscription={"json": subscription_payload},
    )
    initial = await init_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], {CONF_API_KEY: PRIMARY_KEY}
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "Mistral Vibe Synthetic Team"
    entry = result["result"]
    assert entry.title == "Mistral Vibe Synthetic Team"
    setup_ok = setup_entry_mock.await_count == 1
    assert setup_ok


async def test_user_flow_unknown_when_plan_and_organization_are_all_missing(
    hass: Any,
    aioclient_mock: Any,
    register_primary_responses: Any,
    setup_entry_mock: Any,
    whoami_payload: dict[str, Any],
    subscription_payload: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
) -> None:
    """Reject a titleless account while leaving plan sensors unavailable."""
    whoami_payload["plan_name"] = None
    whoami_payload["organization_name"] = None
    subscription_payload["plan_name"] = None
    register_primary_responses(
        whoami={"json": whoami_payload},
        subscription={"json": subscription_payload},
    )
    initial = await init_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], {CONF_API_KEY: PRIMARY_KEY}
    )

    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}
    assert hass.config_entries.async_entries(DOMAIN) == []
    setup_ok = setup_entry_mock.await_count == 0
    assert setup_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)


@pytest.mark.parametrize(
    ("with_admin", "expected_entities", "expected_http_calls"),
    [(False, 23, 6), (True, 28, 9)],
    ids=["no-admin-23-entities", "admin-28-entities"],
)
async def test_user_flow_to_real_setup_seam(
    hass: Any,
    aioclient_mock: Any,
    freezer: Any,
    register_primary_responses: Any,
    register_admin_responses: Any,
    caplog: pytest.LogCaptureFixture,
    canaries_absent: Any,
    with_admin: bool,
    expected_entities: int,
    expected_http_calls: int,
) -> None:
    """Create and really set up an entry without patching async_setup_entry."""
    freezer.move_to(FLOW_NOW)
    register_primary_responses()
    if with_admin:
        register_admin_responses()
    initial = await init_user_flow(hass)
    user_input = {CONF_API_KEY: PRIMARY_KEY}
    if with_admin:
        user_input[CONF_ADMIN_API_KEY] = ADMIN_KEY

    result = await hass.config_entries.flow.async_configure(
        initial["flow_id"], user_input
    )
    await hass.async_block_till_done()

    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    runtime = getattr(entry, "runtime_data", None)
    assert runtime is not None
    assert runtime.coordinator.data.fetched_at == FLOW_NOW
    entries = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(entries) == expected_entities
    assert len(aioclient_mock.mock_calls) == expected_http_calls
    assert get_entity_state(hass, "vibe_usage_percentage").state == "30.864"
    if with_admin:
        assert get_entity_state(hass, "admin_requests_per_second").state == "12"
        entry_data_ok = (
            entry.data.get(CONF_API_KEY) == PRIMARY_KEY
            and entry.data.get(CONF_ADMIN_API_KEY) == ADMIN_KEY
        )
    else:
        entry_data_ok = (
            entry.data.get(CONF_API_KEY) == PRIMARY_KEY
            and CONF_ADMIN_API_KEY not in entry.data
            and set(entry.data) == {CONF_API_KEY}
        )
        assert runtime.admin_coordinator is None
    assert entry_data_ok
    assert_flow_canaries_absent(result, caplog, canaries_absent)
