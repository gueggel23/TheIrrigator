"""Milestone 4: cistern and mains, usage and cost, seasons, grow-in."""

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.theirrigator.const import DOMAIN

OPTIONS = {
    "zones": [
        {
            "id": "z1",
            "name": "Rasen",
            "entity_id": "input_boolean.z1",
            "duration": 600,
            "masters": ["m1"],
            "nominal_flow": 10,
            "capacity": 20,
            "threshold": 50,
        },
    ],
    "masters": [{"id": "m1", "entity_id": "input_boolean.pump", "on_offset": 0, "off_offset": 0}],
    "programs": [
        {
            "id": "p1",
            "name": "Morgens",
            "schedule": "weekly",
            "weekdays": list(range(7)),
            "start_times": ["06:00"],
            "zones": {"z1": 600},
        },
    ],
    "settings": {"command_spacing": 0, "confirm_timeout": 1},
    "source": {
        "cistern_sensor": "sensor.cistern",
        "min_level": 15,
        "hysteresis": 5,
        "pump_master": "m1",
        "mains_valve": "input_boolean.mains",
        "price": 4.5,
    },
    "season": {
        "month_factors": [100] * 6 + [50] + [100] * 5,
        "winter_from": "11-15",
        "winter_to": "03-01",
    },
}


def on(hass, entity):
    return hass.states.get(entity).state == "on"


async def tick(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.fixture
async def entry(hass: HomeAssistant, freezer):
    await hass.config.async_set_time_zone("UTC")
    hass.config.currency = "EUR"
    freezer.move_to("2026-07-06 05:59:30+00:00")
    assert await async_setup_component(
        hass, "input_boolean", {"input_boolean": {"z1": None, "pump": None, "mains": None}}
    )
    hass.states.async_set("sensor.cistern", 60, {"unit_of_measurement": "%"})
    entry = MockConfigEntry(domain=DOMAIN, title="Garten", options=OPTIONS)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_cistern_to_mains_switch_usage_and_cost(hass, entry, freezer):
    await tick(hass, freezer, 30)  # 06:00, July factor 50 % -> 5 min
    assert on(hass, "input_boolean.z1") and on(hass, "input_boolean.pump")
    assert hass.states.get("valve.garten_rasen").attributes["remaining"] == 300
    assert hass.states.get("sensor.garten_water_source").state == "cistern"
    await tick(hass, freezer, 120)
    hass.states.async_set("sensor.cistern", 12, {"unit_of_measurement": "%"})
    events = []
    hass.bus.async_listen(f"{DOMAIN}_source_changed", lambda e: events.append(e.data))
    await tick(hass, freezer, 60)  # next minute tick reads the level
    assert hass.states.get("sensor.garten_water_source").state == "mains"
    assert events[0]["source"] == "mains"
    assert not on(hass, "input_boolean.pump") and on(hass, "input_boolean.mains")
    assert on(hass, "input_boolean.z1")
    await tick(hass, freezer, 120)
    assert not on(hass, "input_boolean.z1") and not on(hass, "input_boolean.mains")
    # 5 min x 10 L/min = 50 L; switched at the minute after 3 min -> 30 L cistern, 20 L mains
    # (water is booked when the run ends, with the source at that moment)
    total = float(hass.states.get("sensor.garten_irrigation_water").state)
    assert total == pytest.approx(50, abs=1)
    assert float(hass.states.get("sensor.garten_water_from_mains").state) == pytest.approx(
        50, abs=1
    )
    assert float(hass.states.get("sensor.garten_water_cost").state) == pytest.approx(0.23, abs=0.01)
    assert hass.states.get("sensor.garten_water_cost").attributes["unit_of_measurement"] == "EUR"
    hass.states.async_set("sensor.cistern", 21, {"unit_of_measurement": "%"})
    await tick(hass, freezer, 60)
    assert hass.states.get("sensor.garten_water_source").state == "cistern"


async def test_winter_switch_blocks_schedule(hass, entry, freezer):
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.garten_winter_mode"}, blocking=True
    )
    await tick(hass, freezer, 30)
    assert not on(hass, "input_boolean.z1")
    restricted = hass.states.get("binary_sensor.garten_restricted")
    assert restricted.state == "on" and "Winterbetrieb" in restricted.attributes["reasons"]


async def test_grow_in_service(hass, entry, freezer):
    await hass.services.async_call(
        DOMAIN, "start_grow_in", {"zones": ["Rasen"], "days": 14}, blocking=True
    )
    await hass.services.async_call(
        DOMAIN, "set_water_deficit", {"zones": ["Rasen"], "mm": 15}, blocking=True
    )
    await hass.async_block_till_done()
    valve = hass.states.get("valve.garten_rasen")
    assert str(valve.attributes["grow_in_until"]) == "2026-07-19"
    deficit = hass.states.get("sensor.garten_rasen_water_deficit")
    assert float(deficit.state) == 10  # capped at half capacity during grow-in
    assert deficit.attributes["needs_water"] is True


async def test_source_and_season_options(hass, entry):
    async def options(step, data):
        res = await hass.config_entries.options.async_init(entry.entry_id)
        res = await hass.config_entries.options.async_configure(
            res["flow_id"], {"next_step_id": step}
        )
        res = await hass.config_entries.options.async_configure(res["flow_id"], data)
        await hass.async_block_till_done()
        return res

    bad = await options("season", {"month_factors": "13:20"})
    assert bad["errors"] == {"month_factors": "invalid_month_factors"}
    res = await options(
        "season",
        {
            "month_factors": "4:60, 10:70",
            "winter_from": "11-1",
            "winter_to": "3-1",
            "window_from": "18:00",
            "window_to": "10:00",
        },
    )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    season = entry.options["season"]
    assert season["month_factors"][3] == 60 and season["winter_from"] == "11-01"
    res = await options(
        "source",
        {
            "cistern_sensor": "sensor.cistern",
            "min_level": 20,
            "hysteresis": 10,
            "pump_master": "m1",
            "price": 3,
        },
    )
    assert entry.options["source"]["mains_valve"] is None
    assert hass.states.get("sensor.garten_water_source") is not None
