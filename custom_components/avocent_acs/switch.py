"""PDU outlet switches for the Avocent ACS integration."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import AcsError
from .coordinator import AcsConfigEntry, AcsCoordinator
from .entity import AcsPduEntity

PARALLEL_UPDATES = 1

# ACS auto-generated outlet names: <MAC tail>P<port>_<chain>_<outlet>, e.g. 22-4f-6eP1_1_9
AUTO_OUTLET_NAME_RE = re.compile(r"^[0-9a-f]{2}(?:-[0-9a-f]{2}){1,5}p\d+_\d+_\d+$", re.IGNORECASE)


async def async_setup_entry(
    hass: HomeAssistant, entry: AcsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[SwitchEntity] = []
    for pdu_id, pdu in coordinator.data.pdus.items():
        for num, outlet in pdu.get("outlets", {}).items():
            entities.append(OutletSwitch(coordinator, pdu_id, num))
            if outlet.get("locked") is not None:
                entities.append(OutletLockSwitch(coordinator, pdu_id, num))
    async_add_entities(entities)


class _OutletBase(AcsPduEntity):
    def __init__(self, coordinator: AcsCoordinator, pdu_id: str, number: int, key: str) -> None:
        super().__init__(coordinator, pdu_id, key)
        self.number = number

    @property
    def outlet(self) -> dict[str, Any] | None:
        return (self.pdu or {}).get("outlets", {}).get(self.number)

    @property
    def available(self) -> bool:
        return super().available and self.outlet is not None

    def _label(self) -> str:
        outlet = self.coordinator.data.pdus[self.pdu_id]["outlets"][self.number]
        name = outlet.get("name") or ""
        if AUTO_OUTLET_NAME_RE.match(name):
            return f"Outlet {self.number}"
        # Cyclades/Avocent PDUs append "_<n>" to outlet names (USW-AGG_2); drop it.
        suffix = f"_{self.number}"
        if name.endswith(suffix) and len(name) > len(suffix):
            name = name[: -len(suffix)]
        default = not name or name.lower() in (f"outlet{self.number}", f"outlet {self.number}")
        return f"Outlet {self.number}" if default else f"Outlet {self.number} ({name})"

    async def _do(self, action: str) -> None:
        try:
            await self.coordinator.async_outlet_action(self.pdu_id, self.number, action)
        except AcsError as err:
            raise HomeAssistantError(str(err)) from err


class OutletSwitch(_OutletBase, SwitchEntity):
    """Power state of one PDU outlet."""

    _attr_device_class = SwitchDeviceClass.OUTLET

    def __init__(self, coordinator: AcsCoordinator, pdu_id: str, number: int) -> None:
        super().__init__(coordinator, pdu_id, number, f"outlet_{number}")
        self._attr_name = self._label()

    @property
    def is_on(self) -> bool | None:
        return self.outlet.get("state") if self.outlet else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        o = self.outlet or {}
        return {
            "pdu": self.pdu_id,
            "outlet": self.number,
            "outlet_name": o.get("name"),
            "locked": o.get("locked"),
            "raw_status": o.get("status_raw"),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._do("on")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._do("off")


class OutletLockSwitch(_OutletBase, SwitchEntity):
    """Lock an outlet in its current state (Avocent/Cyclades PDUs only)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:power-plug-lock"

    def __init__(self, coordinator: AcsCoordinator, pdu_id: str, number: int) -> None:
        super().__init__(coordinator, pdu_id, number, f"outlet_{number}_lock")
        self._attr_name = f"{self._label()} lock"

    @property
    def is_on(self) -> bool | None:
        return self.outlet.get("locked") if self.outlet else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._do("lock")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._do("unlock")
