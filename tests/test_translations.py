"""Cross-check literal translations against the integration's Python contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from conftest import (
    ADMIN_SENSOR_KEYS,
    BINARY_SENSOR_KEYS,
    PRIMARY_SENSOR_KEYS,
)
from homeassistant.const import CONF_API_KEY, CONF_SCAN_INTERVAL

from custom_components.mistral_vibe_usage.binary_sensor import (
    BINARY_SENSOR_DESCRIPTIONS,
)
from custom_components.mistral_vibe_usage.const import CONF_ADMIN_API_KEY
from custom_components.mistral_vibe_usage.sensor import (
    ADMIN_SENSOR_DESCRIPTIONS,
    PRIMARY_SENSOR_DESCRIPTIONS,
)

ROOT = Path(__file__).resolve().parents[1]
INTEGRATION = ROOT / "custom_components" / "mistral_vibe_usage"
STRINGS_PATH = INTEGRATION / "strings.json"
EN_PATH = INTEGRATION / "translations" / "en.json"


def load_strings() -> dict[str, Any]:
    """Load the literal English string catalog."""
    return json.loads(STRINGS_PATH.read_text(encoding="utf-8"))


def test_strings_and_english_translation_are_byte_identical() -> None:
    assert STRINGS_PATH.read_bytes() == EN_PATH.read_bytes()


def test_translation_text_is_literal_not_core_key_references() -> None:
    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
        elif isinstance(value, str):
            assert "[%key:" not in value

    walk(load_strings())


def test_entity_translation_keys_match_python_and_fixed_contract() -> None:
    strings = load_strings()
    primary_keys = {item.translation_key for item in PRIMARY_SENSOR_DESCRIPTIONS}
    admin_keys = {item.translation_key for item in ADMIN_SENSOR_DESCRIPTIONS}
    binary_keys = {item.translation_key for item in BINARY_SENSOR_DESCRIPTIONS}

    assert len(PRIMARY_SENSOR_DESCRIPTIONS) == 20
    assert len(ADMIN_SENSOR_DESCRIPTIONS) == 5
    assert len(BINARY_SENSOR_DESCRIPTIONS) == 3
    assert primary_keys == PRIMARY_SENSOR_KEYS
    assert admin_keys == ADMIN_SENSOR_KEYS
    assert binary_keys == BINARY_SENSOR_KEYS
    assert all(
        item.key == item.translation_key
        for item in (
            *PRIMARY_SENSOR_DESCRIPTIONS,
            *ADMIN_SENSOR_DESCRIPTIONS,
            *BINARY_SENSOR_DESCRIPTIONS,
        )
    )
    assert set(strings["entity"]["sensor"]) == primary_keys | admin_keys
    assert set(strings["entity"]["binary_sensor"]) == binary_keys


FLOW_ERROR_KEYS = frozenset(
    {
        "invalid_auth",
        "cannot_connect",
        "missing_permission",
        "unknown",
        "invalid_admin_auth",
    }
)
FLOW_ABORT_KEYS = frozenset(
    {
        "reauth_successful",
        "already_configured",
        "unique_id_mismatch",
        "already_in_progress",
    }
)


def test_flow_error_keys_match_fixed_contract() -> None:
    """Compare translations to contractual keys, not private Python identifiers."""
    assert set(load_strings()["config"]["error"]) == FLOW_ERROR_KEYS


def test_flow_abort_keys_match_fixed_contract() -> None:
    """Keep helper-emitted abort reasons without pinning call-site defaults."""
    assert set(load_strings()["config"]["abort"]) == FLOW_ABORT_KEYS


def test_flow_step_and_field_keys_match_python_schema() -> None:
    strings = load_strings()
    assert set(strings["config"]["step"]) == {"user", "reauth_confirm"}
    assert set(strings["config"]["step"]["user"]["data"]) == {
        CONF_API_KEY,
        CONF_ADMIN_API_KEY,
    }
    assert set(strings["config"]["step"]["reauth_confirm"]["data"]) == {CONF_API_KEY}
    assert set(strings["options"]["step"]) == {"init"}
    assert set(strings["options"]["step"]["init"]["data"]) == {CONF_SCAN_INTERVAL}
