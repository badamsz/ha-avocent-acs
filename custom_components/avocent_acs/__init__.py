"""Avocent ACS 6000 console server integration (SSH CLI based)."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .coordinator import AcsConfigEntry, AcsCoordinator
from .entity import acs_device_fields

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR, Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: AcsConfigEntry) -> bool:
    coordinator = AcsCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    # Register the console server first so PDU devices can point at it by id.
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **acs_device_fields(coordinator)
    )
    coordinator.parent_device_id = device.id
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AcsConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.client.close()
    return unloaded


async def _async_reload(hass: HomeAssistant, entry: AcsConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
