from datetime import UTC, datetime, timedelta

from sprinkler_engine.models import Master, QueueMode, Zone
from sprinkler_engine.runner import Runner, RunRequest

T0 = datetime(2026, 12, 7, 6, 0, tzinfo=UTC)


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def zones(*specs):
    return {zid: Zone(zid, zid, f"switch.{zid}", group=g, masters=list(m)) for zid, g, *m in specs}


def test_sequential_group_runs_one_after_another():
    r = Runner(zones(("z1", "A"), ("z2", "A"), ("z3", "B")))
    r.add([RunRequest("z1", 60), RunRequest("z2", 60), RunRequest("z3", 30)], T0, QueueMode.APPEND)
    r.advance(T0)
    assert r.open_zones() == {"z1", "z3"}  # groups A and B in parallel
    r.advance(at(60))
    assert r.open_zones() == {"z2"}
    r.advance(at(120))
    assert r.open_zones() == set()
    assert r.next_wakeup(at(120)) is None


def test_group_limit_and_parallel_group():
    r = Runner(
        zones(("a", "A"), ("b", "A"), ("c", "A"), ("p1", "P"), ("p2", "P")), group_limits={"A": 2}
    )
    r.add([RunRequest(z, 60) for z in ("a", "b", "c", "p1", "p2")], T0, QueueMode.APPEND)
    r.advance(T0)
    assert r.open_zones() == {"a", "b", "p1", "p2"}
    r.advance(at(60))
    assert r.open_zones() == {"c"}


def test_global_limit_caps_all_groups():
    r = Runner(zones(("a", "A"), ("b", "B"), ("c", "P")), max_parallel=1)
    r.add([RunRequest(z, 10) for z in "abc"], T0, QueueMode.APPEND)
    starts = [i.start for i in r.items]
    assert starts == [at(0), at(10), at(20)]


def test_station_delay():
    r = Runner(zones(("a", "A"), ("b", "A")), station_delay=5)
    r.add([RunRequest("a", 10), RunRequest("b", 10)], T0, QueueMode.APPEND)
    assert r.items[1].start == at(15)


def test_front_and_replace_modes():
    r = Runner(zones(("a", "A"), ("b", "A"), ("c", "A")))
    r.add([RunRequest("a", 60), RunRequest("b", 60)], T0, QueueMode.APPEND)
    r.advance(T0)
    r.add([RunRequest("c", 30)], at(10), QueueMode.FRONT)
    order = sorted(r.active, key=lambda i: i.start)
    assert [i.zone_id for i in order] == ["a", "c", "b"]
    r.add([RunRequest("b", 5)], at(20), QueueMode.REPLACE)
    r.advance(at(20))
    assert [i.zone_id for i in r.active] == ["b"]
    assert r.open_zones() == {"b"}


def test_stop_moves_queue_up():
    r = Runner(zones(("a", "A"), ("b", "A")))
    r.add([RunRequest("a", 60), RunRequest("b", 60)], T0, QueueMode.APPEND)
    r.advance(T0)
    r.stop(at(20), zone_id="a")
    r.advance(at(20))
    assert r.open_zones() == {"b"}
    assert r.remaining("b", at(20)) == 60


def test_pause_and_resume_keep_remaining_time():
    r = Runner(zones(("a", "A"), ("b", "A")))
    r.add([RunRequest("a", 60), RunRequest("b", 60)], T0, QueueMode.APPEND)
    r.advance(T0)
    r.pause(at(20), 300)
    r.advance(at(20))
    assert r.open_zones() == set() and r.is_paused(at(100))
    r.advance(at(320))
    assert r.open_zones() == {"a"} and r.remaining("a", at(320)) == 40
    r.pause(at(330), 600)
    r.resume(at(340))
    r.advance(at(340))
    assert r.remaining("a", at(340)) == 30


def test_pause_reports_finish_and_interrupted_time():
    r = Runner(zones(("a", "A"), ("b", "A")))
    r.add([RunRequest("a", 60), RunRequest("b", 60)], T0, QueueMode.APPEND)
    r.advance(T0)
    events = r.pause(at(20), 300)
    assert [(e.kind, e.zone_id) for e in events] == [("zone_finished", "a")]
    assert r.watered == [("a", 20.0)]
    assert r.interrupted("a") == 40 and r.interrupted("b") == 0
    # The interrupted run survives a restart during the pause.
    r2 = Runner(zones(("a", "A"), ("b", "A")))
    r2.restore(r.to_dict(), at(30))
    assert r2.interrupted("a") == 40 and r2.is_paused(at(30))
    started = r2.advance(at(320))
    assert [(e.kind, e.zone_id) for e in started] == [("zone_started", "a")]
    assert r2.interrupted("a") == 0 and r2.remaining("a", at(320)) == 40


def test_pause_after_run_should_have_ended_counts_no_extra_water():
    r = Runner(zones(("a", "A")))
    r.add([RunRequest("a", 60)], T0, QueueMode.APPEND)
    r.advance(T0)
    r.pause(at(61), 300)  # the finish was not processed yet
    assert r.watered == [("a", 60.0)]
    assert r.interrupted("a") == 0 and not r.active


def test_master_offsets():
    zs = zones(("a", "A", "pump"), ("b", "A"))
    r = Runner(zs, masters={"pump": Master("pump", "switch.pump", on_offset=-5, off_offset=10)})
    r.add([RunRequest("a", 60)], at(10), QueueMode.APPEND)
    # queued to start at 10; pump should be on from 5 s to 80 s
    assert r.open_masters(at(4)) == set()
    assert r.open_masters(at(5)) == {"pump"}
    r.advance(at(70))
    assert r.open_zones() == set()
    assert r.open_masters(at(75)) == {"pump"}
    assert r.open_masters(at(80)) == set()


def test_next_wakeup_sequence():
    r = Runner(zones(("a", "A"), ("b", "A")))
    r.add([RunRequest("a", 60), RunRequest("b", 60)], T0, QueueMode.APPEND)
    assert r.next_wakeup(T0) == at(60)


def test_persistence_roundtrip_drops_finished_runs():
    zs = zones(("a", "A"), ("b", "A"))
    r = Runner(zs)
    r.add([RunRequest("a", 60), RunRequest("b", 60)], T0, QueueMode.APPEND)
    r.advance(T0)
    saved = r.to_dict()
    r2 = Runner(zs)
    r2.restore(saved, at(90))  # restart during b
    assert r2.open_zones() == {"b"}
    assert r2.remaining("b", at(90)) == 30
    r3 = Runner(zs)
    r3.restore(saved, at(500))
    assert r3.active == []


def test_disabled_zone_and_zero_duration_are_skipped():
    zs = zones(("a", "A"), ("b", "A"))
    zs["b"].enabled = False
    r = Runner(zs)
    assert (
        r.add([RunRequest("a", 0), RunRequest("b", 10), RunRequest("x", 10)], T0, QueueMode.APPEND)
        == 0
    )
