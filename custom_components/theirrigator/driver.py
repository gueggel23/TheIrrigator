"""Output driver: switches Home Assistant entities (MySensors, ESPHome, ...).

MySensors nodes appear in Home Assistant as `switch` entities (S_SPRINKLER or
S_BINARY with V_STATUS). Without optimistic mode the entity only changes state
once the node echoes the new value, which we use as switching confirmation.
Commands are spaced out so the radio gateway does not drop messages.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from homeassistant.const import ATTR_ENTITY_ID, STATE_ON, STATE_OPEN
from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


class EntityDriver:
    """Turns entities on/off, one command at a time, and verifies the result."""

    def __init__(
        self,
        hass: HomeAssistant,
        spacing_ms: int,
        confirm_timeout: float,
        on_error: Callable[[str, bool], None],
    ) -> None:
        self.hass = hass
        self.spacing = spacing_ms / 1000
        self.confirm_timeout = confirm_timeout
        self.on_error = on_error
        self._lock = asyncio.Lock()
        self._wanted: dict[str, bool] = {}

    @staticmethod
    def is_on(state: str | None) -> bool:
        return state in (STATE_ON, STATE_OPEN, "opening")

    async def async_set(self, entity_id: str, on: bool) -> None:
        self._wanted[entity_id] = on
        async with self._lock:
            await self._send(entity_id, on)
            if self.spacing:
                await asyncio.sleep(self.spacing)
        self.hass.async_create_background_task(
            self._confirm(entity_id, on), f"theirrigator confirm {entity_id}"
        )

    async def _send(self, entity_id: str, on: bool) -> None:
        domain = entity_id.split(".", 1)[0]
        if domain == "valve":
            service = "open_valve" if on else "close_valve"
        else:
            service = "turn_on" if on else "turn_off"
        try:
            await self.hass.services.async_call(
                domain, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
            )
        except Exception:  # noqa: BLE001 - a failed node must not stop the queue
            _LOGGER.exception("Could not switch %s %s", entity_id, "on" if on else "off")

    async def _confirm(self, entity_id: str, on: bool) -> None:
        for attempt in range(2):
            await asyncio.sleep(self.confirm_timeout)
            if self._wanted.get(entity_id) != on:
                return  # a newer command superseded this one
            state = self.hass.states.get(entity_id)
            if state is not None and self.is_on(state.state) == on:
                return
            if attempt == 0:
                _LOGGER.warning("%s did not confirm %s, retrying", entity_id, on)
                async with self._lock:
                    await self._send(entity_id, on)
                    if self.spacing:
                        await asyncio.sleep(self.spacing)
        _LOGGER.error("%s did not switch %s", entity_id, "on" if on else "off")
        self.on_error(entity_id, on)
