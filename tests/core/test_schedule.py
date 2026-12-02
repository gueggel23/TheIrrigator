from datetime import date, datetime, timedelta, timezone

import pytest
from sprinkler_engine.models import Program, ScheduleType, StartKind, StartTime
from sprinkler_engine.schedule import next_start, runs_on, starts_on

TZ = timezone(timedelta(hours=1))


def sun(day, kind):
    hour = 7 if kind is StartKind.SUNRISE else 19
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=TZ)


@pytest.mark.parametrize(
    ("text", "kind", "minutes", "back"),
    [
        ("06:30", StartKind.FIXED, 390, "06:30"),
        ("sunrise", StartKind.SUNRISE, 0, "sunrise"),
        ("sunrise-30", StartKind.SUNRISE, -30, "sunrise-30"),
        ("Sunset + 15", StartKind.SUNSET, 15, "sunset+15"),
    ],
)
def test_parse_start_time(text, kind, minutes, back):
    st = StartTime.parse(text)
    assert (st.kind, st.minutes, str(st)) == (kind, minutes, back)


def test_parse_rejects_bad_time():
    with pytest.raises(ValueError):
        StartTime.parse("25:00")


def test_weekly():
    p = Program("p", "P", weekdays=[0, 2])  # Mon, Wed
    assert runs_on(p, date(2026, 12, 7))  # Monday
    assert not runs_on(p, date(2026, 12, 8))
    assert runs_on(p, date(2026, 12, 9))


def test_interval():
    p = Program("p", "P", schedule=ScheduleType.INTERVAL, interval_days=3, anchor=date(2026, 12, 1))
    assert [runs_on(p, date(2026, 12, d)) for d in range(1, 8)] == [
        True,
        False,
        False,
        True,
        False,
        False,
        True,
    ]
    assert not runs_on(p, date(2026, 11, 28))


def test_odd_even_rules_follow_opensprinkler():
    odd = Program("o", "O", schedule=ScheduleType.ODD)
    even = Program("e", "E", schedule=ScheduleType.EVEN)
    assert runs_on(odd, date(2026, 7, 1)) and not runs_on(odd, date(2026, 7, 31))
    assert not runs_on(odd, date(2028, 2, 29)) and runs_on(even, date(2028, 2, 28))


def test_monthday_last_day():
    p = Program("p", "P", schedule=ScheduleType.MONTHDAY, monthday=0)
    assert runs_on(p, date(2026, 2, 28)) and not runs_on(p, date(2026, 2, 27))


def test_date_range_wraps_new_year():
    p = Program("p", "P", date_from="11-15", date_to="02-15")
    assert runs_on(p, date(2026, 12, 24))
    assert runs_on(p, date(2027, 1, 10))
    assert not runs_on(p, date(2026, 6, 1))


def test_starts_with_sun_and_repeats():
    p = Program(
        "p",
        "P",
        start_times=[StartTime.parse("sunrise-30"), StartTime.parse("22:00")],
        repeat_count=2,
        repeat_interval=60,
    )
    starts = starts_on(p, date(2026, 12, 7), TZ, sun)
    assert [s.strftime("%H:%M") for s in starts] == [
        "06:30",
        "07:30",
        "08:30",
        "22:00",
        "23:00",
        "00:00",
    ]


def test_next_start_crosses_midnight_repeat():
    p = Program(
        "p",
        "P",
        weekdays=[0],
        start_times=[StartTime.parse("23:30")],
        repeat_count=1,
        repeat_interval=60,
    )
    after = datetime(2026, 12, 8, 0, 0, tzinfo=TZ)  # Tuesday 00:00
    assert next_start(p, after, TZ, sun) == datetime(2026, 12, 8, 0, 30, tzinfo=TZ)
    after2 = datetime(2026, 12, 8, 1, 0, tzinfo=TZ)
    assert next_start(p, after2, TZ, sun) == datetime(2026, 12, 14, 23, 30, tzinfo=TZ)
