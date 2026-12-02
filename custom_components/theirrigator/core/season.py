"""Seasons, water sources and watering windows."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from enum import StrEnum


class Source(StrEnum):
    NONE = "none"  # no cistern configured: plain mains or well
    CISTERN = "cistern"
    MAINS = "mains"  # cistern too low, switched over to mains water
    EMPTY = "empty"  # cistern too low and no mains fallback


MAINS_MASTER = "mains"
GROW_IN_CAPACITY = 0.5  # young roots reach half the depth
GROW_IN_THRESHOLD = 20  # water little and often


@dataclass
class SeasonConfig:
    month_factors: list[int] = field(default_factory=lambda: [100] * 12)
    winter_from: str | None = None  # "MM-DD"
    winter_to: str | None = None
    window_from: time | None = None  # scheduled starts only inside this window
    window_to: time | None = None


@dataclass
class SourceConfig:
    enabled: bool = False  # a cistern level sensor is configured
    min_level: float = 15.0
    hysteresis: float = 5.0
    pump_master: str | None = None  # master id of the cistern pump
    has_mains: bool = False  # a mains switch-over valve exists
    price: float = 0.0  # per m³ of mains water


def parse_mmdd(text: str | None) -> str | None:
    if not text:
        return None
    month, _, day = text.strip().partition("-")
    m, d = int(month), int(day)
    if not (1 <= m <= 12 and 1 <= d <= 31):
        raise ValueError(text)
    return f"{m:02d}-{d:02d}"


def parse_month_factors(text: str) -> list[int]:
    """'3:50, 4:80, 11:0' -> 12 percentages, unspecified months stay 100."""
    factors = [100] * 12
    for part in filter(None, (p.strip() for p in (text or "").replace(";", ",").split(","))):
        month, _, value = part.partition(":")
        m, v = int(month), int(value)
        if not (1 <= m <= 12 and 0 <= v <= 300):
            raise ValueError(part)
        factors[m - 1] = v
    return factors


def format_month_factors(factors: list[int]) -> str:
    return ", ".join(f"{m}:{v}" for m, v in enumerate(factors, 1) if v != 100)


def in_mmdd_range(day: date, start: str | None, end: str | None) -> bool:
    if not start or not end:
        return False
    cur = f"{day.month:02d}-{day.day:02d}"
    return start <= cur <= end if start <= end else cur >= start or cur <= end


def in_window(moment: time, start: time | None, end: time | None) -> bool:
    if start is None or end is None or start == end:
        return True
    return start <= moment < end if start < end else moment >= start or moment < end


def next_source(current: Source, level: float | None, cfg: SourceConfig) -> Source:
    """Cistern -> mains/empty below the minimum, back once refilled past the hysteresis."""
    if not cfg.enabled:
        return Source.NONE
    if level is None:
        return current if current is not Source.NONE else Source.CISTERN
    low = Source.MAINS if cfg.has_mains else Source.EMPTY
    if current in (Source.CISTERN, Source.NONE):
        return low if level < cfg.min_level else Source.CISTERN
    return Source.CISTERN if level >= cfg.min_level + cfg.hysteresis else low


def is_winter(day: date, cfg: SeasonConfig, manual: bool) -> bool:
    return manual or in_mmdd_range(day, cfg.winter_from, cfg.winter_to)


def window_ok(moment: datetime, cfg: SeasonConfig) -> bool:
    return in_window(moment.time(), cfg.window_from, cfg.window_to)
