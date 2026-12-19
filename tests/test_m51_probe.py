"""Characterize M5-1 initial primary 429 behavior on old HA."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState

from custom_components.mistral_vibe_usage.api import MistralClient
from custom_components.mistral_vibe_usage.const import WHOAMI_URL


async def test_initial_429_real_ha_retry_timestamp(
    hass: Any,
    aioclient_mock: Any,
    config_entry_factory: Any,
    register_primary_responses: Any,
    monkeypatch: Any,
) -> None:
    """Pin ConfigEntryNotReady setup retry and HA's old-HA backoff timing."""
    assert hass.state is CoreState.running
    entry = config_entry_factory()
    entry.add_to_hass(hass)
    register_primary_responses(
        whoami={"status": 429, "headers": {"Retry-After": "86400"}}
    )

    started: list[float] = []
    completed: list[float] = []
    original_get_json = MistralClient._get_json

    async def recording_get_json(self: Any, url: str, **kwargs: Any) -> Any:
        if url == WHOAMI_URL:
            started.append(hass.loop.time())
        try:
            return await original_get_json(self, url, **kwargs)
        finally:
            if url == WHOAMI_URL:
                completed.append(hass.loop.time())

    monkeypatch.setattr(MistralClient, "_get_json", recording_get_json)
    try:
        # HA's first-refresh wrapper raises ConfigEntryNotReady for the 429;
        # SETUP_RETRY and the measured delay below pin its owned backoff.
        setup_result = await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert setup_result is False
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert len(completed) == 1

        deadline = hass.loop.time() + 8
        while (len(completed) < 2 or entry._tries < 2) and hass.loop.time() < deadline:
            await asyncio.sleep(0.02)
        await hass.async_block_till_done()

        assert len(completed) >= 2
        assert entry.state is ConfigEntryState.SETUP_RETRY
        delta = started[1] - started[0]
        print(
            "M51_BASELINE "
            + json.dumps(
                {
                    "ha": "2025.1.4",
                    "retry_after": 86400,
                    "attempt_start_offsets": [
                        round(t - started[0], 3) for t in started
                    ],
                    "first_retry_delta": round(delta, 3),
                    "tries": entry._tries,
                    "state": entry.state.value,
                }
            )
        )
        assert 5.0 <= delta < 8.0
    finally:
        entry.async_cancel_retry_setup()
        await hass.async_block_till_done()
