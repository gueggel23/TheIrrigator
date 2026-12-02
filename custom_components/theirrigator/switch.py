"""Enable switches for the controller, programs and zones."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SprinklerConfigEntry
from .entity import SprinklerEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: SprinklerConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    entities: list[SwitchEntity] = [ControllerSwitch(m), WinterSwitch(m)]
    entities += [ProgramSwitch(m, p) for p in m.programs]
    entities += [ZoneEnabledSwitch(m, z) for z in m.zones]
    add(entities)


class ControllerSwitch(SprinklerEntity, SwitchEntity):
    _attr_translation_key = "controller"

    def __init__(self, manager) -> None:
        super().__init__(manager, "controller_enabled")

    @property
    def is_on(self) -> bool:
        return self.manager.controller.enabled

    async def _set(self, on: bool) -> None:
        await self.manager.async_set_value(lambda: setattr(self.manager.controller, "enabled", on))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)


class ProgramSwitch(SprinklerEntity, SwitchEntity):
    _attr_translation_key = "program"

    def __init__(self, manager, program_id: str) -> None:
        super().__init__(manager, f"program_{program_id}_enabled")
        self.program_id = program_id
        self._attr_translation_placeholders = {"name": manager.programs[program_id].name}

    @property
    def is_on(self) -> bool:
        return self.manager.programs[self.program_id].enabled

    async def _set(self, on: bool) -> None:
        program = self.manager.programs[self.program_id]
        await self.manager.async_set_value(lambda: setattr(program, "enabled", on))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)


class ZoneEnabledSwitch(SprinklerEntity, SwitchEntity):
    _attr_translation_key = "zone_enabled"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, manager, zone_id: str) -> None:
        super().__init__(manager, f"zone_{zone_id}_enabled")
        self.zone_id = zone_id
        self._attr_translation_placeholders = {"name": manager.zones[zone_id].name}

    @property
    def is_on(self) -> bool:
        return self.manager.zones[self.zone_id].enabled

    async def _set(self, on: bool) -> None:
        zone = self.manager.zones[self.zone_id]
        await self.manager.async_set_value(lambda: setattr(zone, "enabled", on))
        if not on:
            await self.manager.async_stop_runs([self.zone_id])

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)


class WinterSwitch(SprinklerEntity, SwitchEntity):
    """Manual winter mode: no scheduled watering (the season range applies on top)."""

    _attr_translation_key = "winter"
    _attr_icon = "mdi:snowflake"

    def __init__(self, manager) -> None:
        super().__init__(manager, "winter_mode")

    @property
    def is_on(self) -> bool:
        return self.manager.controller.winter_manual

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        from homeassistant.util import dt as dt_util

        return {"winter_now": self.manager.controller.winter(dt_util.utcnow())}

    async def _set(self, on: bool) -> None:
        await self.manager.async_set_value(
            lambda: setattr(self.manager.controller, "winter_manual", on)
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
