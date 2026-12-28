"""Sensor platform: interval bounds, per-zone decision, and health."""

from __future__ import annotations

from typing import Any, Optional

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import BeliefShadowEntity, BeliefShadowRuntime
from .belief_state import DECISIONS, EntitySpec, entity_specs
from .const import DOMAIN


class BeliefShadowSensor(BeliefShadowEntity, SensorEntity):
    """A belief sensor whose value is derived live from the store."""

    def __init__(self, runtime: BeliefShadowRuntime, spec: EntitySpec) -> None:
        super().__init__(runtime, spec)
        if spec.kind == "decision":
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = list(DECISIONS)

    @property
    def native_value(self) -> Optional[Any]:
        value, _attrs = self._fresh_value_and_attributes()
        return value


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: BeliefShadowRuntime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        BeliefShadowSensor(runtime, spec)
        for spec in entity_specs()
        if spec.platform == "sensor"
    )
