"""Base entities for the Avocent ACS integration."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import AcsCoordinator

# Newer HA links child devices by the parent's registry id (`via_device_id`)
# and deprecates the identifier tuple (`via_device`), removed in 2027.8.
SUPPORTS_VIA_DEVICE_ID = "via_device_id" in (
    getattr(DeviceInfo, "__dataclass_fields__", None)
    or getattr(DeviceInfo, "__annotations__", {})
)


def base_id(coordinator: AcsCoordinator) -> str:
    entry = coordinator.config_entry
    return entry.unique_id or entry.entry_id


def acs_device_fields(coordinator: AcsCoordinator) -> dict[str, Any]:
    """Device registry fields for the console server itself."""
    sysinfo = coordinator.data.system
    return {
        "identifiers": {(DOMAIN, base_id(coordinator))},
        "name": sysinfo.get("name") or coordinator.config_entry.title,
        "manufacturer": "Vertiv / Avocent",
        "model": (sysinfo.get("type") or sysinfo.get("model") or "ACS 6000").split(" ")[0],
        "model_id": sysinfo.get("part_number"),
        "serial_number": sysinfo.get("serial_number"),
        "sw_version": _version(sysinfo.get("firmware") or sysinfo.get("firmware_version")),
        "hw_version": _version(sysinfo.get("bootcode")),
        "configuration_url": f"https://{coordinator.client.host}/",
    }


class AcsEntity(CoordinatorEntity[AcsCoordinator]):
    """Entity attached to the console server device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AcsCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._base_id = base_id(coordinator)
        self._attr_unique_id = f"{self._base_id}_{key}"
        self._attr_device_info = DeviceInfo(**acs_device_fields(coordinator))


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
            **_via(coordinator, base),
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


def _via(coordinator: AcsCoordinator, base: str) -> dict[str, Any]:
    """Link a PDU device to the console server, in whichever form this HA wants."""
    if SUPPORTS_VIA_DEVICE_ID and coordinator.parent_device_id:
        return {"via_device_id": coordinator.parent_device_id}
    return {"via_device": (DOMAIN, base)}
