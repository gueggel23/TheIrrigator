"""Water level (percent applied to programs that use weather adjustment)."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SprinklerConfigEntry
from .entity import SprinklerEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: SprinklerConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([WaterLevel(entry.runtime_data)])


class WaterLevel(SprinklerEntity, NumberEntity):
    _attr_translation_key = "water_level"
    _attr_native_min_value = 0
    _attr_native_max_value = 250
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.BOX

    def __init__(self, manager) -> None:
        super().__init__(manager, "water_level")

    @property
    def native_value(self) -> float:
        return self.manager.controller.water_level

    async def async_set_native_value(self, value: float) -> None:
        await self.manager.async_set_value(
            lambda: setattr(self.manager.controller, "water_level", int(value))
        )
