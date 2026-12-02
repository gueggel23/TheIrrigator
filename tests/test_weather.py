"""Milestone 2: weather collection, water balance, moisture and restrictions in HA."""

from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.theirrigator.const import DOMAIN

ZONE = {
    "duration": 60,
    "group": "A",
    "kc": 0.8,
    "capacity": 20,
    "threshold": 50,
    "rate": 15,
    "efficiency": 0.8,
    "max_duration": 3600,
}
OPTIONS = {
    "zones": [
        {
            "id": "z1",
            "name": "Rasen",
            "entity_id": "input_boolean.z1",
            **ZONE,
            "moisture_entity": "sensor.moist",
            "moisture_target": 40,
        },
        {"id": "z2", "name": "Beet", "entity_id": "input_boolean.z2", **ZONE},
    ],
    "programs": [
        {
            "id": "p1",
            "name": "Bilanz",
            "schedule": "weekly",
            "weekdays": list(range(7)),
            "start_times": ["06:00"],
            "zones": {"z1": 0, "z2": 0},
            "mode": "balance",
        },
    ],
    "settings": {"command_spacing": 0, "confirm_timeout": 1},
    "weather": {
        "weather_entity": "weather.home",
        "temperature_sensor": "sensor.temp",
        "humidity_sensor": "sensor.rh",
        "wind_sensor": "sensor.wind",
        "rain_sensor": "sensor.rain",
        "wind_height": 2,
        "skip_rain_forecast": 5,
        "rules": "binary_sensor.party == on",
    },
}


def on(hass, entity):
    return hass.states.get(entity).state == "on"


async def tick(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def set_weather(hass, temp, rh=50, wind=7.2, rain=0.0):
    hass.states.async_set("sensor.temp", temp, {"unit_of_measurement": "°C"})
    hass.states.async_set("sensor.rh", rh, {"unit_of_measurement": "%"})
    hass.states.async_set("sensor.wind", wind, {"unit_of_measurement": "km/h"})
    hass.states.async_set("sensor.rain", rain, {"unit_of_measurement": "mm"})


@pytest.fixture
async def forecast(hass):
    data = {"rain": 0.0}

    async def get_forecasts(call):
        return {"weather.home": {"forecast": [{"precipitation": data["rain"]}]}}

    hass.services.async_register(
        "weather", "get_forecasts", get_forecasts, supports_response=SupportsResponse.ONLY
    )
    return data


@pytest.fixture
async def entry(hass: HomeAssistant, freezer, forecast):
    await hass.config.async_set_time_zone("UTC")
    hass.config.latitude, hass.config.elevation = 48.0, 300
    freezer.move_to("2026-07-06 00:05:00+00:00")
    assert await async_setup_component(
        hass, "input_boolean", {"input_boolean": {"z1": None, "z2": None}}
    )
    hass.states.async_set("weather.home", "sunny", {"temperature": 20, "temperature_unit": "°C"})
    hass.states.async_set("binary_sensor.party", "off")
    hass.states.async_set("sensor.moist", 20, {"unit_of_measurement": "%"})
    set_weather(hass, 16)
    entry = MockConfigEntry(domain=DOMAIN, title="Garten", options=OPTIONS)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def run_hot_day(hass, freezer, rain_total=0.0):
    """Sample a summer day: 16 °C at night, 30 °C in the afternoon."""
    for hour in range(24):
        temp = 16 + 14 * max(0, 1 - abs(hour - 15) / 9)
        set_weather(hass, round(temp, 1), rain=rain_total * hour / 23)
        for _ in range(6):
            await tick(hass, freezer, 600)


async def test_day_close_books_deficit_and_eto(hass, entry, freezer):
    await run_hot_day(hass, freezer)
    eto = float(hass.states.get("sensor.garten_eto_yesterday").state)
    assert 3 < eto < 7
    deficit = hass.states.get("sensor.garten_beet_water_deficit")
    assert float(deficit.state) == pytest.approx(eto * 0.8, abs=0.1)
    assert deficit.attributes["needs_water"] is False  # below 10 mm
    await run_hot_day(hass, freezer)
    day2 = float(hass.states.get("sensor.garten_beet_water_deficit").state)
    assert day2 == pytest.approx(2 * eto * 0.8, abs=0.2)
    await run_hot_day(hass, freezer, rain_total=20)  # 20 mm counted by the rain sensor
    eto3 = float(hass.states.get("sensor.garten_eto_yesterday").state)
    before = day2
    expected = max(0.0, min(20, before + eto3 * 0.8) - 16)
    assert float(hass.states.get("sensor.garten_beet_water_deficit").state) == pytest.approx(
        expected, abs=0.2
    )
    assert hass.states.get("sensor.garten_eto_yesterday").attributes["rain"] == pytest.approx(
        20, abs=0.01
    )


async def test_balance_program_waters_dry_zone_skips_wet(hass, entry, freezer):
    await hass.services.async_call(
        DOMAIN, "set_water_deficit", {"zones": ["Rasen", "Beet"], "mm": 12}, blocking=True
    )
    hass.states.async_set("sensor.moist", 45, {"unit_of_measurement": "%"})  # Rasen is wet
    freezer.move_to("2026-07-06 05:59:30+00:00")
    await tick(hass, freezer, 30)
    assert on(hass, "input_boolean.z2") and not on(hass, "input_boolean.z1")
    assert hass.states.get("valve.garten_beet").attributes["remaining"] == 3600
    await tick(hass, freezer, 1800)
    await hass.services.async_call(DOMAIN, "stop", {}, blocking=True)
    await hass.async_block_till_done()
    assert float(hass.states.get("sensor.garten_beet_water_deficit").state) == pytest.approx(
        6, abs=0.05
    )


async def test_rain_forecast_and_rule_block_schedule(hass, entry, freezer, forecast):
    await hass.services.async_call(
        DOMAIN, "set_water_deficit", {"zones": ["Beet"], "mm": 15}, blocking=True
    )
    forecast["rain"] = 8
    freezer.move_to("2026-07-06 05:59:30+00:00")
    await tick(hass, freezer, 30)
    assert not on(hass, "input_boolean.z2")
    restricted = hass.states.get("binary_sensor.garten_restricted")
    assert restricted.state == "on"
    assert restricted.attributes["reasons"] == ["Regen erwartet: 8.0 mm"]
    assert hass.states.get("sensor.garten_status").state == "blocked"

    hass.states.async_set("binary_sensor.party", "on")
    await tick(hass, freezer, 60)
    assert (
        "binary_sensor.party == on"
        in hass.states.get("binary_sensor.garten_restricted").attributes["reasons"]
    )


async def test_weather_and_restriction_options(hass: HomeAssistant, entry):
    async def options(step, data):
        res = await hass.config_entries.options.async_init(entry.entry_id)
        res = await hass.config_entries.options.async_configure(
            res["flow_id"], {"next_step_id": step}
        )
        res = await hass.config_entries.options.async_configure(res["flow_id"], data)
        await hass.async_block_till_done()
        return res

    bad = await options("restrictions", {"rules": "nonsense"})
    assert bad["errors"] == {"rules": "invalid_rules"}
    res = await options("restrictions", {"skip_max_wind": 30, "rules": "sensor.wind > 25"})
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["weather"]["skip_max_wind"] == 30
    res = await options(
        "weather",
        {
            "weather_entity": "weather.home",
            "wind_height": 10,
            "auto_water_level": True,
            "eto_baseline": 4.5,
        },
    )
    assert entry.options["weather"]["auto_water_level"] is True
    assert entry.options["weather"]["temperature_sensor"] is None

    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "edit_zone"}
    )
    res = await hass.config_entries.options.async_configure(res["flow_id"], {"zone": "z2"})
    assert res["step_id"] == "zone_form"
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            "name": "Beet",
            "entity_id": "input_boolean.z2",
            "duration": 1,
            "group": "A",
            "ignore_rain": False,
            "kc": 0.5,
            "sun_factor": 0.7,
            "rate": 4,
            "efficiency": 90,
            "capacity": 30,
            "threshold": 40,
            "max_duration": 90,
            "moisture_target": 35,
        },
    )
    zone = next(z for z in entry.options["zones"] if z["id"] == "z2")
    assert (zone["rate"], zone["efficiency"], zone["max_duration"]) == (4.0, 0.9, 5400)
