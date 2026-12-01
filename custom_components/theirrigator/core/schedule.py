"""Calendar logic: on which days and at which times a program starts."""

from __future__ import annotations

import calendar
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, tzinfo

from .models import Program, ScheduleType, StartKind

# Returns the sun event (sunrise/sunset) for a day, or None in polar regions.
SunProvider = Callable[[date, StartKind], datetime | None]


def _mmdd(day: date) -> str:
    return f"{day.month:02d}-{day.day:02d}"


def in_date_range(program: Program, day: date) -> bool:
    """Check the optional MM-DD range; a range may wrap over the new year."""
    if not program.date_from or not program.date_to:
        return True
    cur, lo, hi = _mmdd(day), program.date_from, program.date_to
    if lo <= hi:
        return lo <= cur <= hi
    return cur >= lo or cur <= hi


def runs_on(program: Program, day: date) -> bool:
    """Whether the program is scheduled on this day (ignores enabled flag)."""
    if not in_date_range(program, day):
        return False
    match program.schedule:
        case ScheduleType.WEEKLY:
            return day.weekday() in program.weekdays
        case ScheduleType.INTERVAL:
            anchor = program.anchor or date(2000, 1, 1)
            delta = (day - anchor).days
            return delta >= 0 and delta % max(1, program.interval_days) == 0
        case ScheduleType.ODD:
            return day.day % 2 == 1 and day.day != 31 and not (day.month == 2 and day.day == 29)
        case ScheduleType.EVEN:
            return day.day % 2 == 0
        case ScheduleType.MONTHDAY:
            last = calendar.monthrange(day.year, day.month)[1]
            target = last if program.monthday <= 0 else min(program.monthday, last)
            return day.day == target
        case ScheduleType.SINGLE:
            return program.anchor == day
    return False


def starts_on(program: Program, day: date, tz: tzinfo, sun: SunProvider) -> list[datetime]:
    """All start datetimes of a program on a day, including repeats, sorted."""
    if not runs_on(program, day):
        return []
    result: list[datetime] = []
    for start in program.start_times:
        if start.kind is StartKind.FIXED:
            base = datetime.combine(day, time(start.minutes // 60, start.minutes % 60), tz)
        else:
            event = sun(day, start.kind)
            if event is None:
                continue
            base = event.astimezone(tz).replace(second=0, microsecond=0) + timedelta(
                minutes=start.minutes
            )
        result.append(base)
        for i in range(1, program.repeat_count + 1):
            if program.repeat_interval <= 0:
                break
            result.append(base + timedelta(minutes=i * program.repeat_interval))
    return sorted(set(result))


def next_start(
    program: Program, after: datetime, tz: tzinfo, sun: SunProvider, horizon_days: int = 370
) -> datetime | None:
    """First start strictly after `after`, searching up to horizon_days ahead."""
    day = after.astimezone(tz).date()
    # Start one day earlier: repeats and sun offsets can cross midnight.
    candidates: list[datetime] = []
    for offset in range(-1, horizon_days):
        candidates.extend(
            s for s in starts_on(program, day + timedelta(days=offset), tz, sun) if s > after
        )
        if candidates and offset >= 0:
            return min(candidates)
    return None
