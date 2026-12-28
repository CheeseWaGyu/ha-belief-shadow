"""Config flow: pair the add-on consumer key with fingerprint confirmation.

Single instance only.  The public key is not a secret; the fingerprint step
exists so the person pairing can confirm the key really is the add-on's
before any signed update from it is trusted.
"""

from __future__ import annotations

from typing import Any, Optional

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult

from .belief_state import (
    DEFAULT_HA_PORT,
    BeliefValidationError,
    validate_config_input,
)
from .const import CONF_HA_PORT, CONF_CONSUMER_PUBLIC_KEY, DEVICE_NAME, DOMAIN


class BeliefShadowConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Pairing flow: key + port, then fingerprint confirmation."""

    VERSION = 1

    def __init__(self) -> None:
        self._pending: Optional[dict[str, Any]] = None

    async def async_step_user(
        self, user_input: Optional[dict[str, Any]] = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            try:
                self._pending = validate_config_input(
                    user_input.get(CONF_CONSUMER_PUBLIC_KEY),
                    user_input.get(CONF_HA_PORT, DEFAULT_HA_PORT),
                )
            except BeliefValidationError as err:
                errors["base"] = err.code
            else:
                return await self.async_step_confirm()

        schema = vol.Schema(
            {
                vol.Required(CONF_CONSUMER_PUBLIC_KEY): str,
                vol.Optional(
                    CONF_HA_PORT, default=DEFAULT_HA_PORT
                ): vol.All(vol.Coerce(int), vol.Range(min=1024, max=65535)),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_confirm(
        self, user_input: Optional[dict[str, Any]] = None
    ) -> FlowResult:
        assert self._pending is not None
        if user_input is not None:
            return self.async_create_entry(
                title=DEVICE_NAME,
                data={
                    CONF_CONSUMER_PUBLIC_KEY: self._pending[CONF_CONSUMER_PUBLIC_KEY],
                    CONF_HA_PORT: self._pending[CONF_HA_PORT],
                },
            )
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders={"fingerprint": self._pending["fingerprint"]},
        )
