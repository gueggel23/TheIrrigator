from datetime import UTC, datetime, timedelta

import pytest
from sprinkler_engine.flow import AlarmKind, FlowMonitor, FlowSettings

T0 = datetime(2026, 7, 1, 6, 0, tzinfo=UTC)


def run(m, start_s, end_s, rate, zones, step=15):
    alarms = []
    for t in range(start_s, end_s, step):
        alarms += m.step(T0 + timedelta(seconds=t), rate(t) if callable(rate) else rate, zones)
    return alarms


def test_learns_clean_runs_only():
    m = FlowMonitor()
    run(m, 0, 300, 12.0, {"a"})
    run(m, 300, 330, 0.0, set())
    assert m.learned["a"] == pytest.approx(12.0)
    run(m, 330, 630, 30.0, {"a", "b"})  # parallel run: not learned
    run(m, 630, 660, 0.0, set())
    assert m.learned == {"a": pytest.approx(12.0)}
    run(m, 660, 960, 14.0, {"a"})
    run(m, 960, 990, 0.0, set())
    assert m.learned["a"] == pytest.approx(12.6)  # 12 * 0.7 + 14 * 0.3
    assert m.learn_count["a"] == 2


def test_high_flow_alarm_after_settle_and_debounce():
    m = FlowMonitor(learned={"a": 10.0})
    assert run(m, 0, 60, 25.0, {"a"}) == []  # still settling
    alarms = run(m, 60, 120, 25.0, {"a"})
    assert [a.kind for a in alarms] == [AlarmKind.HIGH]
    assert alarms[0].zones == ["a"] and alarms[0].expected == 10.0
    assert AlarmKind.HIGH in m.alarms
    run(m, 120, 180, 10.0, {"a"})
    assert AlarmKind.HIGH not in m.alarms  # cleared after debounce


def test_low_flow_when_valve_does_not_open():
    m = FlowMonitor(learned={"a": 10.0, "b": 5.0})
    alarms = run(m, 0, 150, 6.0, {"a", "b"})  # expected 15
    assert [a.kind for a in alarms] == [AlarmKind.LOW]


def test_unknown_zone_never_alarms():
    m = FlowMonitor(learned={"a": 10.0})
    assert run(m, 0, 300, 50.0, {"a", "new"}) == []


def test_leak_when_everything_closed():
    m = FlowMonitor(settings=FlowSettings(leak_threshold=0.5))
    assert run(m, 0, 60, 2.0, set()) == []  # settle after closing
    alarms = run(m, 60, 120, 2.0, set())
    assert [a.kind for a in alarms] == [AlarmKind.LEAK]
    assert run(m, 120, 200, 0.2, set()) == [] and not m.alarms


def test_volume_metering_and_persistence():
    m = FlowMonitor(learned={"a": 10.0, "b": 30.0})
    run(m, 0, 601, 40.0, {"a", "b"}, step=60)  # 10 min at 40 L/min
    assert m.total_volume == pytest.approx(400)
    assert m.volume["a"] == pytest.approx(100) and m.volume["b"] == pytest.approx(300)
    m2 = FlowMonitor()
    m2.restore(m.to_dict())
    assert m2.volume == m.volume and m2.learned == m.learned
    m2.forget("a")
    assert "a" not in m2.learned
