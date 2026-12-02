"""Milestone 3: flow learning and alarms, water volume, calendar, card."""

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.theirrigator.const import DOMAIN

OPTIONS = {
    "zones": [
        {"id": "z1", "name": "Rasen", "entity_id": "input_boolean.z1", "duration": 300},
        {"id": "z2", "name": "Beet", "entity_id": "input_boolean.z2", "duration": 300},
    ],
    "programs": [
        {
            "id": "p1",
            "name": "Morgens",
            "schedule": "weekly",
            "weekdays": [0, 2, 4],
            "start_times": ["06:00"],
            "zones": {"z1": 600, "z2": 300},
            "use_weather": True,
        },
    ],
    "settings": {"command_spacing": 0, "confirm_timeout": 1},
    "flow": {
        "flow_sensor": "sensor.flow",
        "tolerance": 30,
        "settle": 30,
        "leak_threshold": 0.5,
        "stop_on_high": True,
    },
}


def on(hass, entity):
    return hass.states.get(entity).state == "on"


async def tick(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def flow(hass, value):
    hass.states.async_set("sensor.flow", value, {"unit_of_measurement": "L/min"})


@pytest.fixture
async def entry(hass: HomeAssistant, freezer):
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-07 05:00:00+00:00")  # Monday
    assert await async_setup_component(
        hass, "input_boolean", {"input_boolean": {"z1": None, "z2": None}}
    )
    flow(hass, 0)
    entry = MockConfigEntry(domain=DOMAIN, title="Garten", options=OPTIONS)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def run_zone(hass, freezer, zone, rate, seconds=300):
    await hass.services.async_call(
        DOMAIN, "run_zones", {"zones": [zone], "minutes": seconds / 60}, blocking=True
    )
    await hass.async_block_till_done()
    flow(hass, rate)
    for _ in range(seconds // 15):
        await tick(hass, freezer, 15)
    flow(hass, 0)
    for _ in range(4):
        await tick(hass, freezer, 15)


async def test_learn_meter_and_alarm_high_flow(hass, entry, freezer):
    await run_zone(hass, freezer, "Rasen", 12)
    vol = hass.states.get("sensor.garten_rasen_water_used")
    assert vol.attributes["learned_flow"] == pytest.approx(12)
    assert float(vol.state) == pytest.approx(60, abs=6)  # 5 min x 12 L/min, ±1 sample per edge
    assert hass.states.get("valve.garten_rasen").attributes["expected_flow"] == pytest.approx(12)

    events = []
    hass.bus.async_listen(f"{DOMAIN}_flow_alarm", lambda e: events.append(e.data))
    await hass.services.async_call(
        DOMAIN, "run_zones", {"zones": ["Rasen"], "minutes": 10}, blocking=True
    )
    flow(hass, 40)  # burst pipe
    for _ in range(6):
        await tick(hass, freezer, 15)
    assert events and events[0]["kind"] == "high_flow" and events[0]["names"] == ["Rasen"]
    assert not on(hass, "input_boolean.z1")  # stopped
    assert hass.states.get("binary_sensor.garten_flow_alarm").state == "on"
    assert ir.async_get(hass).async_get_issue(DOMAIN, "flow_high_flow")
    # learned value not polluted by the faulty run
    assert hass.states.get("sensor.garten_rasen_water_used").attributes[
        "learned_flow"
    ] == pytest.approx(12)

    await hass.services.async_call(DOMAIN, "reset_flow", {}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.garten_flow_alarm").state == "off"
    assert not ir.async_get(hass).async_get_issue(DOMAIN, "flow_high_flow")


async def test_leak_alarm_and_clear(hass, entry, freezer):
    flow(hass, 3)
    for _ in range(8):
        await tick(hass, freezer, 15)
    alarm = hass.states.get("binary_sensor.garten_flow_alarm")
    assert alarm.state == "on" and alarm.attributes["alarms"][0]["kind"] == "leak"
    assert ir.async_get(hass).async_get_issue(DOMAIN, "flow_leak")
    flow(hass, 0)
    for _ in range(4):
        await tick(hass, freezer, 15)
    assert hass.states.get("binary_sensor.garten_flow_alarm").state == "off"
    assert not ir.async_get(hass).async_get_issue(DOMAIN, "flow_leak")
    assert float(hass.states.get("sensor.garten_total_water_used").state) > 5


async def test_calendar_lists_program_runs(hass, entry, freezer):
    cal = hass.states.get("calendar.garten_watering_schedule")
    assert cal.attributes["message"] == "Morgens"
    assert cal.attributes["start_time"] == "2026-12-07 06:00:00"
    assert cal.attributes["end_time"] == "2026-12-07 06:15:00"  # A group: 10 + 5 min
    resp = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": cal.entity_id,
            "start_date_time": "2026-12-07T00:00:00+00:00",
            "end_date_time": "2026-12-14T00:00:00+00:00",
        },
        blocking=True,
        return_response=True,
    )
    events = resp[cal.entity_id]["events"]
    assert [e["start"][:10] for e in events] == ["2026-12-07", "2026-12-09", "2026-12-11"]
    assert events[0]["description"] == "Rasen, Beet"

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.garten_water_level", "value": 50},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(cal.entity_id).attributes["end_time"] == "2026-12-07 06:07:30"


async def test_card_is_served(hass, entry, hass_client):
    assert await async_setup_component(hass, "http", {})
    from custom_components.theirrigator import _async_register_card

    await _async_register_card(hass)
    client = await hass_client()
    resp = await client.get("/theirrigator/theirrigator-card.js")
    assert resp.status == 200
    assert "theirrigator-card" in await resp.text()
