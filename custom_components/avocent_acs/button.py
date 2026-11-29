"""Power-cycle buttons for PDU outlets."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AcsConfigEntry, AcsCoordinator
from .switch import _OutletBase

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: AcsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        OutletCycleButton(coordinator, pdu_id, num)
        for pdu_id, pdu in coordinator.data.pdus.items()
        for num in pdu.get("outlets", {})
    )


class OutletCycleButton(_OutletBase, ButtonEntity):
    """Power-cycle one outlet using the PDU's own cycle delay."""

    _attr_device_class = ButtonDeviceClass.RESTART

    def __init__(self, coordinator: AcsCoordinator, pdu_id: str, number: int) -> None:
        super().__init__(coordinator, pdu_id, number, f"outlet_{number}_cycle")
        self._attr_name = f"{self._label()} power cycle"

    async def async_press(self) -> None:
        await self._do("cycle")
