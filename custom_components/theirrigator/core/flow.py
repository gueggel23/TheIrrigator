"""Flow monitoring: learn each zone's normal flow, detect leaks and faults, meter volume.

Fed with the measured flow rate (L/min) at a steady interval. Pure logic, no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class AlarmKind(StrEnum):
    HIGH = "high_flow"  # much more than expected: burst pipe or broken head
    LOW = "low_flow"  # much less than expected: valve not opening, clogged filter
    LEAK = "leak"  # water flows while every zone is closed


@dataclass(slots=True)
class Alarm:
    kind: AlarmKind
    zones: list[str]
    measured: float
    expected: float | None
    since: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "zones": list(self.zones),
            "measured": round(self.measured, 2),
            "expected": round(self.expected, 2) if self.expected is not None else None,
            "since": self.since.isoformat(),
        }


@dataclass
class FlowSettings:
    tolerance: float = 0.3  # ±30 % around the learned flow
    settle: int = 60  # seconds after a zone opens before it is judged
    leak_threshold: float = 0.5  # L/min with all zones closed
    debounce: int = 3  # consecutive samples before an alarm is raised or cleared
    learn_alpha: float = 0.3  # weight of a new run in the learned value


@dataclass
class _Run:
    start: datetime
    total: float = 0.0
    samples: int = 0
    clean: bool = True  # only this zone was open during the steady phase


@dataclass
class FlowMonitor:
    settings: FlowSettings = field(default_factory=FlowSettings)
    learned: dict[str, float] = field(default_factory=dict)  # zone -> L/min
    learn_count: dict[str, int] = field(default_factory=dict)
    volume: dict[str, float] = field(default_factory=dict)  # zone -> litres, ever increasing
    total_volume: float = 0.0  # litres, all water through the meter
    alarms: dict[AlarmKind, Alarm] = field(default_factory=dict)
    last_rate: float | None = None
    _runs: dict[str, _Run] = field(default_factory=dict)
    _last_time: datetime | None = None
    _closed_since: datetime | None = None
    _streak: dict[AlarmKind, int] = field(default_factory=dict)
    _clear: dict[AlarmKind, int] = field(default_factory=dict)

    def expected(self, zones: set[str]) -> float | None:
        if not zones or any(z not in self.learned for z in zones):
            return None
        return sum(self.learned[z] for z in zones)

    def step(self, now: datetime, rate: float | None, open_zones: set[str]) -> list[Alarm]:
        """Feed one sample; returns alarms that were raised by this sample."""
        dt = (now - self._last_time).total_seconds() if self._last_time else 0.0
        self._last_time = now
        self._track_runs(now, open_zones)
        if rate is None:
            return []
        rate = max(0.0, rate)
        self.last_rate = rate
        self._meter(rate, dt, open_zones)

        s = self.settings
        conditions: dict[AlarmKind, tuple[bool, list[str], float | None]] = {}
        if open_zones:
            self._closed_since = None
            settled = {
                z for z in open_zones if (now - self._runs[z].start).total_seconds() >= s.settle
            }
            expected = self.expected(open_zones) if settled == open_zones else None
            self._sample_runs(rate, open_zones, settled)
            high = expected is not None and rate > expected * (1 + s.tolerance)
            low = expected is not None and rate < expected * (1 - s.tolerance)
            conditions[AlarmKind.HIGH] = (high, sorted(open_zones), expected)
            conditions[AlarmKind.LOW] = (low, sorted(open_zones), expected)
            conditions[AlarmKind.LEAK] = (False, [], None)
        else:
            if self._closed_since is None:
                self._closed_since = now
            quiet = (now - self._closed_since).total_seconds() >= s.settle
            conditions[AlarmKind.LEAK] = (quiet and rate > s.leak_threshold, [], 0.0)
            conditions[AlarmKind.HIGH] = (False, [], None)
            conditions[AlarmKind.LOW] = (False, [], None)

        raised = []
        for kind, (active, zones, expected) in conditions.items():
            if active:
                self._clear[kind] = 0
                self._streak[kind] = self._streak.get(kind, 0) + 1
                if self._streak[kind] >= s.debounce and kind not in self.alarms:
                    alarm = Alarm(kind, zones, rate, expected, now)
                    self.alarms[kind] = alarm
                    raised.append(alarm)
            else:
                self._streak[kind] = 0
                if kind in self.alarms:
                    self._clear[kind] = self._clear.get(kind, 0) + 1
                    if self._clear[kind] >= s.debounce:
                        del self.alarms[kind]
                        self._clear[kind] = 0
        return raised

    def clear(self) -> None:
        self.alarms.clear()
        self._streak.clear()
        self._clear.clear()

    def forget(self, zone_id: str | None = None) -> None:
        """Drop learned values (after changing nozzles) so they are learned again."""
        for store in (self.learned, self.learn_count):
            if zone_id is None:
                store.clear()
            else:
                store.pop(zone_id, None)

    # ---- internals -------------------------------------------------------

    def _track_runs(self, now: datetime, open_zones: set[str]) -> None:
        for zone_id in list(self._runs):
            if zone_id not in open_zones:
                self._finish(zone_id)
        for zone_id in open_zones:
            self._runs.setdefault(zone_id, _Run(now))

    def _sample_runs(self, rate: float, open_zones: set[str], settled: set[str]) -> None:
        for zone_id in settled:
            run = self._runs[zone_id]
            if len(open_zones) > 1:
                run.clean = False
            run.total += rate
            run.samples += 1

    def _finish(self, zone_id: str) -> None:
        run = self._runs.pop(zone_id)
        if not run.clean or run.samples < 3:
            return
        mean = run.total / run.samples
        if AlarmKind.HIGH in self.alarms or AlarmKind.LOW in self.alarms:
            return  # never learn a faulty run
        old = self.learned.get(zone_id)
        a = self.settings.learn_alpha
        self.learned[zone_id] = mean if old is None else old * (1 - a) + mean * a
        self.learn_count[zone_id] = self.learn_count.get(zone_id, 0) + 1

    def _meter(self, rate: float, dt: float, open_zones: set[str]) -> None:
        if dt <= 0 or dt > 600:
            return  # first sample, or a gap too long to integrate
        litres = rate * dt / 60
        self.total_volume += litres
        if not open_zones:
            return
        weights = {z: self.learned.get(z, 1.0) for z in open_zones}
        total = sum(weights.values()) or 1.0
        for zone_id, weight in weights.items():
            self.volume[zone_id] = self.volume.get(zone_id, 0.0) + litres * weight / total

    # ---- persistence -----------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "learned": dict(self.learned),
            "learn_count": dict(self.learn_count),
            "volume": dict(self.volume),
            "total_volume": self.total_volume,
            "alarms": [a.to_dict() for a in self.alarms.values()],
        }

    def restore(self, data: dict[str, Any] | None) -> None:
        data = data or {}
        self.learned = {k: float(v) for k, v in data.get("learned", {}).items()}
        self.learn_count = {k: int(v) for k, v in data.get("learn_count", {}).items()}
        self.volume = {k: float(v) for k, v in data.get("volume", {}).items()}
        self.total_volume = float(data.get("total_volume", 0.0))
        self.alarms = {}
        for a in data.get("alarms", []):
            kind = AlarmKind(a["kind"])
            self.alarms[kind] = Alarm(
                kind,
                a["zones"],
                a["measured"],
                a.get("expected"),
                datetime.fromisoformat(a["since"]),
            )
