"""Binary sensor platform: per-zone suspect flag (shadow, unconnected)."""

from __future__ import annotations

from typing import Optional

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import BeliefShadowEntity, BeliefShadowRuntime
from .belief_state import EntitySpec, entity_specs
from .const import DOMAIN


class BeliefShadowBinarySensor(BeliefShadowEntity, BinarySensorEntity):
    """Suspect flag; in shadow mode nothing is connected to it."""

    @property
    def is_on(self) -> Optional[bool]:
        value, _attrs = self._fresh_value_and_attributes()
        return value


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: BeliefShadowRuntime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        BeliefShadowBinarySensor(runtime, spec)
        for spec in entity_specs()
        if spec.platform == "binary_sensor"
    )
