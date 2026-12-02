"""Restriction indicator: true while scheduled watering is held back."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SprinklerConfigEntry
from .entity import SprinklerEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: SprinklerConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    entities: list[BinarySensorEntity] = [RestrictionSensor(m)]
    if m.flow_conf.get("flow_sensor"):
        entities.append(FlowAlarmSensor(m))
    add(entities)


class RestrictionSensor(SprinklerEntity, BinarySensorEntity):
    _attr_translation_key = "restricted"

    def __init__(self, manager) -> None:
        super().__init__(manager, "restricted")

    @property
    def is_on(self) -> bool:
        return bool(self.manager.controller.block_reasons(dt_util.utcnow()))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "reasons": self.manager.controller.block_reasons(dt_util.utcnow()),
            "forecast_rain_24h": self.manager.weather.forecast_rain,
        }


class FlowAlarmSensor(SprinklerEntity, BinarySensorEntity):
    """On while a leak, high-flow or low-flow alarm is active."""

    _attr_translation_key = "flow_alarm"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, manager) -> None:
        super().__init__(manager, "flow_alarm")

    @property
    def is_on(self) -> bool:
        return bool(self.manager.flow.alarms)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zones = self.manager.zones
        return {
            "alarms": [
                {**a.to_dict(), "names": [zones[z].name for z in a.zones if z in zones]}
                for a in self.manager.flow.alarms.values()
            ],
            "flow": self.manager.flow.last_rate,
        }
