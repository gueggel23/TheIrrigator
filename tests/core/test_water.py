from datetime import UTC, date, datetime, timedelta

import pytest
from sprinkler_engine.controller import Controller, ControllerConfig
from sprinkler_engine.models import Program, ProgramMode, QueueMode, StartKind, StartTime, Zone
from sprinkler_engine.water import (
    DayWeather,
    effective_rain,
    eto,
    extraterrestrial_radiation,
    water_level_from_eto,
    wind_at_2m,
)

TZ = UTC


def test_fao56_example_18_brussels():
    # FAO-56 example 18: Brussels, 6 July, ETo = 3.9 mm/day
    w = DayWeather(
        date(2026, 7, 6),
        tmin=12.3,
        tmax=21.5,
        rh_mean=73.5,
        wind=2.078,
        wind_height=2.0,
        solar=22.07,
    )
    assert eto(w, latitude=50.8, elevation=100) == pytest.approx(3.9, abs=0.15)


def test_radiation_and_wind_conversion():
    # FAO-56 example 8: 3 September, 20°S -> Ra = 32.2 MJ/m²/day
    assert extraterrestrial_radiation(date(2026, 9, 3), -20) == pytest.approx(32.2, abs=0.2)
    # FAO-56 example 14: 3.2 m/s at 10 m -> 2.4 m/s at 2 m
    assert wind_at_2m(3.2, 10) == pytest.approx(2.4, abs=0.05)


def test_hargreaves_fallback_is_plausible():
    w = DayWeather(date(2026, 7, 6), tmin=14, tmax=28)
    assert 3.5 < eto(w, 48.0, 300) < 6.5
    cold = DayWeather(date(2026, 12, 6), tmin=-2, tmax=3)
    assert eto(cold, 48.0, 300) < 0.8


def test_rain_and_water_level():
    assert effective_rain(1.5) == 0
    assert effective_rain(10) == 8
    assert water_level_from_eto(5.0, 0, 5.0) == 100
    assert water_level_from_eto(2.5, 0, 5.0) == 50
    assert water_level_from_eto(5.0, 20, 5.0) == 0
    assert water_level_from_eto(20, 0, 5.0) == 250


def sun(day, kind):
    return datetime(day.year, day.month, day.day, 7 if kind is StartKind.SUNRISE else 19, tzinfo=TZ)


def make(**zone_kw):
    zones = {
        "lawn": Zone(
            "lawn",
            "Rasen",
            "switch.a",
            kc=0.8,
            capacity=20,
            threshold=50,
            rate=15,
            efficiency=0.8,
            **zone_kw,
        ),
        "bed": Zone(
            "bed",
            "Beet",
            "switch.b",
            kc=0.5,
            capacity=30,
            threshold=50,
            rate=10,
            efficiency=0.8,
            sun_factor=0.5,
        ),
    }
    prog = Program(
        "p",
        "Bilanz",
        mode=ProgramMode.BALANCE,
        start_times=[StartTime.parse("06:00")],
        zones={"lawn": 0, "bed": 0},
    )
    return Controller(
        ControllerConfig(zones=zones, programs={"p": prog}, latitude=48, elevation=300), TZ, sun
    )


HOT = DayWeather(date(2026, 7, 6), tmin=16, tmax=30, rh_mean=50, wind=2, wind_height=2, solar=25)


def test_bucket_fills_with_heat_and_empties_with_rain():
    c = make()
    e = c.close_day(HOT)
    assert c.deficits["lawn"] == pytest.approx(e * 0.8)
    assert c.deficits["bed"] == pytest.approx(e * 0.25)
    for _ in range(10):
        c.close_day(HOT)
    assert c.deficits["lawn"] == 20  # capped at capacity
    c.close_day(DayWeather(date(2026, 7, 7), tmin=12, tmax=18, rain=30))
    assert c.deficits["lawn"] == 0
    assert [h.day for h in c.history] == [date(2026, 7, 6), date(2026, 7, 7)]


def test_balance_program_waters_only_dry_zones_and_credits_water():
    c = make()
    c.deficits = {"lawn": 12.0, "bed": 5.0}  # lawn above 10 mm threshold, bed below 15
    now = datetime(2026, 7, 7, 6, 0, tzinfo=TZ)
    assert c.run_program("p", now, scheduled=True) == 1
    item = c.runner.active[0]
    # 12 mm at 15 mm/h x 0.8 = 1 h
    assert (item.zone_id, item.duration) == ("lawn", 3600)
    c.advance(now)
    c.advance(now + timedelta(minutes=30))
    c.runner.stop(now + timedelta(minutes=30))
    c.advance(now + timedelta(minutes=30))
    assert c.deficits["lawn"] == pytest.approx(6.0)


def test_balance_duration_respects_max_duration():
    c = make(max_duration=1800)
    c.deficits = {"lawn": 20.0}
    c.run_program("p", datetime(2026, 7, 7, 6, tzinfo=TZ), QueueMode.APPEND)
    assert c.runner.active[0].duration == 1800


def test_moisture_target_skips_wet_zone():
    c = make(moisture_entity="sensor.m", moisture_target=35)
    c.deficits = {"lawn": 15.0, "bed": 20.0}
    c.moisture = {"lawn": 40.0}
    now = datetime(2026, 7, 7, 6, tzinfo=TZ)
    c.run_program("p", now, scheduled=True)
    assert [i.zone_id for i in c.runner.active] == ["bed"]
    c.runner.stop(now)
    c.moisture = {"lawn": None}  # stale sensor: ignored
    c.run_program("p", now, scheduled=True)
    assert {i.zone_id for i in c.runner.active} == {"lawn", "bed"}


def test_restrictions_block_schedule_but_not_manual():
    c = make()
    c.deficits = {"lawn": 15.0}
    c.blocked = ["Wind 40 km/h"]
    t = datetime(2026, 7, 7, 5, 59, tzinfo=TZ)
    c.check_schedules(t)
    assert c.check_schedules(t + timedelta(minutes=1)) == []
    assert c.run_program("p", t) == 1


def test_auto_water_level_and_persistence():
    c = make()
    c.config.auto_water_level = True
    c.config.eto_baseline = 5.0
    e = c.close_day(HOT)
    assert c.water_level == round(100 * e / 5.0)
    saved = c.to_dict()
    c2 = make()
    c2.restore(saved, datetime(2026, 7, 7, tzinfo=TZ))
    assert c2.deficits == c.deficits and c2.last_eto == pytest.approx(e)
    assert c2.history[0].tmax == 30
