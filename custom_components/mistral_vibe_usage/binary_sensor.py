"""Binary sensors for PAYG status and Vibe over-pace state."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MistralConfigEntry, get_device_info
from .api import BudgetDetail, UsageData
from .coordinator import MistralCoordinator
from .sensor import (
    get_api_budget,
    get_projected_percentage,
    get_vibe_budget,
)

PARALLEL_UPDATES = 0

_HUNDRED = Decimal(100)
BudgetGetter = Callable[[UsageData | None], BudgetDetail | None]


@dataclass(frozen=True, kw_only=True)
class MistralBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describe a binary value derived from coordinator data."""

    value_fn: Callable[[Any], bool | None]


def _payg_value(
    data: UsageData | None,
    getter: BudgetGetter,
    subscription_field: str,
) -> bool | None:
    """Prefer a budget flag and fall back to its subscription-level flag."""
    budget = getter(data)
    if budget is not None:
        payg_enabled = getattr(budget, "payg_enabled", None)
        if payg_enabled is not None:
            return bool(payg_enabled)

    subscription = None if data is None else data.subscription
    payg_enabled = getattr(subscription, subscription_field, None)
    return None if payg_enabled is None else bool(payg_enabled)


def _payg_derivation(
    getter: BudgetGetter, subscription_field: str
) -> Callable[[UsageData | None], bool | None]:
    """Bind a budget getter and subscription field into a PAYG callback."""

    def value(data: UsageData | None) -> bool | None:
        return _payg_value(data, getter, subscription_field)

    return value


def _vibe_over_pace(data: UsageData | None) -> bool | None:
    """Return whether projected Vibe usage is strictly greater than 100%."""
    projection = get_projected_percentage(data, get_vibe_budget(data))
    if projection is None:
        return None
    return projection > _HUNDRED


BINARY_SENSOR_DESCRIPTIONS: tuple[MistralBinarySensorEntityDescription, ...] = (
    MistralBinarySensorEntityDescription(
        key="vibe_payg",
        translation_key="vibe_payg",
        value_fn=_payg_derivation(get_vibe_budget, "vibe_payg_enabled"),
    ),
    MistralBinarySensorEntityDescription(
        key="api_payg",
        translation_key="api_payg",
        value_fn=_payg_derivation(get_api_budget, "payg_enabled"),
    ),
    MistralBinarySensorEntityDescription(
        key="vibe_over_pace",
        translation_key="vibe_over_pace",
        value_fn=_vibe_over_pace,
    ),
)


class MistralBinarySensor(CoordinatorEntity, BinarySensorEntity):
    """A binary sensor derived from the primary coordinator."""

    _attr_has_entity_name = True
    entity_description: MistralBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: MistralCoordinator,
        description: MistralBinarySensorEntityDescription,
        customer_id: str,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize entity identity and its coordinator."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{customer_id}_{description.key}"
        self._attr_device_info = device_info

    def _value(self) -> bool | None:
        """Return None for missing data while preserving an explicit False."""
        data = self.coordinator.data
        if data is None:
            return None
        value = self.entity_description.value_fn(data)
        return None if value is None else bool(value)

    @property
    def available(self) -> bool:
        """Return true only for a successful snapshot with a known state."""
        return super().available and self._value() is not None

    @property
    def is_on(self) -> bool | None:
        """Return the current binary state."""
        return self._value()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MistralConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the three primary binary sensors on the shared device."""
    del hass
    runtime = entry.runtime_data
    data = runtime.coordinator.data
    if data is None:
        return
    customer_id = data.whoami.customer_id
    device_info = get_device_info(entry, customer_id)
    async_add_entities(
        [
            MistralBinarySensor(
                runtime.coordinator,
                description,
                customer_id,
                device_info,
            )
            for description in BINARY_SENSOR_DESCRIPTIONS
        ]
    )
