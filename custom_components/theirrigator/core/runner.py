"""Run queue: decides which zones and masters are open at any moment.

The runner is a pure state machine. The caller feeds it the current time
(`advance`) and reads back which zones and masters should be open, plus the
next moment anything changes (`next_wakeup`). It never touches hardware.

Scheduling follows OpenSprinkler's model, generalised:
* zones in the same group run one after another (limit 1 by default),
  a group may allow n zones at once, group "P" has no limit;
* an optional global limit caps all zones at once (pump or pipe capacity);
* a station delay is kept between consecutive zones of a group;
* masters open `on_offset` seconds around their zones' runs.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from .models import PARALLEL_GROUP, Master, QueueMode, Zone


class ItemState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"


@dataclass(slots=True)
class QueueItem:
    uid: int
    zone_id: str
    duration: int  # seconds
    program_id: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    state: ItemState = ItemState.PENDING
    # Set when a pause interrupted this run; `duration` is then what is left.
    interrupted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": self.uid,
            "zone_id": self.zone_id,
            "duration": self.duration,
            "program_id": self.program_id,
            "start": self.start.isoformat() if self.start else None,
            "end": self.end.isoformat() if self.end else None,
            "state": self.state.value,
            "interrupted": self.interrupted,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QueueItem:
        return cls(
            uid=int(data["uid"]),
            zone_id=data["zone_id"],
            duration=int(data["duration"]),
            program_id=data.get("program_id"),
            start=datetime.fromisoformat(data["start"]) if data.get("start") else None,
            end=datetime.fromisoformat(data["end"]) if data.get("end") else None,
            state=ItemState(data.get("state", ItemState.PENDING)),
            interrupted=bool(data.get("interrupted", False)),
        )


@dataclass(slots=True)
class RunRequest:
    zone_id: str
    duration: int
    program_id: str | None = None


@dataclass(slots=True)
class Event:
    kind: str  # "zone_started" | "zone_finished"
    zone_id: str
    program_id: str | None
    time: datetime


@dataclass
class Runner:
    zones: dict[str, Zone]
    masters: dict[str, Master] = field(default_factory=dict)
    group_limits: dict[str, int] = field(default_factory=dict)
    max_parallel: int = 0  # 0 = no global limit
    station_delay: int = 0  # seconds between zones of one group
    items: list[QueueItem] = field(default_factory=list)
    paused_until: datetime | None = None
    # (zone_id, seconds) actually watered since the last drain; feeds the water balance.
    watered: list[tuple[str, float]] = field(default_factory=list)
    _uids: itertools.count = field(default_factory=lambda: itertools.count(1))

    # ---- queries -------------------------------------------------------

    @property
    def active(self) -> list[QueueItem]:
        return [i for i in self.items if i.state is not ItemState.DONE]

    def open_zones(self) -> set[str]:
        return {i.zone_id for i in self.items if i.state is ItemState.RUNNING}

    def is_paused(self, now: datetime) -> bool:
        return self.paused_until is not None and now < self.paused_until

    def remaining(self, zone_id: str, now: datetime) -> int:
        for i in self.items:
            if i.zone_id == zone_id and i.state is ItemState.RUNNING and i.end:
                return max(0, int((i.end - now).total_seconds()))
        return 0

    def interrupted(self, zone_id: str) -> int:
        """Seconds still to water for a run a pause interrupted, else 0."""
        for i in self.items:
            if i.zone_id == zone_id and i.state is ItemState.PENDING and i.interrupted:
                return i.duration
        return 0

    def item_for(self, zone_id: str) -> QueueItem | None:
        """The running item of a zone, else its next pending item."""
        running = [i for i in self.active if i.zone_id == zone_id and i.state is ItemState.RUNNING]
        if running:
            return running[0]
        pending = [i for i in self.active if i.zone_id == zone_id and i.start]
        return min(pending, key=lambda i: i.start) if pending else None

    def _master_windows(self, master: Master) -> list[tuple[datetime, datetime]]:
        windows = []
        for i in self.items:
            zone = self.zones.get(i.zone_id)
            if zone is None or master.id not in zone.masters or not i.start or not i.end:
                continue
            windows.append(
                (
                    i.start + timedelta(seconds=master.on_offset),
                    i.end + timedelta(seconds=master.off_offset),
                )
            )
        return windows

    def open_masters(self, now: datetime) -> set[str]:
        if self.is_paused(now):
            return set()
        return {
            m.id
            for m in self.masters.values()
            if any(a <= now < b for a, b in self._master_windows(m))
        }

    def next_wakeup(self, now: datetime) -> datetime | None:
        times: list[datetime] = []
        for i in self.items:
            times.extend(t for t in (i.start, i.end) if t)
        for m in self.masters.values():
            for a, b in self._master_windows(m):
                times.extend((a, b))
        if self.paused_until:
            times.append(self.paused_until)
        future = [t for t in times if t > now]
        return min(future) if future else None

    # ---- commands ------------------------------------------------------

    def add(self, requests: list[RunRequest], now: datetime, mode: QueueMode) -> int:
        """Queue runs; returns how many were added."""
        if mode is QueueMode.REPLACE:
            self.stop(now)
        new = [
            QueueItem(next(self._uids), r.zone_id, int(r.duration), r.program_id)
            for r in requests
            if r.duration > 0 and r.zone_id in self.zones and self.zones[r.zone_id].enabled
        ]
        if mode is QueueMode.FRONT:
            first_pending = next(
                (n for n, i in enumerate(self.items) if i.state is ItemState.PENDING),
                len(self.items),
            )
            self.items[first_pending:first_pending] = new
        else:
            self.items.extend(new)
        self._reschedule(now)
        return len(new)

    def stop(
        self, now: datetime, zone_id: str | None = None, program_id: str | None = None
    ) -> None:
        """Remove running and queued runs; no filter = stop everything."""

        def match(i: QueueItem) -> bool:
            if i.state is ItemState.DONE:
                return False
            if zone_id is None and program_id is None:
                return True
            return (zone_id is None or i.zone_id == zone_id) and (
                program_id is None or i.program_id == program_id
            )

        for i in self.items:
            if match(i):
                if i.state is ItemState.RUNNING and i.start:
                    self.watered.append((i.zone_id, (now - i.start).total_seconds()))
                i.state = ItemState.DONE
                i.end = now if i.start and i.start <= now else None
                if i.end is None:
                    i.start = None
        if zone_id is None and program_id is None:
            self.paused_until = None
        self._reschedule(now)

    def pause(self, now: datetime, seconds: int) -> list[Event]:
        """Close running zones and push the whole queue back by `seconds`.

        Returns a `zone_finished` event for every zone that was closed, so a
        zone's start and finish events stay paired across a pause.
        """
        events: list[Event] = []
        for i in [i for i in self.items if i.state is ItemState.RUNNING]:
            start = i.start or now
            ran = min(i.duration, max(0, int((now - start).total_seconds())))
            left = i.duration - ran
            # The part already watered stays as a finished item for history.
            done = QueueItem(
                next(self._uids), i.zone_id, ran, i.program_id, start, now, ItemState.DONE
            )
            self.items.insert(self.items.index(i), done)
            self.watered.append((i.zone_id, float(ran)))
            events.append(Event("zone_finished", i.zone_id, i.program_id, now))
            if left <= 0:
                self.items.remove(i)
                continue
            i.duration, i.state, i.start, i.end = left, ItemState.PENDING, None, None
            i.interrupted = True
        self.paused_until = now + timedelta(seconds=max(0, seconds))
        self._reschedule(now)
        return events

    def resume(self, now: datetime) -> None:
        self.paused_until = None
        self._reschedule(now)

    def advance(self, now: datetime) -> list[Event]:
        """Move the queue to `now`; returns zone start/finish events in order."""
        events: list[Event] = []
        if self.paused_until and now >= self.paused_until:
            self.paused_until = None
        for i in self.items:
            if i.state is ItemState.RUNNING and i.end and i.end <= now:
                i.state = ItemState.DONE
                if i.start:
                    self.watered.append((i.zone_id, (i.end - i.start).total_seconds()))
                events.append(Event("zone_finished", i.zone_id, i.program_id, i.end))
        if not self.is_paused(now):
            for i in self.items:
                if i.state is ItemState.PENDING and i.start and i.start <= now:
                    if i.end and i.end <= now:  # missed entirely (e.g. HA was down)
                        i.state = ItemState.DONE
                        continue
                    i.state = ItemState.RUNNING
                    i.interrupted = False
                    events.append(Event("zone_started", i.zone_id, i.program_id, i.start))
        self._purge(now)
        return events

    # ---- internals -----------------------------------------------------

    def _purge(self, now: datetime) -> None:
        keep_after = max((m.off_offset for m in self.masters.values()), default=0)
        horizon = now - timedelta(seconds=max(0, keep_after))
        self.items = [
            i
            for i in self.items
            if i.state is not ItemState.DONE or (i.end is not None and i.end > horizon)
        ]

    def _limit(self, group: str) -> int | None:
        if group == PARALLEL_GROUP:
            return None
        return max(1, self.group_limits.get(group, 1))

    def _reschedule(self, now: datetime) -> None:
        base = max(now, self.paused_until) if self.paused_until else now
        delay = timedelta(seconds=self.station_delay)
        group_slots: dict[str, list[datetime]] = {}
        global_slots = [base] * self.max_parallel if self.max_parallel > 0 else []
        zone_free: dict[str, datetime] = {}

        def take(slots: list[datetime]) -> int:
            return min(range(len(slots)), key=lambda n: slots[n])

        def slots_for(group: str) -> list[datetime] | None:
            limit = self._limit(group)
            if limit is None:
                return None
            return group_slots.setdefault(group, [base] * limit)

        for i in self.items:
            if i.state is not ItemState.RUNNING or not i.end:
                continue
            group = self.zones[i.zone_id].group if i.zone_id in self.zones else PARALLEL_GROUP
            if (slots := slots_for(group)) is not None:
                n = take(slots)
                slots[n] = max(slots[n], i.end + delay)
            if global_slots:
                n = take(global_slots)
                global_slots[n] = max(global_slots[n], i.end)
            zone_free[i.zone_id] = i.end

        for i in self.items:
            if i.state is not ItemState.PENDING:
                continue
            zone = self.zones.get(i.zone_id)
            group = zone.group if zone else PARALLEL_GROUP
            start = max(base, zone_free.get(i.zone_id, base))
            slots = slots_for(group)
            gn = take(slots) if slots else None
            if slots and gn is not None:
                start = max(start, slots[gn])
            pn = take(global_slots) if global_slots else None
            if pn is not None:
                start = max(start, global_slots[pn])
            i.start = start
            i.end = start + timedelta(seconds=i.duration)
            if slots and gn is not None:
                slots[gn] = i.end + delay
            if pn is not None:
                global_slots[pn] = i.end
            zone_free[i.zone_id] = i.end

    # ---- persistence ---------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [i.to_dict() for i in self.items],
            "paused_until": self.paused_until.isoformat() if self.paused_until else None,
        }

    def restore(self, data: dict[str, Any], now: datetime) -> None:
        """Load a saved queue. Runs that should have ended by now are dropped."""
        self.items = [QueueItem.from_dict(d) for d in data.get("items", [])]
        paused = data.get("paused_until")
        self.paused_until = datetime.fromisoformat(paused) if paused else None
        top = max((i.uid for i in self.items), default=0)
        self._uids = itertools.count(top + 1)
        self.items = [i for i in self.items if i.zone_id in self.zones]
        self.advance(now)
        self._reschedule(now)
