"""Base entities for the Avocent ACS integration."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AcsCoordinator


class AcsEntity(CoordinatorEntity[AcsCoordinator]):
    """Entity attached to the console server device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AcsCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._base_id = coordinator.config_entry.unique_id or coordinator.config_entry.entry_id
        self._attr_unique_id = f"{self._base_id}_{key}"
        sysinfo = coordinator.data.system
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._base_id)},
            name=sysinfo.get("name") or coordinator.config_entry.title,
            manufacturer="Vertiv / Avocent",
            model=(sysinfo.get("type") or sysinfo.get("model") or "ACS 6000").split(" ")[0],
            model_id=sysinfo.get("part_number"),
            serial_number=sysinfo.get("serial_number"),
            sw_version=_version(sysinfo.get("firmware") or sysinfo.get("firmware_version")),
            hw_version=_version(sysinfo.get("bootcode")),
            configuration_url=f"https://{coordinator.client.host}/",
        )


class AcsPduEntity(CoordinatorEntity[AcsCoordinator]):
    """Entity attached to a PDU chained off an ACS serial port."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AcsCoordinator, pdu_id: str, key: str) -> None:
        super().__init__(coordinator)
        base = coordinator.config_entry.unique_id or coordinator.config_entry.entry_id
        self.pdu_id = pdu_id
        self._attr_unique_id = f"{base}_pdu_{pdu_id}_{key}"
        pdu = coordinator.data.pdus.get(pdu_id, {})
        port = pdu.get("port")
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{base}_pdu_{pdu_id}")},
            name=pdu_id,
            manufacturer=pdu.get("vendor") or None,
            model=pdu.get("model") or None,
            via_device=(DOMAIN, base),
            suggested_area=None,
            serial_number=(pdu.get("details") or {}).get("serial_number"),
            hw_version=f"ACS port {port}" if port else None,
        )

    @property
    def pdu(self) -> dict[str, Any] | None:
        return self.coordinator.data.pdus.get(self.pdu_id)

    @property
    def available(self) -> bool:
        return super().available and self.pdu is not None


def _version(value: str | None) -> str | None:
    """'3.9.0.4 (Aug 5 2021 - 13:32:26)' -> '3.9.0.4'."""
    return value.split(" (")[0].strip() if value else None
