"""Controller: ties zones, programs, runner and global state together."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from .models import Master, Program, ProgramMode, QueueMode, Zone
from .runner import Event, Runner, RunRequest
from .schedule import SunProvider, next_start, starts_on
from .season import (
    GROW_IN_CAPACITY,
    GROW_IN_THRESHOLD,
    MAINS_MASTER,
    SeasonConfig,
    Source,
    SourceConfig,
    is_winter,
    next_source,
    window_ok,
)
from .water import DayWeather, effective_rain, eto, water_level_from_eto

HISTORY_DAYS = 14


@dataclass
class ControllerConfig:
    zones: dict[str, Zone] = field(default_factory=dict)
    masters: dict[str, Master] = field(default_factory=dict)
    programs: dict[str, Program] = field(default_factory=dict)
    group_limits: dict[str, int] = field(default_factory=dict)
    max_parallel: int = 0
    station_delay: int = 0
    latitude: float = 50.0
    elevation: float = 100.0
    auto_water_level: bool = False  # water level follows ETo (OpenSprinkler ETo method)
    eto_baseline: float = 5.0  # mm/day that counts as 100 %
    season: SeasonConfig = field(default_factory=SeasonConfig)
    source: SourceConfig = field(default_factory=SourceConfig)


class Controller:
    """Everything OpenSprinkler's firmware decides, without any I/O."""

    def __init__(self, config: ControllerConfig, tz: tzinfo, sun: SunProvider) -> None:
        self.config = config
        self.tz = tz
        self.sun = sun
        self.enabled = True
        self.water_level = 100  # percent, applied to programs with use_weather
        self.rain_delay_until: datetime | None = None
        self.last_check: datetime | None = None
        self.deficits: dict[str, float] = {}  # mm missing in each zone's root zone
        self.moisture: dict[str, float | None] = {}  # fresh soil moisture readings, %
        self.blocked: list[str] = []  # active restriction reasons (set by the HA layer)
        self.history: list[DayWeather] = []
        self.last_eto: float | None = None
        # Milestone 4: sources, usage, seasons
        self.source = Source.NONE if not config.source.enabled else Source.CISTERN
        self.cistern_level: float | None = None
        self.usage: dict[str, float] = {"total": 0.0, "cistern": 0.0, "mains": 0.0}
        self.flow_lookup: dict[str, float] = {}  # learned L/min per zone (from flow monitor)
        self.winter_manual = False
        self.grow_in: dict[str, date] = {}  # zone -> last day of the grow-in period
        self.today: date | None = None
        self.runner = Runner(
            zones=config.zones,
            masters=config.masters,
            group_limits=config.group_limits,
            max_parallel=config.max_parallel,
            station_delay=config.station_delay,
        )

    # ---- state -----------------------------------------------------------

    def rain_delay_active(self, now: datetime) -> bool:
        return self.rain_delay_until is not None and now < self.rain_delay_until

    def set_rain_delay(self, now: datetime, hours: float) -> None:
        self.rain_delay_until = now + timedelta(hours=hours) if hours > 0 else None
        if self.rain_delay_until:
            # Like OpenSprinkler: zones that respect rain stop at once.
            for zone in self.config.zones.values():
                if not zone.ignore_rain:
                    self.runner.stop(now, zone_id=zone.id)

    # ---- running ---------------------------------------------------------

    def zone_is_wet(self, zone: Zone) -> bool:
        value = self.moisture.get(zone.id)
        return (
            zone.moisture_target is not None
            and value is not None
            and (value >= zone.moisture_target)
        )

    def growing_in(self, zone: Zone) -> bool:
        until = self.grow_in.get(zone.id)
        return until is not None and self.today is not None and self.today <= until

    def capacity(self, zone: Zone) -> float:
        return zone.capacity * (GROW_IN_CAPACITY if self.growing_in(zone) else 1.0)

    def threshold(self, zone: Zone) -> float:
        return GROW_IN_THRESHOLD if self.growing_in(zone) else zone.threshold

    def zone_needs_water(self, zone: Zone) -> bool:
        return self.deficits.get(zone.id, 0.0) >= self.capacity(zone) * self.threshold(zone) / 100

    def start_grow_in(self, zone_id: str, today: date, days: int) -> None:
        if days <= 0:
            self.grow_in.pop(zone_id, None)
        else:
            self.grow_in[zone_id] = today + timedelta(days=days - 1)

    # ---- sources and seasons ---------------------------------------------

    def update_source(self, now: datetime, level: float | None) -> None:
        """New cistern reading. Running zones stop if the cistern runs dry without mains."""
        self.cistern_level = level
        new = next_source(self.source, level, self.config.source)
        if new is Source.EMPTY and self.source is not Source.EMPTY:
            self.runner.stop(now)
        self.source = new

    def winter(self, now: datetime) -> bool:
        return is_winter(now.astimezone(self.tz).date(), self.config.season, self.winter_manual)

    def block_reasons(self, now: datetime) -> list[str]:
        """Everything that holds back scheduled runs right now."""
        reasons = list(self.blocked)
        if self.source is Source.EMPTY:
            reasons.append("Zisterne leer")
        if self.winter(now):
            reasons.append("Winterbetrieb")
        return reasons

    def open_masters(self, now: datetime) -> set[str]:
        """Masters to open; the cistern pump is swapped for the mains valve when needed."""
        masters = self.runner.open_masters(now)
        pump = self.config.source.pump_master
        if pump and pump in masters and self.source in (Source.MAINS, Source.EMPTY):
            masters.discard(pump)
            if self.source is Source.MAINS:
                masters.add(MAINS_MASTER)
        if self.source is not Source.MAINS:
            masters.discard(MAINS_MASTER)
        return masters

    def program_requests(
        self, program: Program, now: datetime, *, scheduled: bool, scale: float = 1.0
    ) -> list[RunRequest]:
        level = (self.water_level / 100) if program.use_weather else 1.0
        if program.use_weather:
            month = now.astimezone(self.tz).month
            level *= self.config.season.month_factors[month - 1] / 100
        rain = scheduled and self.rain_delay_active(now)
        requests = []
        for zone_id, seconds in program.zones.items():
            zone = self.config.zones.get(zone_id)
            if zone is None or not zone.enabled:
                continue
            if rain and not zone.ignore_rain:
                continue
            if scheduled and self.zone_is_wet(zone):
                continue
            if program.mode is ProgramMode.BALANCE:
                if scheduled and not self.zone_needs_water(zone):
                    continue
                duration = round(zone.seconds_for_mm(self.deficits.get(zone_id, 0.0)) * scale)
            else:
                duration = round((seconds or zone.duration) * level * scale)
            if duration > 0:
                requests.append(RunRequest(zone_id, duration, program.id))
        return requests

    def run_program(
        self,
        program_id: str,
        now: datetime,
        mode: QueueMode = QueueMode.APPEND,
        *,
        scheduled: bool = False,
        scale: float = 1.0,
    ) -> int:
        program = self.config.programs[program_id]
        if scheduled and not (self.enabled and program.enabled):
            return 0
        return self.runner.add(
            self.program_requests(program, now, scheduled=scheduled, scale=scale), now, mode
        )

    def run_zones(
        self, runs: dict[str, int], now: datetime, mode: QueueMode = QueueMode.APPEND
    ) -> int:
        requests = [
            RunRequest(zone_id, seconds or self.config.zones[zone_id].duration)
            for zone_id, seconds in runs.items()
            if zone_id in self.config.zones
        ]
        return self.runner.add(requests, now, mode)

    def check_schedules(self, now: datetime) -> list[str]:
        """Start every program whose start time lies in (last_check, now].

        Called once a minute; returns the ids of programs started. Starts
        missed while Home Assistant was down are not replayed (window <= 10 min).
        """
        if self.block_reasons(now) or not window_ok(now.astimezone(self.tz), self.config.season):
            self.last_check = now
            return []
        since = self.last_check or now - timedelta(minutes=1)
        since = max(since, now - timedelta(minutes=10))
        self.last_check = now
        started = []
        for day in {since.astimezone(self.tz).date(), now.astimezone(self.tz).date()}:
            for program in self.config.programs.values():
                for start in starts_on(program, day, self.tz, self.sun):
                    if since < start <= now and self.run_program(program.id, now, scheduled=True):
                        started.append(program.id)
        return started

    def next_run(self, program_id: str, now: datetime) -> datetime | None:
        program = self.config.programs[program_id]
        if not program.enabled:
            return None
        return next_start(program, now, self.tz, self.sun)

    def advance(self, now: datetime) -> list[Event]:
        if self.rain_delay_until and now >= self.rain_delay_until:
            self.rain_delay_until = None
        self.today = now.astimezone(self.tz).date()
        for zone_id, until in list(self.grow_in.items()):
            if until < self.today:
                del self.grow_in[zone_id]
        events = self.runner.advance(now)
        self._credit_watering()
        return events

    # ---- water balance ---------------------------------------------------

    def _credit_watering(self) -> None:
        for zone_id, seconds in self.runner.watered:
            if zone := self.config.zones.get(zone_id):
                left = self.deficits.get(zone_id, 0.0) - zone.mm_for_seconds(seconds)
                self.deficits[zone_id] = max(0.0, left)
                flow = self.flow_lookup.get(zone_id) or zone.nominal_flow or 0.0
                litres = max(0.0, seconds) / 60 * flow
                self.usage["total"] += litres
                key = "mains" if self.source in (Source.MAINS, Source.NONE) else "cistern"
                self.usage[key] += litres
        self.runner.watered.clear()

    def set_deficit(self, zone_id: str, mm: float) -> None:
        zone = self.config.zones[zone_id]
        self.deficits[zone_id] = max(0.0, min(self.capacity(zone), mm))

    def water_cost(self) -> float:
        """Cost of mains water used, in the configured price per m³."""
        return round(self.usage["mains"] / 1000 * self.config.source.price, 2)

    def close_day(self, weather: DayWeather) -> float:
        """Book one finished day: evaporation out, rain in. Returns ETo in mm."""
        cfg = self.config
        value = eto(weather, cfg.latitude, cfg.elevation)
        rain = effective_rain(weather.rain)
        for zone in cfg.zones.values():
            loss = value * zone.kc * zone.sun_factor
            deficit = self.deficits.get(zone.id, 0.0) + loss - rain
            self.deficits[zone.id] = max(0.0, min(self.capacity(zone), deficit))
        self.history = [h for h in self.history if h.day != weather.day][-(HISTORY_DAYS - 1) :]
        self.history.append(weather)
        self.last_eto = value
        if cfg.auto_water_level:
            self.water_level = water_level_from_eto(value, weather.rain, cfg.eto_baseline)
        return value

    # ---- persistence -----------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "water_level": self.water_level,
            "rain_delay_until": self.rain_delay_until.isoformat()
            if self.rain_delay_until
            else None,
            "program_enabled": {p.id: p.enabled for p in self.config.programs.values()},
            "zone_enabled": {z.id: z.enabled for z in self.config.zones.values()},
            "runner": self.runner.to_dict(),
            "deficits": dict(self.deficits),
            "history": [h.to_dict() for h in self.history],
            "last_eto": self.last_eto,
            "source": self.source.value,
            "usage": dict(self.usage),
            "winter_manual": self.winter_manual,
            "grow_in": {k: v.isoformat() for k, v in self.grow_in.items()},
        }

    def restore(self, data: dict[str, Any], now: datetime) -> None:
        self.enabled = bool(data.get("enabled", True))
        self.water_level = int(data.get("water_level", 100))
        rd = data.get("rain_delay_until")
        self.rain_delay_until = datetime.fromisoformat(rd) if rd else None
        for pid, on in data.get("program_enabled", {}).items():
            if pid in self.config.programs:
                self.config.programs[pid].enabled = bool(on)
        for zid, on in data.get("zone_enabled", {}).items():
            if zid in self.config.zones:
                self.config.zones[zid].enabled = bool(on)
        self.deficits = {
            k: float(v) for k, v in data.get("deficits", {}).items() if k in self.config.zones
        }
        self.history = [DayWeather.from_dict(h) for h in data.get("history", [])]
        self.last_eto = data.get("last_eto")
        if self.config.source.enabled and data.get("source") in {s.value for s in Source}:
            self.source = Source(data["source"])
        self.usage.update({k: float(v) for k, v in data.get("usage", {}).items()})
        self.winter_manual = bool(data.get("winter_manual", False))
        self.grow_in = {
            k: date.fromisoformat(v)
            for k, v in data.get("grow_in", {}).items()
            if k in self.config.zones
        }
        self.runner.restore(data.get("runner", {}), now)
        self._credit_watering()
