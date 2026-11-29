"""Config flow for the Avocent ACS integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_SCAN_INTERVAL, CONF_USERNAME
from homeassistant.core import callback

from .client import AcsAuthError, AcsClient, AcsConnectionError, AcsError
from .const import (
    CONF_FINGERPRINT,
    CONF_LEGACY_ALGORITHMS,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
)
from . import parsers

_LOGGER = logging.getLogger(__name__)

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Optional(CONF_PORT, default=DEFAULT_PORT): vol.All(int, vol.Range(1, 65535)),
        vol.Required(CONF_USERNAME, default="admin"): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_LEGACY_ALGORITHMS, default=False): bool,
    }
)


async def _probe(data: Mapping[str, Any]) -> tuple[str, dict[str, str]]:
    """Log in (trust-on-first-use for the host key) and read system info."""
    client = AcsClient(
        data[CONF_HOST],
        data[CONF_USERNAME],
        data[CONF_PASSWORD],
        data.get(CONF_PORT, DEFAULT_PORT),
        legacy_algorithms=data.get(CONF_LEGACY_ALGORITHMS, False),
    )
    try:
        fingerprint = await client.connect()
        info = parsers.parse_kv(await client.show("/system/information"))
    finally:
        await client.close()
    return fingerprint, info


def _errors_for(err: Exception) -> dict[str, str]:
    if isinstance(err, AcsAuthError):
        return {"base": "invalid_auth"}
    if isinstance(err, (AcsConnectionError, OSError)):
        _LOGGER.warning("Could not set up ACS: %s", err)
        return {"base": "cannot_connect"}
    _LOGGER.exception("Unexpected error talking to ACS")
    return {"base": "unknown"}


class AcsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up an ACS 6000 over SSH."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            try:
                fingerprint, info = await _probe(user_input)
            except (AcsError, OSError) as err:
                errors = _errors_for(err)
                detail = str(err)
            else:
                unique = info.get("serial_number") or user_input[CONF_HOST]
                await self.async_set_unique_id(unique)
                self._abort_if_unique_id_configured(updates={CONF_HOST: user_input[CONF_HOST]})
                title = (
                    info.get("name")
                    or (info.get("type") or "").split(" ")[0]
                    or user_input[CONF_HOST]
                )
                return self.async_create_entry(
                    title=title,
                    data={**user_input, CONF_FINGERPRINT: fingerprint},
                )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input or {}),
            errors=errors,
            description_placeholders={"error": detail},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Re-enter the password and re-pin the host key (e.g. after a firmware reflash)."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            data = {**entry.data, **user_input}
            try:
                fingerprint, _ = await _probe(data)
            except (AcsError, OSError) as err:
                errors = _errors_for(err)
                detail = str(err)
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={**user_input, CONF_FINGERPRINT: fingerprint}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME, default=entry.data[CONF_USERNAME]): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            description_placeholders={
                "host": entry.data[CONF_HOST],
                "fingerprint": entry.data.get(CONF_FINGERPRINT, "unknown"),
                "error": detail,
            },
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> OptionsFlow:
        return AcsOptionsFlow()


class AcsOptionsFlow(OptionsFlow):
    """Polling interval and SSH algorithm compatibility."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        opts = self.config_entry.options
        data = self.config_entry.data
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=opts.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                    ): vol.All(int, vol.Range(min=MIN_SCAN_INTERVAL, max=3600)),
                    vol.Optional(
                        CONF_LEGACY_ALGORITHMS,
                        default=opts.get(CONF_LEGACY_ALGORITHMS, data.get(CONF_LEGACY_ALGORITHMS, False)),
                    ): bool,
                }
            ),
        )
