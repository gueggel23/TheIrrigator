from datetime import UTC, date, datetime, time, timedelta

import pytest
from sprinkler_engine.controller import Controller, ControllerConfig
from sprinkler_engine.models import Master, Program, ProgramMode, StartKind, StartTime, Zone
from sprinkler_engine.season import (
    MAINS_MASTER,
    SeasonConfig,
    Source,
    SourceConfig,
    in_window,
    next_source,
    parse_mmdd,
    parse_month_factors,
)

TZ = UTC
T0 = datetime(2026, 7, 6, 5, 59, tzinfo=TZ)  # Monday


def sun(day, kind):
    return datetime(day.year, day.month, day.day, 7 if kind is StartKind.SUNRISE else 19, tzinfo=TZ)


def make(**cfg):
    zones = {
        "a": Zone(
            "a",
            "Rasen",
            "switch.a",
            duration=600,
            masters=["pump"],
            nominal_flow=12,
            capacity=20,
            threshold=50,
            rate=15,
            efficiency=0.8,
        ),
        "b": Zone("b", "Beet", "switch.b", duration=600, masters=["pump"]),
    }
    masters = {
        "pump": Master("pump", "switch.pump"),
        MAINS_MASTER: Master(MAINS_MASTER, "switch.mains"),
    }
    programs = {
        "p": Program("p", "Morgens", start_times=[StartTime.parse("06:00")], zones={"a": 0}),
        "bal": Program(
            "bal",
            "Bilanz",
            mode=ProgramMode.BALANCE,
            start_times=[StartTime.parse("07:00")],
            zones={"a": 0},
        ),
    }
    return Controller(
        ControllerConfig(zones=zones, masters=masters, programs=programs, **cfg), TZ, sun
    )


def test_parsers():
    assert parse_month_factors("3:50, 4:80; 11:0")[2:4] == [50, 80]
    assert parse_month_factors("")[0] == 100
    with pytest.raises(ValueError):
        parse_month_factors("13:50")
    assert parse_mmdd("4-1") == "04-01"
    assert in_window(time(22), time(18), time(10)) and not in_window(time(12), time(18), time(10))


def test_source_switching_with_hysteresis():
    cfg = SourceConfig(enabled=True, min_level=15, hysteresis=5, has_mains=True)
    s = next_source(Source.CISTERN, 14, cfg)
    assert s is Source.MAINS
    assert next_source(s, 18, cfg) is Source.MAINS  # not yet past 20
    assert next_source(s, 20, cfg) is Source.CISTERN
    assert next_source(Source.CISTERN, 10, SourceConfig(enabled=True)) is Source.EMPTY
    assert next_source(Source.CISTERN, 10, SourceConfig()) is Source.NONE


def test_pump_swapped_for_mains_and_dry_cistern_stops():
    c = make(source=SourceConfig(enabled=True, min_level=15, pump_master="pump", has_mains=True))
    c.run_zones({"a": 600}, T0)
    c.advance(T0)
    assert c.open_masters(T0) == {"pump"}
    c.update_source(T0, 10)
    assert c.source is Source.MAINS and c.open_masters(T0) == {MAINS_MASTER}
    # no mains fallback: dry cistern stops everything and blocks schedules
    c2 = make(source=SourceConfig(enabled=True, min_level=15, pump_master="pump"))
    c2.run_zones({"a": 600}, T0)
    c2.advance(T0)
    c2.update_source(T0, 5)
    c2.advance(T0)
    assert c2.runner.open_zones() == set() and "Zisterne leer" in c2.block_reasons(T0)


def test_usage_and_cost_by_source():
    c = make(
        source=SourceConfig(
            enabled=True, min_level=15, pump_master="pump", has_mains=True, price=4.0
        )
    )
    c.update_source(T0, 50)
    c.run_zones({"a": 300}, T0)
    c.advance(T0)
    c.advance(T0 + timedelta(seconds=300))  # 5 min x 12 L/min = 60 L from the cistern
    c.update_source(T0, 10)
    c.flow_lookup = {"a": 20.0}  # learned flow wins over nominal
    c.run_zones({"a": 300}, T0 + timedelta(seconds=300))
    c.advance(T0 + timedelta(seconds=300))
    c.advance(T0 + timedelta(seconds=600))
    assert c.usage == {
        "total": pytest.approx(160),
        "cistern": pytest.approx(60),
        "mains": pytest.approx(100),
    }
    assert c.water_cost() == 0.4


def test_month_factor_winter_and_window():
    factors = [100] * 12
    factors[6] = 50  # July
    c = make(
        season=SeasonConfig(
            month_factors=factors,
            winter_from="11-01",
            winter_to="03-15",
            window_from=time(18),
            window_to=time(10),
        )
    )
    c.check_schedules(T0)
    assert c.check_schedules(T0 + timedelta(minutes=1)) == ["p"]
    assert c.runner.active[0].duration == 300
    assert not c.winter(T0) and c.winter(datetime(2026, 12, 1, tzinfo=TZ))
    c.winter_manual = True
    assert "Winterbetrieb" in c.block_reasons(T0)
    c.winter_manual = False
    # 12:00 lies outside the 18:00-10:00 window
    c.config.programs["p"].start_times = [StartTime.parse("12:00")]
    noon = datetime(2026, 7, 6, 11, 59, tzinfo=TZ)
    c.check_schedules(noon)
    assert c.check_schedules(noon + timedelta(minutes=1)) == []


def test_grow_in_waters_little_and_often():
    c = make()
    c.advance(T0)
    c.start_grow_in("a", T0.date(), 14)
    assert c.capacity(c.config.zones["a"]) == 10
    c.set_deficit("a", 3.0)  # 30 % of grow-in capacity, above the 20 % trigger
    assert c.zone_needs_water(c.config.zones["a"])
    assert c.run_program("bal", T0, scheduled=True) == 1
    c.set_deficit("a", 15)
    assert c.deficits["a"] == 10  # capped at grow-in capacity
    c.advance(datetime(2026, 7, 20, tzinfo=TZ))
    assert not c.growing_in(c.config.zones["a"]) and "a" not in c.grow_in
    saved = make()
    c.start_grow_in("b", date(2026, 7, 20), 5)
    saved.restore(c.to_dict(), datetime(2026, 7, 20, tzinfo=TZ))
    assert saved.grow_in == {"b": date(2026, 7, 24)}
