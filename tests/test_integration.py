"""End-to-end tests inside a real Home Assistant instance."""

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.theirrigator.const import DOMAIN

OPTIONS = {
    "zones": [
        {
            "id": "z1",
            "name": "Rasen",
            "entity_id": "input_boolean.z1",
            "duration": 60,
            "group": "A",
            "masters": ["m1"],
        },
        {
            "id": "z2",
            "name": "Beet",
            "entity_id": "input_boolean.z2",
            "duration": 60,
            "group": "A",
            "masters": ["m1"],
        },
    ],
    "masters": [{"id": "m1", "entity_id": "input_boolean.pump", "on_offset": 0, "off_offset": 0}],
    "programs": [
        {
            "id": "p1",
            "name": "Morgens",
            "schedule": "weekly",
            "weekdays": [0, 1, 2, 3, 4, 5, 6],
            "start_times": ["06:00"],
            "zones": {"z1": 30, "z2": 30},
            "use_weather": True,
        },
    ],
    "settings": {"command_spacing": 0, "confirm_timeout": 1},
}


def on(hass, entity):
    return hass.states.get(entity).state == "on"


async def tick(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.fixture
async def entry(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-07 05:58:30+00:00")
    assert await async_setup_component(
        hass, "input_boolean", {"input_boolean": {"z1": None, "z2": None, "pump": None}}
    )
    entry = MockConfigEntry(domain=DOMAIN, title="Garten", options=OPTIONS)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_entities_created(hass: HomeAssistant, entry):
    assert hass.states.get("valve.garten_rasen").state == "closed"
    assert hass.states.get("sensor.garten_status").state == "idle"
    assert hass.states.get("number.garten_water_level").state == "100"
    assert hass.states.get("switch.garten_morgens").state == "on"
    assert hass.states.get("sensor.garten_morgens_next_run").state == "2026-12-07T06:00:00+00:00"


async def test_schedule_runs_zones_in_sequence_with_master(hass, entry, freezer):
    await tick(hass, freezer, 90)  # 06:00:00
    assert on(hass, "input_boolean.z1") and not on(hass, "input_boolean.z2")
    assert on(hass, "input_boolean.pump")
    assert hass.states.get("valve.garten_rasen").state == "open"
    assert hass.states.get("sensor.garten_status").state == "watering"
    await tick(hass, freezer, 30)
    assert not on(hass, "input_boolean.z1") and on(hass, "input_boolean.z2")
    await tick(hass, freezer, 30)
    assert not on(hass, "input_boolean.z2") and not on(hass, "input_boolean.pump")
    assert hass.states.get("sensor.garten_status").state == "idle"


async def test_services_run_pause_stop(hass, entry, freezer):
    await hass.services.async_call(
        DOMAIN, "run_zones", {"zones": ["valve.garten_beet"], "minutes": 1}, blocking=True
    )
    await hass.async_block_till_done()
    assert on(hass, "input_boolean.z2")
    await hass.services.async_call(DOMAIN, "pause", {"minutes": 5}, blocking=True)
    await hass.async_block_till_done()
    assert not on(hass, "input_boolean.z2")
    assert hass.states.get("sensor.garten_status").state == "paused"
    assert hass.states.get("valve.garten_beet").attributes["paused_remaining"] == 60
    await hass.services.async_call(DOMAIN, "resume", {}, blocking=True)
    await hass.async_block_till_done()
    assert on(hass, "input_boolean.z2")
    assert hass.states.get("valve.garten_beet").attributes["paused_remaining"] == 0
    await hass.services.async_call(DOMAIN, "stop", {}, blocking=True)
    await hass.async_block_till_done()
    assert not on(hass, "input_boolean.z2") and not on(hass, "input_boolean.pump")


async def test_valve_open_and_water_level(hass, entry, freezer):
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.garten_water_level", "value": 50},
        blocking=True,
    )
    await hass.services.async_call(
        "valve", "open_valve", {"entity_id": "valve.garten_rasen"}, blocking=True
    )
    await hass.async_block_till_done()
    assert on(hass, "input_boolean.z1")
    # Manual zone run uses the zone default (60 s), not the water level.
    attrs = hass.states.get("valve.garten_rasen").attributes
    assert attrs["remaining"] == 60
    # The card counts down from the absolute end time between state updates.
    ends_at = dt_util.parse_datetime(attrs["ends_at"])
    assert (ends_at - dt_util.utcnow()).total_seconds() == pytest.approx(60, abs=1)
    await hass.services.async_call(
        "valve", "close_valve", {"entity_id": "valve.garten_rasen"}, blocking=True
    )
    await hass.async_block_till_done()
    assert "ends_at" not in hass.states.get("valve.garten_rasen").attributes
    assert not on(hass, "input_boolean.z1")
    await tick(hass, freezer, 90)  # 06:00 program at 50 %
    assert hass.states.get("valve.garten_rasen").attributes["remaining"] == 15


async def test_rain_delay_and_disabled_program(hass, entry, freezer):
    await hass.services.async_call(DOMAIN, "set_rain_delay", {"hours": 2}, blocking=True)
    await tick(hass, freezer, 90)
    assert not on(hass, "input_boolean.z1")
    assert hass.states.get("sensor.garten_status").state == "rain_delay"
    await hass.services.async_call(DOMAIN, "set_rain_delay", {"hours": 0}, blocking=True)
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.garten_morgens"}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get("sensor.garten_morgens_next_run").state == "unknown"


async def test_unconfirmed_output_raises_repair(hass, entry, freezer):
    from homeassistant.helpers import issue_registry as ir

    # Simulate a node that never confirms: force the state back off right after.
    await hass.services.async_call(
        DOMAIN, "run_zones", {"zones": ["Rasen"], "minutes": 5}, blocking=True
    )
    await hass.async_block_till_done()
    for _ in range(2):
        hass.states.async_set("input_boolean.z1", "off")
        await tick(hass, freezer, 1.1)
    hass.states.async_set("input_boolean.z1", "off")
    await tick(hass, freezer, 1.1)
    assert ir.async_get(hass).async_get_issue(DOMAIN, "output_input_boolean.z1")


async def test_queue_survives_reload(hass, entry, freezer):
    await tick(hass, freezer, 90)
    await tick(hass, freezer, 10)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert on(hass, "input_boolean.z1")
    assert hass.states.get("valve.garten_rasen").attributes["remaining"] == 20
    await tick(hass, freezer, 20)
    assert on(hass, "input_boolean.z2")


async def test_config_and_options_flow(hass: HomeAssistant):
    assert await async_setup_component(
        hass, "input_boolean", {"input_boolean": {"a": None, "b": None}}
    )
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"name": "Garten"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()

    async def options(step, data):
        res = await hass.config_entries.options.async_init(entry.entry_id)
        assert res["type"] is FlowResultType.MENU
        res = await hass.config_entries.options.async_configure(
            res["flow_id"], {"next_step_id": step}
        )
        res = await hass.config_entries.options.async_configure(res["flow_id"], data)
        await hass.async_block_till_done()
        return res

    res = await options(
        "add_zones",
        {
            "entities": ["input_boolean.a", "input_boolean.b"],
            "duration": 5,
            "group": "A",
            "use_masters": True,
        },
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert len(entry.options["zones"]) == 2
    zone_ids = [z["id"] for z in entry.options["zones"]]

    bad = await options(
        "add_program",
        {
            "name": "Abends",
            "schedule": "weekly",
            "weekdays": ["0"],
            "interval_days": 1,
            "monthday": 1,
            "start_times": "25:00",
            "zones": zone_ids,
            "duration": 3,
            "use_weather": True,
            "repeat_count": 0,
            "repeat_interval": 0,
        },
    )
    assert bad["errors"] == {"start_times": "invalid_start_times"}

    res = await options(
        "add_program",
        {
            "name": "Abends",
            "schedule": "weekly",
            "weekdays": ["0", "3"],
            "interval_days": 1,
            "monthday": 1,
            "start_times": "sunset-30, 21:00",
            "zones": zone_ids,
            "duration": 3,
            "use_weather": True,
            "repeat_count": 0,
            "repeat_interval": 0,
        },
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    program = entry.options["programs"][0]
    assert program["start_times"] == ["sunset-30", "21:00"]
    assert set(program["zones"].values()) == {180}

    res = await options(
        "masters",
        {
            "m1_entity": "input_boolean.b",
            "m1_on_offset": -5,
            "m1_off_offset": 10,
            "m2_on_offset": 0,
            "m2_off_offset": 0,
        },
    )
    assert entry.options["masters"][0]["on_offset"] == -5
    assert all(z["masters"] == ["m1"] for z in entry.options["zones"])

    res = await options(
        "settings",
        {
            "group_limits": "A=2",
            "max_parallel": 3,
            "station_delay": 0,
            "command_spacing": 100,
            "confirm_timeout": 5,
        },
    )
    assert entry.options["settings"]["group_limits"] == {"A": 2}
    assert hass.states.get("button.garten_abends_starten") or hass.states.get(
        "button.garten_run_abends"
    )


async def test_pause_runs_out_and_resumes_with_remaining_time(hass, entry, freezer):
    events = []
    for kind in ("zone_started", "zone_finished"):
        hass.bus.async_listen(
            f"{DOMAIN}_{kind}",
            lambda e, k=kind: events.append(k) if e.data["zone_id"] == "z2" else None,
        )
    await hass.services.async_call(
        DOMAIN, "run_zones", {"zones": ["valve.garten_beet"], "minutes": 1}, blocking=True
    )
    await hass.async_block_till_done()
    await tick(hass, freezer, 20)
    await hass.services.async_call(DOMAIN, "pause", {"minutes": 2}, blocking=True)
    await hass.async_block_till_done()
    assert not on(hass, "input_boolean.z2") and not on(hass, "input_boolean.pump")
    assert hass.states.get("valve.garten_beet").attributes["paused_remaining"] == 40
    assert events == ["zone_started", "zone_finished"]
    await tick(hass, freezer, 121)
    assert on(hass, "input_boolean.z2") and on(hass, "input_boolean.pump")
    assert hass.states.get("sensor.garten_status").state == "watering"
    await tick(hass, freezer, 40)
    assert not on(hass, "input_boolean.z2")
    assert events == ["zone_started", "zone_finished", "zone_started", "zone_finished"]
