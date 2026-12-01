from datetime import UTC, datetime, timedelta

from sprinkler_engine.controller import Controller, ControllerConfig
from sprinkler_engine.models import Program, StartKind, StartTime, Zone

TZ = UTC
T0 = datetime(2026, 12, 7, 5, 59, tzinfo=TZ)  # Monday


def sun(day, kind):
    return datetime(day.year, day.month, day.day, 7 if kind is StartKind.SUNRISE else 19, tzinfo=TZ)


def make():
    zones = {
        "z1": Zone("z1", "Rasen", "switch.z1", duration=600),
        "z2": Zone("z2", "Beet", "switch.z2", duration=300, ignore_rain=True),
    }
    prog = Program(
        "p1", "Morgens", start_times=[StartTime.parse("06:00")], zones={"z1": 0, "z2": 120}
    )
    return Controller(ControllerConfig(zones=zones, programs={"p1": prog}), TZ, sun)


def test_scheduled_start_applies_water_level():
    c = make()
    c.water_level = 50
    c.check_schedules(T0)
    assert c.check_schedules(T0 + timedelta(minutes=1)) == ["p1"]
    durations = {i.zone_id: i.duration for i in c.runner.active}
    assert durations == {"z1": 300, "z2": 60}


def test_rain_delay_skips_scheduled_but_not_ignore_rain_zones():
    c = make()
    c.set_rain_delay(T0, 24)
    c.check_schedules(T0)
    c.check_schedules(T0 + timedelta(minutes=1))
    assert [i.zone_id for i in c.runner.active] == ["z2"]


def test_manual_run_ignores_rain_delay_and_disabled_controller():
    c = make()
    c.enabled = False
    c.set_rain_delay(T0, 24)
    assert c.run_program("p1", T0) == 2


def test_disabled_controller_skips_schedule():
    c = make()
    c.enabled = False
    c.check_schedules(T0)
    assert c.check_schedules(T0 + timedelta(minutes=1)) == []


def test_no_replay_after_long_downtime():
    c = make()
    c.last_check = T0 - timedelta(hours=3)
    assert c.check_schedules(T0 + timedelta(hours=1)) == []


def test_next_run_and_state_roundtrip():
    c = make()
    assert c.next_run("p1", T0) == datetime(2026, 12, 7, 6, 0, tzinfo=TZ)
    c.water_level = 80
    c.config.programs["p1"].enabled = False
    saved = c.to_dict()
    c2 = make()
    c2.restore(saved, T0)
    assert c2.water_level == 80 and not c2.config.programs["p1"].enabled
    assert c2.next_run("p1", T0) is None
