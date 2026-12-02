"""Calendar of planned runs (programs) and the current queue."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import SprinklerConfigEntry
from .core.models import Program, QueueMode
from .core.runner import Runner
from .core.schedule import starts_on
from .entity import SprinklerEntity

MAX_DAYS = 62
MAX_EVENTS = 500


async def async_setup_entry(
    hass: HomeAssistant, entry: SprinklerConfigEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    add([IrrigationCalendar(entry.runtime_data)])


class IrrigationCalendar(SprinklerEntity, CalendarEntity):
    _attr_translation_key = "schedule"

    def __init__(self, manager) -> None:
        super().__init__(manager, "calendar")

    # ---- building events -------------------------------------------------

    def _simulate(self, program: Program, start: datetime) -> tuple[datetime, list[str]] | None:
        c = self.manager.controller
        cfg = c.config
        runner = Runner(
            zones=cfg.zones,
            masters=cfg.masters,
            group_limits=cfg.group_limits,
            max_parallel=cfg.max_parallel,
            station_delay=cfg.station_delay,
        )
        requests = c.program_requests(program, start, scheduled=False)
        if not runner.add(requests, start, QueueMode.APPEND):
            return None
        end = max(i.end for i in runner.items if i.end)
        return end, [cfg.zones[r.zone_id].name for r in requests]

    def _program_events(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        c = self.manager.controller
        if not c.enabled:
            return []
        tz = c.tz
        events: list[CalendarEvent] = []
        first: date = start.astimezone(tz).date() - timedelta(days=1)
        last: date = min(end, start + timedelta(days=MAX_DAYS)).astimezone(tz).date()
        day = first
        while day <= last and len(events) < MAX_EVENTS:
            for program in c.config.programs.values():
                if not program.enabled:
                    continue
                for run_start in starts_on(program, day, tz, c.sun):
                    sim = self._simulate(program, run_start)
                    if sim is None:
                        continue
                    run_end, names = sim
                    if run_end <= start or run_start >= end:
                        continue
                    events.append(
                        CalendarEvent(
                            start=run_start,
                            end=run_end,
                            summary=program.name,
                            description=", ".join(names),
                            uid=f"{program.id}-{run_start.isoformat()}",
                        )
                    )
            day += timedelta(days=1)
        return events

    def _queue_events(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        runner = self.manager.controller.runner
        programs = self.manager.programs
        zones = self.manager.zones
        groups: dict[str | None, list] = {}
        for item in runner.active:
            if item.start and item.end:
                groups.setdefault(item.program_id, []).append(item)
        events = []
        for program_id, items in groups.items():
            q_start = min(i.start for i in items)
            q_end = max(i.end for i in items)
            if q_end <= start or q_start >= end:
                continue
            name = programs[program_id].name if program_id in programs else "Manuell"
            events.append(
                CalendarEvent(
                    start=q_start,
                    end=q_end,
                    summary=f"{name} (läuft)",
                    description=", ".join(
                        zones[i.zone_id].name for i in items if i.zone_id in zones
                    ),
                    uid=f"queue-{program_id}-{q_start.isoformat()}",
                )
            )
        return events

    # ---- calendar API ----------------------------------------------------

    _cache_key: tuple | None = None
    _cache_event: CalendarEvent | None = None

    @property
    def event(self) -> CalendarEvent | None:
        now = dt_util.utcnow()
        c = self.manager.controller
        key = (
            now.replace(second=0, microsecond=0),
            tuple((i.uid, i.start, i.state) for i in c.runner.active),
            c.enabled,
            c.water_level,
            tuple(p.enabled for p in c.config.programs.values()),
        )
        if key != self._cache_key:
            self._cache_key, self._cache_event = key, self._next_event(now)
        return self._cache_event

    def _next_event(self, now: datetime) -> CalendarEvent | None:
        events = self._queue_events(now, now + timedelta(days=1)) or self._program_events(
            now, now + timedelta(days=31)
        )
        upcoming = [e for e in events if e.end > now]
        return min(upcoming, key=lambda e: e.start) if upcoming else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        events = self._queue_events(start_date, end_date)
        queued = {(e.start, e.summary.removesuffix(" (läuft)")) for e in events}
        events += [
            e
            for e in self._program_events(start_date, end_date)
            if (e.start, e.summary) not in queued
        ]
        return sorted(events, key=lambda e: e.start)
