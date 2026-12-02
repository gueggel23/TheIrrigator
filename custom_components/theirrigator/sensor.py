"""Status sensors."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SprinklerConfigEntry
from .entity import SprinklerEntity

STATUSES = ["disabled", "paused", "watering", "rain_delay", "idle"]


async def async_setup_entry(
    hass: HomeAssistant, entry: SprinklerConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    add([StatusSensor(m), RainDelaySensor(m), *(NextRunSensor(m, p) for p in m.programs)])


class StatusSensor(SprinklerEntity, SensorEntity):
    _attr_translation_key = "status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUSES

    def __init__(self, manager) -> None:
        super().__init__(manager, "status")

    @property
    def native_value(self) -> str:
        c, now = self.manager.controller, dt_util.utcnow()
        if not c.enabled:
            return "disabled"
        if c.runner.is_paused(now):
            return "paused"
        if c.runner.open_zones():
            return "watering"
        if c.rain_delay_active(now):
            return "rain_delay"
        return "idle"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        runner = self.manager.controller.runner
        zones = self.manager.zones
        return {
            "open_zones": sorted(zones[z].name for z in runner.open_zones() if z in zones),
            "queued": len([i for i in runner.active if i.state.value == "pending"]),
            "paused_until": runner.paused_until,
        }


class RainDelaySensor(SprinklerEntity, SensorEntity):
    _attr_translation_key = "rain_delay"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, manager) -> None:
        super().__init__(manager, "rain_delay_until")

    @property
    def native_value(self) -> datetime | None:
        c = self.manager.controller
        return c.rain_delay_until if c.rain_delay_active(dt_util.utcnow()) else None


class NextRunSensor(SprinklerEntity, SensorEntity):
    _attr_translation_key = "next_run"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, manager, program_id: str) -> None:
        super().__init__(manager, f"program_{program_id}_next_run")
        self.program_id = program_id
        self._attr_translation_placeholders = {"name": manager.programs[program_id].name}

    @property
    def native_value(self) -> datetime | None:
        return self.manager.controller.next_run(self.program_id, dt_util.utcnow())
