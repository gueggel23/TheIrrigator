"""Runtime glue between the pure controller and Home Assistant."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import SUN_EVENT_SUNRISE, SUN_EVENT_SUNSET
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.sun import get_astral_event_date
from homeassistant.util import dt as dt_util

from .const import (
    CONF_COMMAND_SPACING,
    CONF_CONFIRM_TIMEOUT,
    CONF_GROUP_LIMITS,
    CONF_MASTERS,
    CONF_MAX_PARALLEL,
    CONF_PROGRAMS,
    CONF_SETTINGS,
    CONF_STATION_DELAY,
    CONF_ZONES,
    DEFAULT_COMMAND_SPACING,
    DEFAULT_CONFIRM_TIMEOUT,
    DOMAIN,
    EVENT_OUTPUT_ERROR,
    EVENT_PROGRAM_STARTED,
    EVENT_ZONE_FINISHED,
    EVENT_ZONE_STARTED,
    SIGNAL_UPDATE,
    STORAGE_VERSION,
)
from .core.controller import Controller, ControllerConfig
from .core.models import Master, Program, QueueMode, StartKind, Zone
from .driver import EntityDriver
from .weather import (
    CONF_AUTO_WATER_LEVEL,
    CONF_ELEVATION,
    CONF_ETO_BASELINE,
    CONF_WEATHER,
    SAMPLE_INTERVAL,
    WeatherCollector,
)

_LOGGER = logging.getLogger(__name__)


def build_config(
    options: dict[str, Any], latitude: float = 50.0, elevation: float = 100.0
) -> ControllerConfig:
    settings = options.get(CONF_SETTINGS, {})
    weather = options.get(CONF_WEATHER, {})
    return ControllerConfig(
        latitude=latitude,
        elevation=float(weather.get(CONF_ELEVATION) or elevation),
        auto_water_level=bool(weather.get(CONF_AUTO_WATER_LEVEL, False)),
        eto_baseline=float(weather.get(CONF_ETO_BASELINE, 5.0)),
        zones={z["id"]: Zone.from_dict(z) for z in options.get(CONF_ZONES, [])},
        masters={m["id"]: Master.from_dict(m) for m in options.get(CONF_MASTERS, [])},
        programs={p["id"]: Program.from_dict(p) for p in options.get(CONF_PROGRAMS, [])},
        group_limits={str(k): int(v) for k, v in settings.get(CONF_GROUP_LIMITS, {}).items()},
        max_parallel=int(settings.get(CONF_MAX_PARALLEL, 0)),
        station_delay=int(settings.get(CONF_STATION_DELAY, 0)),
    )


class SprinklerManager:
    """Owns the controller, drives outputs and wakes up when something changes."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        settings = entry.options.get(CONF_SETTINGS, {})
        self.controller = Controller(
            build_config(dict(entry.options), hass.config.latitude, hass.config.elevation),
            dt_util.get_default_time_zone(),
            self._sun,
        )
        self.weather = WeatherCollector(hass, self.controller, entry.options.get(CONF_WEATHER, {}))
        self.driver = EntityDriver(
            hass,
            int(settings.get(CONF_COMMAND_SPACING, DEFAULT_COMMAND_SPACING)),
            float(settings.get(CONF_CONFIRM_TIMEOUT, DEFAULT_CONFIRM_TIMEOUT)),
            self._output_error,
        )
        self.store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self.signal = SIGNAL_UPDATE.format(entry.entry_id)
        self._applied: dict[str, bool] = {}
        self._unsubs: list[CALLBACK_TYPE] = []
        self._wakeup: CALLBACK_TYPE | None = None
        self._update_lock = asyncio.Lock()

    # ---- helpers ---------------------------------------------------------

    @property
    def zones(self) -> dict[str, Zone]:
        return self.controller.config.zones

    @property
    def programs(self) -> dict[str, Program]:
        return self.controller.config.programs

    def _sun(self, day: date, kind: StartKind) -> datetime | None:
        event = SUN_EVENT_SUNRISE if kind is StartKind.SUNRISE else SUN_EVENT_SUNSET
        return get_astral_event_date(self.hass, event, day)

    @callback
    def _output_error(self, entity_id: str, on: bool) -> None:
        self.hass.bus.async_fire(
            EVENT_OUTPUT_ERROR, {"entity_id": entity_id, "wanted": "on" if on else "off"}
        )
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"output_{entity_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="output_not_confirmed",
            translation_placeholders={"entity_id": entity_id, "wanted": "on" if on else "off"},
        )

    # ---- lifecycle -------------------------------------------------------

    async def async_start(self) -> None:
        now = dt_util.utcnow()
        if (data := await self.store.async_load()) is not None:
            self.controller.restore(data, now)
            self.weather.restore(data.get("weather_today"))
        self.controller.last_check = now
        # Assume every output may be in any state after a restart: resync all.
        self._applied = {}
        self._unsubs.append(async_track_time_change(self.hass, self._minute, second=0))
        self._unsubs.append(async_track_time_interval(self.hass, self._sample, SAMPLE_INTERVAL))
        # Close the day promptly after midnight, not only at the next sample.
        self._unsubs.append(
            async_track_time_change(self.hass, self._sample, hour=0, minute=0, second=30)
        )
        self.weather.sample(now)
        await self.async_update()

    async def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._wakeup:
            self._wakeup()
            self._wakeup = None
        await self.store.async_save(self._state_to_save())

    def _state_to_save(self) -> dict[str, Any]:
        return {**self.controller.to_dict(), "weather_today": self.weather.to_dict()}

    async def _sample(self, _now: datetime) -> None:
        self.weather.sample(dt_util.utcnow())
        await self.async_update()

    async def _minute(self, _now: datetime) -> None:
        # Use the same clock as async_update; the callback time may be slightly late.
        await self.weather.async_refresh(dt_util.utcnow())
        for program_id in self.controller.check_schedules(dt_util.utcnow()):
            self.hass.bus.async_fire(
                EVENT_PROGRAM_STARTED,
                {"program_id": program_id, "name": self.programs[program_id].name},
            )
        await self.async_update()

    async def _wake(self, _now: datetime) -> None:
        self._wakeup = None
        await self.async_update()

    # ---- core loop -------------------------------------------------------

    async def async_update(self) -> None:
        # Output commands are spaced out, so updates must not interleave.
        async with self._update_lock:
            await self._async_update()

    async def _async_update(self) -> None:
        now = dt_util.utcnow()
        for event in self.controller.advance(now):
            zone = self.zones.get(event.zone_id)
            self.hass.bus.async_fire(
                EVENT_ZONE_STARTED if event.kind == "zone_started" else EVENT_ZONE_FINISHED,
                {
                    "zone_id": event.zone_id,
                    "name": zone.name if zone else event.zone_id,
                    "program_id": event.program_id,
                },
            )
        await self._apply_outputs(now)
        self._schedule_wakeup(now)
        self.store.async_delay_save(self._state_to_save, 5)
        async_dispatcher_send(self.hass, self.signal)

    async def _apply_outputs(self, now: datetime) -> None:
        runner = self.controller.runner
        open_zones = runner.open_zones()
        open_masters = runner.open_masters(now)
        wanted: dict[str, bool] = {}
        for master in self.controller.config.masters.values():
            wanted[master.entity_id] = wanted.get(master.entity_id, False) or (
                master.id in open_masters
            )
        for zone in self.zones.values():
            wanted[zone.entity_id] = wanted.get(zone.entity_id, False) or zone.id in open_zones
        # Close first, then open: never exceed the hydraulic limit in between.
        changes = sorted(
            ((e, on) for e, on in wanted.items() if self._applied.get(e) != on),
            key=lambda c: c[1],
        )
        for entity_id, on in changes:
            if not on and self._applied.get(entity_id) is None:
                state = self.hass.states.get(entity_id)
                if state is not None and not self.driver.is_on(state.state):
                    self._applied[entity_id] = False
                    continue
            await self.driver.async_set(entity_id, on)
            self._applied[entity_id] = on

    @callback
    def _schedule_wakeup(self, now: datetime) -> None:
        if self._wakeup:
            self._wakeup()
            self._wakeup = None
        if (when := self.controller.runner.next_wakeup(now)) is not None:
            self._wakeup = async_track_point_in_utc_time(self.hass, self._wake, when)

    # ---- commands --------------------------------------------------------

    async def async_run_program(self, program_id: str, mode: QueueMode, scale: float = 1.0) -> None:
        self.controller.run_program(program_id, dt_util.utcnow(), mode, scale=scale)
        self.hass.bus.async_fire(
            EVENT_PROGRAM_STARTED,
            {"program_id": program_id, "name": self.programs[program_id].name, "manual": True},
        )
        await self.async_update()

    async def async_run_zones(self, runs: dict[str, int], mode: QueueMode) -> None:
        self.controller.run_zones(runs, dt_util.utcnow(), mode)
        await self.async_update()

    async def async_stop_runs(
        self, zone_ids: list[str] | None = None, program_id: str | None = None
    ) -> None:
        now = dt_util.utcnow()
        if not zone_ids and program_id is None:
            self.controller.runner.stop(now)
        elif zone_ids:
            for zone_id in zone_ids:
                self.controller.runner.stop(now, zone_id=zone_id, program_id=program_id)
        else:
            self.controller.runner.stop(now, program_id=program_id)
        await self.async_update()

    async def async_pause(self, seconds: int) -> None:
        self.controller.runner.pause(dt_util.utcnow(), seconds)
        await self.async_update()

    async def async_resume(self) -> None:
        self.controller.runner.resume(dt_util.utcnow())
        await self.async_update()

    async def async_set_rain_delay(self, hours: float) -> None:
        self.controller.set_rain_delay(dt_util.utcnow(), hours)
        await self.async_update()

    async def async_set_deficit(self, zone_ids: list[str], mm: float) -> None:
        for zone_id in zone_ids:
            self.controller.set_deficit(zone_id, mm)
        await self.async_update()

    async def async_set_value(self, setter: Callable[[], None]) -> None:
        """Change a setting (water level, enable flags) and persist it."""
        setter()
        await self.async_update()

    def find_program(self, key: str) -> str | None:
        if key in self.programs:
            return key
        for program in self.programs.values():
            if program.name.casefold() == key.casefold():
                return program.id
        return None

    def zone_for_entity(self, entity_id: str) -> str | None:
        for zone in self.zones.values():
            if zone.entity_id == entity_id:
                return zone.id
        return None
