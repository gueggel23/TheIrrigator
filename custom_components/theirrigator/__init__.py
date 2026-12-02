"""TheIrrigator: OpenSprinkler-style irrigation controller inside Home Assistant."""

from __future__ import annotations

from pathlib import Path

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PLATFORMS
from .core.models import QueueMode
from .manager import SprinklerManager

CARD_URL = f"/{DOMAIN}/theirrigator-card.js"

type SprinklerConfigEntry = ConfigEntry[SprinklerManager]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

ATTR_ENTRY = "config_entry_id"
MODES = [m.value for m in QueueMode]

BASE = {vol.Optional(ATTR_ENTRY): cv.string}
SCHEMA_RUN_PROGRAM = vol.Schema(
    {
        **BASE,
        vol.Required("program"): cv.string,
        vol.Optional("mode", default=QueueMode.APPEND.value): vol.In(MODES),
        vol.Optional("scale", default=100): vol.All(vol.Coerce(int), vol.Range(0, 500)),
    }
)
SCHEMA_RUN_ZONES = vol.Schema(
    {
        **BASE,
        vol.Required("zones"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("minutes", default=0): vol.All(vol.Coerce(float), vol.Range(0, 1080)),
        vol.Optional("mode", default=QueueMode.APPEND.value): vol.In(MODES),
    }
)
SCHEMA_STOP = vol.Schema(
    {
        **BASE,
        vol.Optional("zones"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("program"): cv.string,
    }
)
SCHEMA_PAUSE = vol.Schema(
    {**BASE, vol.Required("minutes"): vol.All(vol.Coerce(float), vol.Range(0, 1440))}
)
SCHEMA_PLAIN = vol.Schema(BASE)
SCHEMA_GROW_IN = vol.Schema(
    {
        **BASE,
        vol.Required("zones"): vol.All(cv.ensure_list, [cv.string]),
        vol.Required("days"): vol.All(vol.Coerce(int), vol.Range(0, 120)),
    }
)
SCHEMA_RESET_FLOW = vol.Schema(
    {
        **BASE,
        vol.Optional("zones"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("alarms_only", default=True): cv.boolean,
    }
)
SCHEMA_DEFICIT = vol.Schema(
    {
        **BASE,
        vol.Required("zones"): vol.All(cv.ensure_list, [cv.string]),
        vol.Required("mm"): vol.All(vol.Coerce(float), vol.Range(0, 500)),
    }
)
SCHEMA_RAIN_DELAY = vol.Schema(
    {**BASE, vol.Required("hours"): vol.All(vol.Coerce(float), vol.Range(0, 720))}
)


def _manager(hass: HomeAssistant, call: ServiceCall) -> SprinklerManager:
    entries = [
        e
        for e in hass.config_entries.async_loaded_entries(DOMAIN)
        if ATTR_ENTRY not in call.data or e.entry_id == call.data[ATTR_ENTRY]
    ]
    if len(entries) != 1:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="entry_ambiguous")
    return entries[0].runtime_data


def _zone_ids(hass: HomeAssistant, manager: SprinklerManager, keys: list[str]) -> list[str]:
    """Accept zone valve entities, the switched entities, zone ids or names."""
    registry = er.async_get(hass)
    result = []
    for key in keys:
        zone_id = None
        if (entry := registry.async_get(key)) and entry.config_entry_id == manager.entry.entry_id:
            zone_id = entry.unique_id.removeprefix(f"{manager.entry.entry_id}_zone_")
        zone_id = zone_id if zone_id in manager.zones else None
        zone_id = zone_id or manager.zone_for_entity(key)
        if zone_id is None:
            zone_id = (
                key
                if key in manager.zones
                else next(
                    (z.id for z in manager.zones.values() if z.name.casefold() == key.casefold()),
                    None,
                )
            )
        if zone_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_zone",
                translation_placeholders={"zone": key},
            )
        result.append(zone_id)
    return result


def _program_id(manager: SprinklerManager, key: str) -> str:
    if (program_id := manager.find_program(key)) is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_program",
            translation_placeholders={"program": key},
        )
    return program_id


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async def run_program(call: ServiceCall) -> None:
        m = _manager(hass, call)
        await m.async_run_program(
            _program_id(m, call.data["program"]),
            QueueMode(call.data["mode"]),
            call.data["scale"] / 100,
        )

    async def run_zones(call: ServiceCall) -> None:
        m = _manager(hass, call)
        seconds = round(call.data["minutes"] * 60)
        await m.async_run_zones(
            {z: seconds for z in _zone_ids(hass, m, call.data["zones"])},
            QueueMode(call.data["mode"]),
        )

    async def stop(call: ServiceCall) -> None:
        m = _manager(hass, call)
        program = call.data.get("program")
        await m.async_stop_runs(
            _zone_ids(hass, m, call.data.get("zones", [])) or None,
            _program_id(m, program) if program else None,
        )

    async def pause(call: ServiceCall) -> None:
        await _manager(hass, call).async_pause(round(call.data["minutes"] * 60))

    async def resume(call: ServiceCall) -> None:
        await _manager(hass, call).async_resume()

    async def set_rain_delay(call: ServiceCall) -> None:
        await _manager(hass, call).async_set_rain_delay(call.data["hours"])

    async def set_water_deficit(call: ServiceCall) -> None:
        m = _manager(hass, call)
        await m.async_set_deficit(_zone_ids(hass, m, call.data["zones"]), call.data["mm"])

    async def reset_flow(call: ServiceCall) -> None:
        m = _manager(hass, call)
        zones = _zone_ids(hass, m, call.data.get("zones", [])) or None
        await m.async_flow_reset(zones, call.data["alarms_only"])

    async def start_grow_in(call: ServiceCall) -> None:
        m = _manager(hass, call)
        await m.async_grow_in(_zone_ids(hass, m, call.data["zones"]), call.data["days"])

    for name, handler, schema in (
        ("start_grow_in", start_grow_in, SCHEMA_GROW_IN),
        ("reset_flow", reset_flow, SCHEMA_RESET_FLOW),
        ("set_water_deficit", set_water_deficit, SCHEMA_DEFICIT),
        ("run_program", run_program, SCHEMA_RUN_PROGRAM),
        ("run_zones", run_zones, SCHEMA_RUN_ZONES),
        ("stop", stop, SCHEMA_STOP),
        ("pause", pause, SCHEMA_PAUSE),
        ("resume", resume, SCHEMA_PLAIN),
        ("set_rain_delay", set_rain_delay, SCHEMA_RAIN_DELAY),
    ):
        hass.services.async_register(DOMAIN, name, handler, schema)
    return True


async def _async_register_card(hass: HomeAssistant) -> None:
    """Serve the Lovelace card and load it in the frontend (once)."""
    if hass.data.get(f"{DOMAIN}_card") or "http" not in hass.config.components:
        return
    hass.data[f"{DOMAIN}_card"] = True
    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig

    path = Path(__file__).parent / "frontend" / "theirrigator-card.js"
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(path), False)])
    if "frontend" in hass.config.components:
        # Version query so browsers fetch the new card after an update.
        add_extra_js_url(hass, f"{CARD_URL}?v={await _async_version(hass)}")


async def _async_version(hass: HomeAssistant) -> str:
    from homeassistant.loader import async_get_integration

    return str((await async_get_integration(hass, DOMAIN)).version or "0")


async def async_setup_entry(hass: HomeAssistant, entry: SprinklerConfigEntry) -> bool:
    await _async_register_card(hass)
    manager = SprinklerManager(hass, entry)
    entry.runtime_data = manager
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await manager.async_start()
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _reload(hass: HomeAssistant, entry: SprinklerConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SprinklerConfigEntry) -> bool:
    await entry.runtime_data.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
