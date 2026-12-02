"""Status sensors."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import UnitOfLength, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SprinklerConfigEntry
from .entity import SprinklerEntity

STATUSES = ["disabled", "paused", "watering", "rain_delay", "blocked", "idle"]


async def async_setup_entry(
    hass: HomeAssistant, entry: SprinklerConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    m = entry.runtime_data
    add(
        [
            StatusSensor(m),
            RainDelaySensor(m),
            EtoSensor(m),
            *(NextRunSensor(m, p) for p in m.programs),
            *(DeficitSensor(m, z) for z in m.zones),
        ]
    )
    add([UsageSensor(m, "total"), WaterCostSensor(m)])
    if m.controller.config.source.enabled:
        add([SourceSensor(m), UsageSensor(m, "cistern"), UsageSensor(m, "mains")])
    if m.flow_conf.get("flow_sensor"):
        add([VolumeSensor(m, None), *(VolumeSensor(m, z) for z in m.zones)])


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
        if c.block_reasons(now):
            return "blocked"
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


class EtoSensor(SprinklerEntity, SensorEntity):
    """Reference evapotranspiration of the last finished day."""

    _attr_translation_key = "eto"
    _attr_native_unit_of_measurement = UnitOfLength.MILLIMETERS
    _attr_suggested_display_precision = 1

    def __init__(self, manager) -> None:
        super().__init__(manager, "eto")

    @property
    def native_value(self) -> float | None:
        return self.manager.controller.last_eto

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        history = self.manager.controller.history
        last = history[-1] if history else None
        return {
            "day": last.day if last else None,
            "rain": last.rain if last else None,
            "tmin": last.tmin if last else None,
            "tmax": last.tmax if last else None,
            "water_level_auto": self.manager.controller.config.auto_water_level,
        }


class DeficitSensor(SprinklerEntity, SensorEntity):
    """Water missing in a zone's root zone (0 = soil full)."""

    _attr_translation_key = "deficit"
    _attr_native_unit_of_measurement = UnitOfLength.MILLIMETERS
    _attr_device_class = SensorDeviceClass.PRECIPITATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, manager, zone_id: str) -> None:
        super().__init__(manager, f"zone_{zone_id}_deficit")
        self.zone_id = zone_id
        self._attr_translation_placeholders = {"name": manager.zones[zone_id].name}

    @property
    def native_value(self) -> float:
        return round(self.manager.controller.deficits.get(self.zone_id, 0.0), 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.manager.controller
        zone = self.manager.zones[self.zone_id]
        return {
            "zone_id": self.zone_id,
            "capacity": zone.capacity,
            "trigger_at": round(zone.capacity * zone.threshold / 100, 1),
            "needs_water": c.zone_needs_water(zone),
            "balance_run_seconds": zone.seconds_for_mm(c.deficits.get(self.zone_id, 0.0)),
            "moisture": c.moisture.get(self.zone_id),
            "too_wet": c.zone_is_wet(zone),
        }


class VolumeSensor(SprinklerEntity, SensorEntity):
    """Water used by a zone (or in total), for the energy dashboard."""

    _attr_device_class = SensorDeviceClass.WATER
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_suggested_display_precision = 0

    def __init__(self, manager, zone_id: str | None) -> None:
        super().__init__(manager, f"zone_{zone_id}_volume" if zone_id else "total_volume")
        self.zone_id = zone_id
        if zone_id:
            self._attr_translation_key = "zone_volume"
            self._attr_translation_placeholders = {"name": manager.zones[zone_id].name}
        else:
            self._attr_translation_key = "total_volume"

    @property
    def native_value(self) -> float:
        flow = self.manager.flow
        value = flow.volume.get(self.zone_id, 0.0) if self.zone_id else flow.total_volume
        return round(value, 1)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.zone_id:
            return {"flow": self.manager.flow.last_rate}
        flow = self.manager.flow
        return {
            "zone_id": self.zone_id,
            "learned_flow": flow.learned.get(self.zone_id),
            "learned_runs": flow.learn_count.get(self.zone_id, 0),
        }


class SourceSensor(SprinklerEntity, SensorEntity):
    """Where the water currently comes from."""

    _attr_translation_key = "source"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["cistern", "mains", "empty", "none"]

    def __init__(self, manager) -> None:
        super().__init__(manager, "source")

    @property
    def native_value(self) -> str:
        return self.manager.controller.source.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        cfg = self.manager.controller.config.source
        return {
            "cistern_level": self.manager.controller.cistern_level,
            "min_level": cfg.min_level,
            "back_at": cfg.min_level + cfg.hysteresis,
        }


class UsageSensor(SprinklerEntity, SensorEntity):
    """Water used by watering runs (learned or nominal flow x run time)."""

    _attr_device_class = SensorDeviceClass.WATER
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_suggested_display_precision = 0

    def __init__(self, manager, key: str) -> None:
        super().__init__(manager, f"usage_{key}")
        self.key = key
        self._attr_translation_key = f"usage_{key}"

    @property
    def native_value(self) -> float:
        return round(self.manager.controller.usage.get(self.key, 0.0), 1)


class WaterCostSensor(SprinklerEntity, SensorEntity):
    """Cost of mains water used for watering."""

    _attr_translation_key = "water_cost"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(self, manager) -> None:
        super().__init__(manager, "water_cost")
        self._attr_native_unit_of_measurement = manager.hass.config.currency

    @property
    def native_value(self) -> float:
        return self.manager.controller.water_cost()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"price_per_m3": self.manager.controller.config.source.price}
