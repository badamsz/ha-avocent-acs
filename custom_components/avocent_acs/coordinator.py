"""Polling coordinator for the Avocent ACS."""

from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_SCAN_INTERVAL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import AcsAuthError, AcsClient, AcsData, AcsError, AcsHostKeyError
from .const import CONF_FINGERPRINT, CONF_LEGACY_ALGORITHMS, DEFAULT_PORT, DEFAULT_SCAN_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)

type AcsConfigEntry = ConfigEntry[AcsCoordinator]


class AcsCoordinator(DataUpdateCoordinator[AcsData]):
    """Keeps one SSH session open and polls the ACS."""

    config_entry: AcsConfigEntry

    def __init__(self, hass: HomeAssistant, entry: AcsConfigEntry) -> None:
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.data[CONF_HOST]}",
            update_interval=timedelta(seconds=interval),
        )
        self.parent_device_id: str | None = None
        self.client = AcsClient(
            entry.data[CONF_HOST],
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            entry.data.get(CONF_PORT, DEFAULT_PORT),
            fingerprint=entry.data.get(CONF_FINGERPRINT),
            legacy_algorithms=entry.options.get(CONF_LEGACY_ALGORITHMS, entry.data.get(CONF_LEGACY_ALGORITHMS, False)),
        )

    async def _async_update_data(self) -> AcsData:
        try:
            return await self.client.fetch_all()
        except (AcsAuthError, AcsHostKeyError) as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except AcsError as err:
            raise UpdateFailed(str(err)) from err

    async def async_outlet_action(self, pdu_id: str, outlet: int, action: str) -> None:
        """Run an outlet command, then refresh so state reflects reality."""
        try:
            await self.client.outlet_action(pdu_id, outlet, action)
        finally:
            await self.async_request_refresh()

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        await self.client.close()
