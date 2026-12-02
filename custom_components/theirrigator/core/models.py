"""Data models for zones, masters and programs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any

PARALLEL_GROUP = "P"


class ScheduleType(StrEnum):
    """How a program picks its days."""

    WEEKLY = "weekly"
    INTERVAL = "interval"
    ODD = "odd"
    EVEN = "even"
    MONTHDAY = "monthday"
    SINGLE = "single"


class StartKind(StrEnum):
    """Anchor for a start time."""

    FIXED = "fixed"
    SUNRISE = "sunrise"
    SUNSET = "sunset"


class ProgramMode(StrEnum):
    """How a program sizes its run times."""

    FIXED = "fixed"  # configured minutes x water level (OpenSprinkler behaviour)
    BALANCE = "balance"  # refill each zone's soil water deficit, skip zones that are wet


# Defaults per planting: crop factor, root zone storage (mm), precipitation rate (mm/h).
PLANT_PRESETS: dict[str, dict[str, float]] = {
    "lawn": {"kc": 0.8, "capacity": 20.0, "rate": 15.0},
    "beds": {"kc": 0.6, "capacity": 30.0, "rate": 10.0},
    "shrubs": {"kc": 0.5, "capacity": 40.0, "rate": 10.0},
    "vegetables": {"kc": 0.9, "capacity": 25.0, "rate": 10.0},
    "drip": {"kc": 0.6, "capacity": 30.0, "rate": 4.0},
}


class QueueMode(StrEnum):
    """Where new runs go in the queue."""

    APPEND = "append"
    FRONT = "front"
    REPLACE = "replace"


@dataclass(slots=True)
class StartTime:
    """A start time: a clock time in minutes after midnight, or a sun event plus offset."""

    kind: StartKind = StartKind.FIXED
    minutes: int = 360  # FIXED: minutes after midnight; SUN: offset in minutes

    @classmethod
    def parse(cls, text: str) -> StartTime:
        """Parse '06:30', 'sunrise', 'sunrise-30' or 'sunset+15'."""
        raw = text.strip().lower().replace(" ", "")
        for kind in (StartKind.SUNRISE, StartKind.SUNSET):
            if raw.startswith(kind.value):
                rest = raw[len(kind.value) :]
                return cls(kind, int(rest) if rest else 0)
        hours, _, minutes = raw.partition(":")
        h, m = int(hours), int(minutes or 0)
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError(f"invalid time: {text}")
        return cls(StartKind.FIXED, h * 60 + m)

    def __str__(self) -> str:
        if self.kind is StartKind.FIXED:
            return f"{self.minutes // 60:02d}:{self.minutes % 60:02d}"
        if self.minutes == 0:
            return self.kind.value
        return f"{self.kind.value}{self.minutes:+d}"


@dataclass(slots=True)
class Zone:
    """One irrigation zone (OpenSprinkler: station)."""

    id: str
    name: str
    entity_id: str
    duration: int = 600  # default run time in seconds
    group: str = "A"
    enabled: bool = True
    ignore_rain: bool = False
    masters: list[str] = field(default_factory=list)
    # Water balance (milestone 2)
    kc: float = 0.8  # crop coefficient
    sun_factor: float = 1.0  # 0.5 shade ... 1.2 full sun and reflected heat
    rate: float = 15.0  # precipitation rate in mm/h
    efficiency: float = 0.8  # share of applied water that reaches the roots
    capacity: float = 20.0  # plant-available water in the root zone, mm
    threshold: int = 50  # water when the deficit reaches this % of capacity
    max_duration: int = 3600  # cap for one balance run, seconds
    moisture_entity: str | None = None
    moisture_target: float | None = None  # skip the zone at or above this %
    nominal_flow: float | None = None  # L/min, used for usage when nothing was learned

    def seconds_for_mm(self, mm: float) -> int:
        """Run time that delivers `mm` to the root zone."""
        if mm <= 0 or self.rate <= 0 or self.efficiency <= 0:
            return 0
        return min(self.max_duration, round(mm / (self.rate * self.efficiency) * 3600))

    def mm_for_seconds(self, seconds: float) -> float:
        return max(0.0, seconds) / 3600 * self.rate * self.efficiency

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "entity_id": self.entity_id,
            "duration": self.duration,
            "group": self.group,
            "enabled": self.enabled,
            "ignore_rain": self.ignore_rain,
            "masters": list(self.masters),
            "kc": self.kc,
            "sun_factor": self.sun_factor,
            "rate": self.rate,
            "efficiency": self.efficiency,
            "capacity": self.capacity,
            "threshold": self.threshold,
            "max_duration": self.max_duration,
            "moisture_entity": self.moisture_entity,
            "moisture_target": self.moisture_target,
            "nominal_flow": self.nominal_flow,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Zone:
        return cls(
            id=data["id"],
            name=data["name"],
            entity_id=data["entity_id"],
            duration=int(data.get("duration", 600)),
            group=str(data.get("group", "A")) or "A",
            enabled=bool(data.get("enabled", True)),
            ignore_rain=bool(data.get("ignore_rain", False)),
            masters=list(data.get("masters", [])),
            kc=float(data.get("kc", 0.8)),
            sun_factor=float(data.get("sun_factor", 1.0)),
            rate=float(data.get("rate", 15.0)),
            efficiency=float(data.get("efficiency", 0.8)),
            capacity=float(data.get("capacity", 20.0)),
            threshold=int(data.get("threshold", 50)),
            max_duration=int(data.get("max_duration", 3600)),
            moisture_entity=data.get("moisture_entity") or None,
            moisture_target=(
                float(data["moisture_target"]) if data.get("moisture_target") is not None else None
            ),
            nominal_flow=(
                float(data["nominal_flow"]) if data.get("nominal_flow") is not None else None
            ),
        )


@dataclass(slots=True)
class Master:
    """A master valve or pump that runs while any of its zones runs."""

    id: str
    entity_id: str
    on_offset: int = 0  # seconds relative to zone start, negative = earlier
    off_offset: int = 0  # seconds relative to zone end, positive = later

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "entity_id": self.entity_id,
            "on_offset": self.on_offset,
            "off_offset": self.off_offset,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Master:
        return cls(
            id=data["id"],
            entity_id=data["entity_id"],
            on_offset=int(data.get("on_offset", 0)),
            off_offset=int(data.get("off_offset", 0)),
        )


@dataclass(slots=True)
class Program:
    """A watering program."""

    id: str
    name: str
    enabled: bool = True
    schedule: ScheduleType = ScheduleType.WEEKLY
    weekdays: list[int] = field(default_factory=lambda: list(range(7)))  # 0 = Monday
    interval_days: int = 1
    anchor: date | None = None  # INTERVAL: first day; SINGLE: the day
    monthday: int = 1  # 0 = last day of month
    start_times: list[StartTime] = field(default_factory=lambda: [StartTime()])
    zones: dict[str, int] = field(default_factory=dict)  # zone id -> seconds (0 = zone default)
    use_weather: bool = True
    mode: ProgramMode = ProgramMode.FIXED
    repeat_count: int = 0
    repeat_interval: int = 0  # minutes between repeats
    date_from: str | None = None  # "MM-DD"
    date_to: str | None = None  # "MM-DD", may wrap over new year

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "enabled": self.enabled,
            "schedule": self.schedule.value,
            "weekdays": list(self.weekdays),
            "interval_days": self.interval_days,
            "anchor": self.anchor.isoformat() if self.anchor else None,
            "monthday": self.monthday,
            "start_times": [str(s) for s in self.start_times],
            "zones": dict(self.zones),
            "use_weather": self.use_weather,
            "mode": self.mode.value,
            "repeat_count": self.repeat_count,
            "repeat_interval": self.repeat_interval,
            "date_from": self.date_from,
            "date_to": self.date_to,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Program:
        anchor = data.get("anchor")
        return cls(
            id=data["id"],
            name=data["name"],
            enabled=bool(data.get("enabled", True)),
            schedule=ScheduleType(data.get("schedule", ScheduleType.WEEKLY)),
            weekdays=[int(d) for d in data.get("weekdays", range(7))],
            interval_days=max(1, int(data.get("interval_days", 1))),
            anchor=date.fromisoformat(anchor) if anchor else None,
            monthday=int(data.get("monthday", 1)),
            start_times=[StartTime.parse(s) for s in data.get("start_times", ["06:00"])],
            zones={str(k): int(v) for k, v in dict(data.get("zones", {})).items()},
            use_weather=bool(data.get("use_weather", True)),
            mode=ProgramMode(data.get("mode", ProgramMode.FIXED)),
            repeat_count=int(data.get("repeat_count", 0)),
            repeat_interval=int(data.get("repeat_interval", 0)),
            date_from=data.get("date_from") or None,
            date_to=data.get("date_to") or None,
        )
