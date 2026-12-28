"""Belief Shadow (phantom) companion integration.

Shadow mode only: this integration publishes belief entities and nothing
else.  It registers no services, operates no other entities, subscribes to
no events other than its own freshness timer, and makes no outbound
connections.  The single inbound path is ``POST /belief`` on Home
Assistant's HTTP server, accepted only from 127.0.0.1 and only with a valid
Ed25519 signature from the paired add-on consumer key (see belief_state.py).

The add-on POSTs to ``http://127.0.0.1:<ha_port>/belief`` where
``ha_port`` (default 8123) is Home Assistant's own HTTP port; the config
entry records it as pairing metadata that must match the add-on option.
No dedicated listener is opened, so the inbound surface stays the single
signed, loopback-only view.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.event import async_track_time_interval

from .belief_state import (
    BeliefStore,
    BeliefValidationError,
    EntitySpec,
    entity_value_and_attributes,
    is_loopback_peer,
    parse_public_key,
)
from .const import CONF_HA_PORT, CONF_CONSUMER_PUBLIC_KEY, DEVICE_NAME, DOMAIN

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]

# How often entity availability is re-checked against the 2-minute freshness
# window, so stale beliefs flip to unavailable promptly.
FRESHNESS_CHECK_INTERVAL = timedelta(seconds=15)

# A belief update is a few hundred bytes; refuse anything absurd before
# spending signature-verification effort on it.
MAX_BODY_BYTES = 64 * 1024

_VIEW_REGISTERED = f"{DOMAIN}_view_registered"


class BeliefShadowRuntime:
    """Per-config-entry runtime: the store plus its entities."""

    def __init__(self, entry: ConfigEntry) -> None:
        self.entry = entry
        self.ha_port: int = entry.data[CONF_HA_PORT]
        self.store = BeliefStore(
            expected_public_key=parse_public_key(entry.data[CONF_CONSUMER_PUBLIC_KEY])
        )
        self.entities: list[BeliefShadowEntity] = []
        self.accept_lock = asyncio.Lock()
        self._unsub_freshness: Optional[Any] = None

    @callback
    def async_write_all_states(self) -> None:
        for entity in self.entities:
            if entity.hass is not None:
                entity.async_write_ha_state()

    def start_freshness_timer(self, hass: HomeAssistant) -> None:
        @callback
        def _check_freshness(_now: datetime) -> None:
            # Rewriting state re-evaluates `available` against the store,
            # which is what turns stale beliefs unavailable (the last value
            # is not held).
            self.async_write_all_states()

        self._unsub_freshness = async_track_time_interval(
            hass, _check_freshness, FRESHNESS_CHECK_INTERVAL
        )

    def stop_freshness_timer(self) -> None:
        if self._unsub_freshness is not None:
            self._unsub_freshness()
            self._unsub_freshness = None


def _runtime(hass: HomeAssistant) -> Optional[BeliefShadowRuntime]:
    entries = hass.data.get(DOMAIN, {})
    for value in entries.values():
        if isinstance(value, BeliefShadowRuntime):
            return value
    return None


class BeliefUpdateView(HomeAssistantView):
    """Signed belief updates from the add-on, loopback only.

    ``requires_auth`` is False because the add-on holds no Home Assistant
    token by design; authentication is the loopback source check plus the
    Ed25519 signature against the paired public key.  Forwarded-for headers
    are deliberately ignored: only the direct peer counts.
    """

    url = "/belief"
    name = f"{DOMAIN}:belief"
    requires_auth = False

    async def post(self, request: web.Request) -> web.Response:
        if not is_loopback_peer(request.remote):
            return web.json_response({"error": "loopback_only"}, status=403)
        hass: HomeAssistant = request.app["hass"]
        runtime = _runtime(hass)
        if runtime is None:
            return web.json_response({"error": "not_configured"}, status=503)
        if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
            return web.json_response({"error": "body_too_large"}, status=413)
        try:
            envelope = await request.json()
        except ValueError:
            return web.json_response({"error": "invalid_json"}, status=400)

        now = datetime.now(timezone.utc)
        async with runtime.accept_lock:
            try:
                # Pure-Python Ed25519 verification runs in the executor so a
                # burst of updates cannot stall the event loop.  The lock
                # keeps seq monotonicity checks race-free.
                accepted = await hass.async_add_executor_job(
                    runtime.store.accept, envelope, now
                )
            except BeliefValidationError as err:
                _LOGGER.debug("Rejected belief update: %s", err.code)
                return web.json_response({"error": err.code}, status=400)
        runtime.async_write_all_states()
        return web.json_response({"accepted": True, "seq": accepted.seq}, status=202)


class BeliefShadowEntity(Entity):
    """Base entity: state is always derived live from the store.

    When no fresh belief exists the entity is unavailable and exposes no
    held value.
    """

    _attr_has_entity_name = False
    _attr_should_poll = False

    def __init__(self, runtime: BeliefShadowRuntime, spec: EntitySpec) -> None:
        self._runtime = runtime
        self._spec = spec
        self.entity_id = spec.suggested_entity_id
        self._attr_unique_id = spec.unique_id
        self._attr_name = spec.name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, "belief_shadow")},
            name=DEVICE_NAME,
            manufacturer="phantom-probability",
            model="Belief Shadow (shadow mode)",
        )

    async def async_added_to_hass(self) -> None:
        self._runtime.entities.append(self)

    async def async_will_remove_from_hass(self) -> None:
        if self in self._runtime.entities:
            self._runtime.entities.remove(self)

    def _fresh_value_and_attributes(self) -> tuple[Any, dict[str, Any]]:
        belief = self._runtime.store.fresh_belief(datetime.now(timezone.utc))
        return entity_value_and_attributes(self._spec, belief)

    @property
    def available(self) -> bool:
        value, _attrs = self._fresh_value_and_attributes()
        return value is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        _value, attrs = self._fresh_value_and_attributes()
        return attrs


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    runtime = BeliefShadowRuntime(entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = runtime

    if not hass.data.get(_VIEW_REGISTERED):
        # HA cannot unregister views; the view stays for the life of the
        # process and answers 503 while no entry is loaded.
        hass.http.register_view(BeliefUpdateView())
        hass.data[_VIEW_REGISTERED] = True

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    runtime.start_freshness_timer(hass)
    _LOGGER.info(
        "Belief Shadow ready: POST /belief (loopback, signed) on the HA HTTP "
        "port; stored ha_port=%s is pairing metadata only",
        runtime.ha_port,
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    runtime: BeliefShadowRuntime = hass.data[DOMAIN][entry.entry_id]
    runtime.stop_freshness_timer()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unloaded
