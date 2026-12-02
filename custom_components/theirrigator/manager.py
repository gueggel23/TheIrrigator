"""Runtime glue between the pure controller and Home Assistant."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    SUN_EVENT_SUNRISE,
    SUN_EVENT_SUNSET,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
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
from homeassistant.util.unit_conversion import VolumeFlowRateConverter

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
from .core.flow import AlarmKind, FlowMonitor, FlowSettings
from .core.models import Master, Program, QueueMode, StartKind, Zone
from .core.runner import Event
from .core.season import (
    MAINS_MASTER,
    SeasonConfig,
    SourceConfig,
    parse_month_factors,
)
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

CONF_SEASON = "season"
CONF_SOURCE = "source"
CONF_FLOW = "flow"
CONF_FLOW_SENSOR = "flow_sensor"
CONF_TOLERANCE = "tolerance"
CONF_SETTLE = "settle"
CONF_LEAK_THRESHOLD = "leak_threshold"
CONF_STOP_ON_HIGH = "stop_on_high"
FLOW_INTERVAL = timedelta(seconds=15)
EVENT_FLOW_ALARM = f"{DOMAIN}_flow_alarm"
EVENT_SOURCE_CHANGED = f"{DOMAIN}_source_changed"


def _time(text: str | None) -> dt_time | None:
    if not text:
        return None
    hours, _, minutes = str(text).partition(":")
    return dt_time(int(hours), int(minutes or 0))


def build_season(options: dict[str, Any]) -> SeasonConfig:
    season = options.get(CONF_SEASON, {})
    factors = season.get("month_factors")
    if isinstance(factors, str):
        factors = parse_month_factors(factors)
    return SeasonConfig(
        month_factors=list(factors) if factors else [100] * 12,
        winter_from=season.get("winter_from") or None,
        winter_to=season.get("winter_to") or None,
        window_from=_time(season.get("window_from")),
        window_to=_time(season.get("window_to")),
    )


def build_source(options: dict[str, Any]) -> SourceConfig:
    source = options.get(CONF_SOURCE, {})
    return SourceConfig(
        enabled=bool(source.get("cistern_sensor")),
        min_level=float(source.get("min_level", 15)),
        hysteresis=float(source.get("hysteresis", 5)),
        pump_master=source.get("pump_master") or None,
        has_mains=bool(source.get("mains_valve")),
        price=float(source.get("price", 0) or 0),
    )


def build_config(
    options: dict[str, Any], latitude: float = 50.0, elevation: float = 100.0
) -> ControllerConfig:
    settings = options.get(CONF_SETTINGS, {})
    weather = options.get(CONF_WEATHER, {})
    masters = {m["id"]: Master.from_dict(m) for m in options.get(CONF_MASTERS, [])}
    if mains := options.get(CONF_SOURCE, {}).get("mains_valve"):
        masters[MAINS_MASTER] = Master(MAINS_MASTER, mains)
    return ControllerConfig(
        season=build_season(options),
        source=build_source(options),
        latitude=latitude,
        elevation=float(weather.get(CONF_ELEVATION) or elevation),
        auto_water_level=bool(weather.get(CONF_AUTO_WATER_LEVEL, False)),
        eto_baseline=float(weather.get(CONF_ETO_BASELINE, 5.0)),
        zones={z["id"]: Zone.from_dict(z) for z in options.get(CONF_ZONES, [])},
        masters=masters,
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
        flow = entry.options.get(CONF_FLOW, {})
        self.flow_conf = flow
        self.flow = FlowMonitor(
            FlowSettings(
                tolerance=float(flow.get(CONF_TOLERANCE, 30)) / 100,
                settle=int(flow.get(CONF_SETTLE, 60)),
                leak_threshold=float(flow.get(CONF_LEAK_THRESHOLD, 0.5)),
            )
        )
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
            self.flow.restore(data.get("flow"))
        self.controller.flow_lookup = self.flow.learned
        self._update_source(now)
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
        if self.flow_conf.get(CONF_FLOW_SENSOR):
            self._unsubs.append(
                async_track_time_interval(self.hass, self._flow_sample, FLOW_INTERVAL)
            )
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
        return {
            **self.controller.to_dict(),
            "weather_today": self.weather.to_dict(),
            "flow": self.flow.to_dict(),
        }

    # ---- flow --------------------------------------------------------------

    def flow_rate(self) -> float | None:
        """Measured flow in L/min, or None when the sensor has no value."""
        entity_id = self.flow_conf.get(CONF_FLOW_SENSOR)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None:
            return None
        try:
            value = float(state.state)
        except ValueError:
            return None
        unit = (
            state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) or UnitOfVolumeFlowRate.LITERS_PER_MINUTE
        )
        try:
            return VolumeFlowRateConverter.convert(
                value, unit, UnitOfVolumeFlowRate.LITERS_PER_MINUTE
            )
        except HomeAssistantError:
            return value

    async def _flow_sample(self, _now: datetime) -> None:
        now = dt_util.utcnow()
        before = set(self.flow.alarms)
        raised = self.flow.step(now, self.flow_rate(), self.controller.runner.open_zones())
        for alarm in raised:
            names = [self.zones[z].name for z in alarm.zones if z in self.zones]
            self.hass.bus.async_fire(EVENT_FLOW_ALARM, {**alarm.to_dict(), "names": names})
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"flow_{alarm.kind.value}",
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key=f"flow_{alarm.kind.value}",
                translation_placeholders={
                    "zones": ", ".join(names) or "-",
                    "measured": f"{alarm.measured:.1f}",
                    "expected": f"{alarm.expected:.1f}" if alarm.expected is not None else "-",
                },
            )
            if alarm.kind is AlarmKind.HIGH and self.flow_conf.get(CONF_STOP_ON_HIGH, True):
                _LOGGER.error("High flow on %s, stopping", names)
                for zone_id in alarm.zones:
                    self.controller.runner.stop(now, zone_id=zone_id)
        for kind in before - set(self.flow.alarms):
            ir.async_delete_issue(self.hass, DOMAIN, f"flow_{kind.value}")
        await self.async_update()

    async def async_flow_reset(self, zone_ids: list[str] | None, alarms_only: bool) -> None:
        for kind in list(self.flow.alarms):
            ir.async_delete_issue(self.hass, DOMAIN, f"flow_{kind.value}")
        self.flow.clear()
        if not alarms_only:
            for zone_id in zone_ids or [None]:
                self.flow.forget(zone_id)
        await self.async_update()

    async def _sample(self, _now: datetime) -> None:
        self.weather.sample(dt_util.utcnow())
        await self.async_update()

    def _update_source(self, now: datetime) -> None:
        entity_id = self.entry.options.get(CONF_SOURCE, {}).get("cistern_sensor")
        state = self.hass.states.get(entity_id) if entity_id else None
        try:
            level = float(state.state) if state else None
        except ValueError:
            level = None
        before = self.controller.source
        self.controller.update_source(now, level)
        if self.controller.source is not before:
            self.hass.bus.async_fire(
                EVENT_SOURCE_CHANGED,
                {"source": self.controller.source.value, "previous": before.value, "level": level},
            )

    async def _minute(self, _now: datetime) -> None:
        # Use the same clock as async_update; the callback time may be slightly late.
        await self.weather.async_refresh(dt_util.utcnow())
        self._update_source(dt_util.utcnow())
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

    async def async_update(self, command: Callable[[datetime], list[Event]] | None = None) -> None:
        # Output commands are spaced out, so updates must not interleave.
        async with self._update_lock:
            await self._async_update(command)

    async def _async_update(self, command: Callable[[datetime], list[Event]] | None = None) -> None:
        now = dt_util.utcnow()
        events = self.controller.advance(now)
        if command is not None:
            # Run after advance so the command sees an up-to-date queue.
            events += command(now)
            events += self.controller.advance(now)
        for event in events:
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
        open_masters = self.controller.open_masters(now)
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
        await self.async_update(lambda now: self.controller.runner.pause(now, seconds))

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

    async def async_grow_in(self, zone_ids: list[str], days: int) -> None:
        today = dt_util.now().date()
        for zone_id in zone_ids:
            self.controller.start_grow_in(zone_id, today, days)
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
