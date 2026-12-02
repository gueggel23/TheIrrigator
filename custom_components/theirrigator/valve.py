"""One valve entity per zone."""

from __future__ import annotations

from typing import Any

from homeassistant.components.valve import ValveDeviceClass, ValveEntity, ValveEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SprinklerConfigEntry
from .core.models import QueueMode
from .core.runner import ItemState
from .entity import SprinklerEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: SprinklerConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    manager = entry.runtime_data
    add(ZoneValve(manager, zone_id) for zone_id in manager.zones)


class ZoneValve(SprinklerEntity, ValveEntity):
    """Opening runs the zone for its default time; closing stops it."""

    _attr_device_class = ValveDeviceClass.WATER
    _attr_supported_features = ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE
    _attr_reports_position = False

    def __init__(self, manager, zone_id: str) -> None:
        super().__init__(manager, f"zone_{zone_id}")
        self.zone_id = zone_id
        self._attr_name = manager.zones[zone_id].name

    @property
    def is_closed(self) -> bool:
        return self.zone_id not in self.manager.controller.runner.open_zones()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        runner = self.manager.controller.runner
        zone = self.manager.zones[self.zone_id]
        item = runner.item_for(self.zone_id)
        attrs: dict[str, Any] = {
            "zone_id": self.zone_id,
            "output": zone.entity_id,
            "group": zone.group,
            "default_duration": zone.duration,
            "enabled": zone.enabled,
            "remaining": runner.remaining(self.zone_id, dt_util.utcnow()),
            # Time still owed to a run a pause interrupted; it resumes after the pause.
            "paused_remaining": runner.interrupted(self.zone_id),
            "deficit": round(self.manager.controller.deficits.get(self.zone_id, 0.0), 1),
            "expected_flow": self.manager.flow.learned.get(self.zone_id),
            "grow_in_until": self.manager.controller.grow_in.get(self.zone_id),
        }
        if item:
            attrs["program_id"] = item.program_id
            attrs["queued" if item.state is ItemState.PENDING else "started"] = item.start
            attrs["ends"] = item.end
            if item.state is ItemState.RUNNING and item.end:
                # Absolute end time so the card can count down on its own;
                # "remaining" is only correct at the moment the state is written.
                attrs["ends_at"] = item.end.isoformat()
        return attrs

    async def async_open_valve(self) -> None:
        await self.manager.async_run_zones({self.zone_id: 0}, QueueMode.FRONT)

    async def async_close_valve(self) -> None:
        await self.manager.async_stop_runs([self.zone_id])
