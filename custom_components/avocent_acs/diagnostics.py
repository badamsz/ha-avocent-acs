"""Diagnostics: parsed data plus raw CLI output, to help tune parsers."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .client import AcsError
from .coordinator import AcsConfigEntry

TO_REDACT = {CONF_PASSWORD, "serial_number", "client_ip", "ip_address"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: AcsConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    try:
        raw = await coordinator.client.raw_dump()
    except AcsError as err:
        raw = {"error": str(err)}
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "parsed": async_redact_data(asdict(coordinator.data), TO_REDACT) if coordinator.data else None,
        "raw_cli_output": raw,
    }
