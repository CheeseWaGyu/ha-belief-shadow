"""Constants for the belief_shadow companion integration."""

from __future__ import annotations

from .belief_state import DEFAULT_HA_PORT, DEVICE_NAME, DOMAIN

__all__ = [
    "CONF_HA_PORT",
    "CONF_CONSUMER_PUBLIC_KEY",
    "DEFAULT_HA_PORT",
    "DEVICE_NAME",
    "DOMAIN",
    "PLATFORMS",
]

CONF_CONSUMER_PUBLIC_KEY = "consumer_public_key"
CONF_HA_PORT = "ha_port"

PLATFORMS: tuple[str, ...] = ("sensor", "binary_sensor")
