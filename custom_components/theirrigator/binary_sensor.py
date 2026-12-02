"""Restriction indicator: true while scheduled watering is held back."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SprinklerConfigEntry
from .entity import SprinklerEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: SprinklerConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([RestrictionSensor(entry.runtime_data)])


class RestrictionSensor(SprinklerEntity, BinarySensorEntity):
    _attr_translation_key = "restricted"

    def __init__(self, manager) -> None:
        super().__init__(manager, "restricted")

    @property
    def is_on(self) -> bool:
        return bool(self.manager.controller.blocked)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "reasons": list(self.manager.controller.blocked),
            "forecast_rain_24h": self.manager.weather.forecast_rain,
        }
