"""Sensors for the Avocent ACS integration."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import parsers
from .coordinator import AcsConfigEntry, AcsCoordinator
from .entity import AcsEntity, AcsPduEntity

PORT_STATES = ["idle", "in_use", "disabled", "unknown"]

PDU_READINGS: dict[str, tuple[str, SensorDeviceClass, str, SensorStateClass]] = {
    "current": ("Current", SensorDeviceClass.CURRENT, UnitOfElectricCurrent.AMPERE, SensorStateClass.MEASUREMENT),
    "power": ("Power", SensorDeviceClass.POWER, UnitOfPower.WATT, SensorStateClass.MEASUREMENT),
    "voltage": ("Voltage", SensorDeviceClass.VOLTAGE, UnitOfElectricPotential.VOLT, SensorStateClass.MEASUREMENT),
    "temperature": ("Temperature", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS, SensorStateClass.MEASUREMENT),
    "energy": ("Energy", SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, SensorStateClass.TOTAL_INCREASING),
    "power_factor": ("Power factor", SensorDeviceClass.POWER_FACTOR, None, SensorStateClass.MEASUREMENT),
}


async def async_setup_entry(
    hass: HomeAssistant, entry: AcsConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    data = coordinator.data
    entities: list[SensorEntity] = [
        FirmwareSensor(coordinator),
        ActiveSessionsSensor(coordinator),
        PortsInUseSensor(coordinator),
    ]
    if parsers.parse_uptime(data.system.get("uptime")) is not None:
        entities.append(LastBootSensor(coordinator))
    if data.usage.get("memory_used_pct") is not None:
        entities.append(MemorySensor(coordinator))
    entities += [PortSensor(coordinator, num) for num in sorted(data.ports)]
    for pdu_id, pdu in data.pdus.items():
        for reading in pdu["readings"]:
            if reading in PDU_READINGS:
                entities.append(PduReadingSensor(coordinator, pdu_id, reading))
        for num, outlet in pdu.get("outlets", {}).items():
            for reading in ("current", "power"):
                if outlet.get(reading) is not None:
                    entities.append(OutletReadingSensor(coordinator, pdu_id, num, reading))
    async_add_entities(entities)


class LastBootSensor(AcsEntity, SensorEntity):
    _attr_translation_key = "last_boot"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: AcsCoordinator) -> None:
        super().__init__(coordinator, "last_boot")
        self._boot: datetime | None = None

    @property
    def native_value(self) -> datetime | None:
        seconds = parsers.parse_uptime(self.coordinator.data.system.get("uptime"))
        if seconds is None:
            return None
        boot = (dt_util.utcnow() - timedelta(seconds=seconds)).replace(second=0, microsecond=0)
        # Avoid flapping by a minute between polls.
        if self._boot is None or abs((boot - self._boot).total_seconds()) > 120:
            self._boot = boot
        return self._boot


class FirmwareSensor(AcsEntity, SensorEntity):
    _attr_translation_key = "firmware"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: AcsCoordinator) -> None:
        super().__init__(coordinator, "firmware")

    @property
    def native_value(self) -> str | None:
        s = self.coordinator.data.system
        value = s.get("firmware") or s.get("firmware_version")
        return value.split(" (")[0].strip() if value else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self.coordinator.data.system)


class MemorySensor(AcsEntity, SensorEntity):
    _attr_translation_key = "memory_used"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: AcsCoordinator) -> None:
        super().__init__(coordinator, "memory_used")

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.usage.get("memory_used_pct")


class ActiveSessionsSensor(AcsEntity, SensorEntity):
    _attr_translation_key = "active_sessions"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: AcsCoordinator) -> None:
        super().__init__(coordinator, "active_sessions")

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.sessions)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"sessions": self.coordinator.data.sessions}


class PortsInUseSensor(AcsEntity, SensorEntity):
    _attr_translation_key = "ports_in_use"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: AcsCoordinator) -> None:
        super().__init__(coordinator, "ports_in_use")

    @property
    def native_value(self) -> int:
        return sum(1 for p in self.coordinator.data.ports.values() if _port_state(p) == "in_use")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "ports": [
                p.get("name") or p["number"]
                for p in self.coordinator.data.ports.values()
                if _port_state(p) == "in_use"
            ]
        }


def _is_default_port_name(name: str, number: int) -> bool:
    """ACS default target names: empty, ttySn, or <prefix>-p-<n> (e.g. 22-4f-6e-p-3)."""
    lowered = name.lower()
    return (
        not name
        or lowered.startswith("ttys")
        or lowered.endswith(f"-p-{number}")
        or "-p-" in lowered and lowered.rsplit("-p-", 1)[1].isdigit()
    )


def _port_state(port: dict[str, Any]) -> str:
    status = (port.get("status") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if status in ("idle", "in_use"):
        return status
    if port.get("profile") in ("disabled", "") and not status:
        return "disabled"
    if status in ("inuse", "busy", "connected"):
        return "in_use"
    return "unknown"


class PortSensor(AcsEntity, SensorEntity):
    """Idle / In-Use state of one serial port."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = PORT_STATES
    _attr_translation_key = "serial_port"

    def __init__(self, coordinator: AcsCoordinator, number: int) -> None:
        super().__init__(coordinator, f"port_{number}")
        self.number = number
        port = coordinator.data.ports[number]
        name = port.get("name") or ""
        default_name = _is_default_port_name(name, number)
        if default_name:
            self._attr_translation_placeholders = {"name": f"Port {number}"}
        else:
            self._attr_translation_placeholders = {"name": f"Port {number} ({name})"}
        # Console ports you've named are enabled; unnamed/default ones can be enabled by hand.
        self._attr_entity_registry_enabled_default = port.get("profile") == "cas" and not default_name

    @property
    def _port(self) -> dict[str, Any] | None:
        return self.coordinator.data.ports.get(self.number)

    @property
    def available(self) -> bool:
        return super().available and self._port is not None

    @property
    def native_value(self) -> str | None:
        return _port_state(self._port) if self._port else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        p = self._port or {}
        return {
            "port": self.number,
            "target_name": p.get("name"),
            "device": p.get("device"),
            "profile": p.get("profile"),
            "settings": p.get("settings"),
            "users": p.get("users", []),
        }


class PduReadingSensor(AcsPduEntity, SensorEntity):
    def __init__(self, coordinator: AcsCoordinator, pdu_id: str, reading: str) -> None:
        super().__init__(coordinator, pdu_id, reading)
        self.reading = reading
        name, dev_class, unit, state_class = PDU_READINGS[reading]
        self._attr_name = name
        self._attr_device_class = dev_class
        self._attr_native_unit_of_measurement = unit
        self._attr_state_class = state_class

    @property
    def native_value(self) -> float | None:
        return (self.pdu or {}).get("readings", {}).get(self.reading)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.reading != "current":
            return None
        pdu = self.pdu or {}
        return {
            "status": pdu.get("status"),
            "alarm": pdu.get("alarm"),
            "outlets_on": pdu.get("outlets_on"),
            "outlet_count": pdu.get("outlet_count"),
            "position": pdu.get("port"),
        }


class OutletReadingSensor(AcsPduEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: AcsCoordinator, pdu_id: str, number: int, reading: str) -> None:
        super().__init__(coordinator, pdu_id, f"outlet_{number}_{reading}")
        self.number = number
        self.reading = reading
        outlet = coordinator.data.pdus[pdu_id]["outlets"][number]
        name, dev_class, unit, _ = PDU_READINGS[reading]
        self._attr_name = f"{outlet['name']} {name.lower()}"
        self._attr_device_class = dev_class
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self) -> float | None:
        outlet = (self.pdu or {}).get("outlets", {}).get(self.number)
        return outlet.get(self.reading) if outlet else None
