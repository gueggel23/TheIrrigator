"""Controller: ties zones, programs, runner and global state together."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo
from typing import Any

from .models import Master, Program, QueueMode, Zone
from .runner import Event, Runner, RunRequest
from .schedule import SunProvider, next_start, starts_on


@dataclass
class ControllerConfig:
    zones: dict[str, Zone] = field(default_factory=dict)
    masters: dict[str, Master] = field(default_factory=dict)
    programs: dict[str, Program] = field(default_factory=dict)
    group_limits: dict[str, int] = field(default_factory=dict)
    max_parallel: int = 0
    station_delay: int = 0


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

    def program_requests(
        self, program: Program, now: datetime, *, scheduled: bool, scale: float = 1.0
    ) -> list[RunRequest]:
        level = (self.water_level / 100) if program.use_weather else 1.0
        rain = scheduled and self.rain_delay_active(now)
        requests = []
        for zone_id, seconds in program.zones.items():
            zone = self.config.zones.get(zone_id)
            if zone is None or not zone.enabled:
                continue
            if rain and not zone.ignore_rain:
                continue
            base = seconds or zone.duration
            requests.append(RunRequest(zone_id, round(base * level * scale), program.id))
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
        return self.runner.advance(now)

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
        self.runner.restore(data.get("runner", {}), now)
