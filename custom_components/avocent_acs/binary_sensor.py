"""Binary sensors for the Avocent ACS integration."""

from __future__ import annotations

import re

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import parsers
from .coordinator import AcsConfigEntry, AcsCoordinator
from .entity import AcsEntity

PSU_KEY_RE = re.compile(r"^(?:power_?supply|ps|psu)_?(\d+)")


async def async_setup_entry(
    hass: HomeAssistant, entry: AcsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities = []
    for key in coordinator.data.system:
        match = PSU_KEY_RE.match(key)
        if match:
            entities.append(PowerSupplySensor(coordinator, key, int(match.group(1))))
    async_add_entities(entities)


class PowerSupplySensor(AcsEntity, BinarySensorEntity):
    """On when the power supply reports power (dual-PSU DAC models)."""

    _attr_device_class = BinarySensorDeviceClass.POWER
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "power_supply"

    def __init__(self, coordinator: AcsCoordinator, key: str, number: int) -> None:
        super().__init__(coordinator, f"psu_{number}")
        self.key = key
        self._attr_translation_placeholders = {"number": str(number)}

    @property
    def is_on(self) -> bool | None:
        return parsers.to_bool(self.coordinator.data.system.get(self.key))

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        return {"raw_state": self.coordinator.data.system.get(self.key)}
