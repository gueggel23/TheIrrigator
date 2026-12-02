"""Config and options flow.

The config entry only names the controller. Zones, masters, programs and
settings live in the entry options and are edited in the options flow.
"""

from __future__ import annotations

import re
import uuid
from datetime import date
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers import selector as sel

from .const import (
    CONF_COMMAND_SPACING,
    CONF_CONFIRM_TIMEOUT,
    CONF_GROUP_LIMITS,
    CONF_MASTERS,
    CONF_MAX_PARALLEL,
    CONF_PROGRAMS,
    CONF_SETTINGS,
    CONF_STATION_DELAY,
    CONF_ZONES,
    DEFAULT_COMMAND_SPACING,
    DEFAULT_CONFIRM_TIMEOUT,
    DOMAIN,
)
from .core.models import PLANT_PRESETS, ProgramMode, ScheduleType, StartTime, Zone
from .core.season import format_month_factors, parse_mmdd, parse_month_factors
from .weather import (
    CONF_AUTO_WATER_LEVEL,
    CONF_ELEVATION,
    CONF_ETO_BASELINE,
    CONF_HUMIDITY_SENSOR,
    CONF_RADIATION_SENSOR,
    CONF_RAIN_SENSOR,
    CONF_RULES,
    CONF_SKIP_RAIN,
    CONF_SKIP_TEMP,
    CONF_SKIP_WIND,
    CONF_TEMP_SENSOR,
    CONF_WEATHER,
    CONF_WEATHER_ENTITY,
    CONF_WIND_HEIGHT,
    CONF_WIND_SENSOR,
    parse_rules,
)

OUTPUT_DOMAINS = ["switch", "valve", "light", "input_boolean"]
MASTER_IDS = ("m1", "m2")


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


def _num(minimum: float, maximum: float, step: float = 1, unit: str | None = None):
    config = sel.NumberSelectorConfig(
        min=minimum, max=maximum, step=step, mode=sel.NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return sel.NumberSelector(config)


def _choice(options: list[tuple[str, str]], multiple: bool = False):
    return sel.SelectSelector(
        sel.SelectSelectorConfig(
            options=[sel.SelectOptionDict(value=v, label=label) for v, label in options],
            multiple=multiple,
            mode=sel.SelectSelectorMode.DROPDOWN,
        )
    )


def parse_group_limits(text: str) -> dict[str, int]:
    """'A=1, B=2' -> {'A': 1, 'B': 2}."""
    result: dict[str, int] = {}
    for part in filter(None, (p.strip() for p in re.split(r"[,;\n]", text or ""))):
        name, _, value = part.partition("=")
        if not name.strip() or not value.strip().isdigit():
            raise ValueError(part)
        result[name.strip()] = int(value)
    return result


def parse_start_times(text: str) -> list[str]:
    times = [str(StartTime.parse(t)) for t in re.split(r"[,;\s]+", text or "") if t]
    if not times:
        raise ValueError("no start time")
    return times


class SprinklerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title=user_input[CONF_NAME],
                data={},
                options={
                    CONF_ZONES: [],
                    CONF_PROGRAMS: [],
                    CONF_MASTERS: [],
                    CONF_SETTINGS: {},
                    CONF_WEATHER: {},
                },
            )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_NAME, default="Bewässerung"): str}),
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SprinklerOptionsFlow()


class SprinklerOptionsFlow(OptionsFlow):
    """Menu-driven editor for zones, programs, masters and settings."""

    _edit_id: str | None = None

    @property
    def _opts(self) -> dict[str, Any]:
        if not hasattr(self, "_options"):
            src = self.config_entry.options
            self._options = {
                CONF_ZONES: [Zone.from_dict(z).to_dict() for z in src.get(CONF_ZONES, [])],
                CONF_PROGRAMS: [dict(p) for p in src.get(CONF_PROGRAMS, [])],
                CONF_MASTERS: [dict(m) for m in src.get(CONF_MASTERS, [])],
                CONF_SETTINGS: dict(src.get(CONF_SETTINGS, {})),
                CONF_WEATHER: dict(src.get(CONF_WEATHER, {})),
                "flow": dict(src.get("flow", {})),
                "source": dict(src.get("source", {})),
                "season": dict(src.get("season", {})),
            }
        return self._options

    def _save(self) -> ConfigFlowResult:
        return self.async_create_entry(data=self._opts)

    def _zone_choices(self) -> list[tuple[str, str]]:
        return [(z["id"], z["name"]) for z in self._opts[CONF_ZONES]]

    def _program_choices(self) -> list[tuple[str, str]]:
        return [(p["id"], p["name"]) for p in self._opts[CONF_PROGRAMS]]

    def _master_choices(self) -> list[tuple[str, str]]:
        return [(m["id"], m["entity_id"]) for m in self._opts[CONF_MASTERS]]

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        menu = ["add_zones"]
        if self._opts[CONF_ZONES]:
            menu += ["edit_zone", "remove_zones", "add_program"]
        if self._opts[CONF_PROGRAMS]:
            menu += ["edit_program", "remove_programs"]
        menu += ["masters", "weather", "restrictions", "flow", "source", "season", "settings"]
        return self.async_show_menu(step_id="init", menu_options=menu)

    # ---- zones -----------------------------------------------------------

    async def async_step_add_zones(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            masters = (
                [m["id"] for m in self._opts[CONF_MASTERS]] if user_input["use_masters"] else []
            )
            known = {z["entity_id"] for z in self._opts[CONF_ZONES]}
            preset = PLANT_PRESETS[user_input.get("plant", "lawn")]
            for entity_id in user_input["entities"]:
                if entity_id in known:
                    continue
                state = self.hass.states.get(entity_id)
                self._opts[CONF_ZONES].append(
                    {
                        "id": _new_id(),
                        "name": state.name if state else entity_id,
                        "entity_id": entity_id,
                        "duration": round(user_input["duration"] * 60),
                        "group": user_input["group"].strip() or "A",
                        "enabled": True,
                        "ignore_rain": False,
                        "masters": masters,
                        **preset,
                    }
                )
            return self._save()
        return self.async_show_form(
            step_id="add_zones",
            data_schema=vol.Schema(
                {
                    vol.Required("entities"): sel.EntitySelector(
                        sel.EntitySelectorConfig(domain=OUTPUT_DOMAINS, multiple=True)
                    ),
                    vol.Required("duration", default=10): _num(0.5, 1080, 0.5, "min"),
                    vol.Required("group", default="A"): str,
                    vol.Required("use_masters", default=True): bool,
                    vol.Required("plant", default="lawn"): _choice([(k, k) for k in PLANT_PRESETS]),
                }
            ),
        )

    async def async_step_edit_zone(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._edit_id = user_input["zone"]
            return await self.async_step_zone_form()
        return self.async_show_form(
            step_id="edit_zone",
            data_schema=vol.Schema({vol.Required("zone"): _choice(self._zone_choices())}),
        )

    async def async_step_zone_form(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        zone = next(z for z in self._opts[CONF_ZONES] if z["id"] == self._edit_id)
        if user_input is not None:
            zone.update(
                name=user_input[CONF_NAME],
                entity_id=user_input["entity_id"],
                duration=round(user_input["duration"] * 60),
                group=user_input["group"].strip() or "A",
                ignore_rain=user_input["ignore_rain"],
                masters=user_input.get("masters", []),
                kc=float(user_input["kc"]),
                sun_factor=float(user_input["sun_factor"]),
                rate=float(user_input["rate"]),
                efficiency=float(user_input["efficiency"]) / 100,
                capacity=float(user_input["capacity"]),
                threshold=int(user_input["threshold"]),
                max_duration=round(user_input["max_duration"] * 60),
                moisture_entity=user_input.get("moisture_entity") or None,
                moisture_target=user_input.get("moisture_target"),
                nominal_flow=user_input.get("nominal_flow"),
            )
            return self._save()
        schema: dict[Any, Any] = {
            vol.Required(CONF_NAME, default=zone["name"]): str,
            vol.Required("entity_id", default=zone["entity_id"]): sel.EntitySelector(
                sel.EntitySelectorConfig(domain=OUTPUT_DOMAINS)
            ),
            vol.Required("duration", default=zone["duration"] / 60): _num(0.5, 1080, 0.5, "min"),
            vol.Required("group", default=zone["group"]): str,
            vol.Required("ignore_rain", default=zone["ignore_rain"]): bool,
            vol.Required("kc", default=zone.get("kc", 0.8)): _num(0.1, 1.5, 0.05),
            vol.Required("sun_factor", default=zone.get("sun_factor", 1.0)): _num(0.2, 1.5, 0.05),
            vol.Required("rate", default=zone.get("rate", 15.0)): _num(0.5, 100, 0.5, "mm/h"),
            vol.Required("efficiency", default=round(zone.get("efficiency", 0.8) * 100)): _num(
                30, 100, 5, "%"
            ),
            vol.Required("capacity", default=zone.get("capacity", 20.0)): _num(2, 200, 1, "mm"),
            vol.Required("threshold", default=zone.get("threshold", 50)): _num(10, 100, 5, "%"),
            vol.Required("max_duration", default=zone.get("max_duration", 3600) / 60): _num(
                1, 360, 1, "min"
            ),
            vol.Optional(
                "moisture_entity", description={"suggested_value": zone.get("moisture_entity")}
            ): sel.EntitySelector(sel.EntitySelectorConfig(domain="sensor")),
            vol.Optional(
                "moisture_target", description={"suggested_value": zone.get("moisture_target")}
            ): _num(0, 100, 1, "%"),
            vol.Optional(
                "nominal_flow", description={"suggested_value": zone.get("nominal_flow")}
            ): _num(0.1, 500, 0.1, "L/min"),
        }
        if self._opts[CONF_MASTERS]:
            schema[vol.Optional("masters", default=zone["masters"])] = _choice(
                self._master_choices(), multiple=True
            )
        return self.async_show_form(step_id="zone_form", data_schema=vol.Schema(schema))

    async def async_step_remove_zones(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            gone = set(user_input["zones"])
            self._opts[CONF_ZONES] = [z for z in self._opts[CONF_ZONES] if z["id"] not in gone]
            for program in self._opts[CONF_PROGRAMS]:
                program["zones"] = {k: v for k, v in program["zones"].items() if k not in gone}
            return self._save()
        return self.async_show_form(
            step_id="remove_zones",
            data_schema=vol.Schema(
                {vol.Required("zones"): _choice(self._zone_choices(), multiple=True)}
            ),
        )

    # ---- programs --------------------------------------------------------

    async def async_step_add_program(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._edit_id = None
        return await self.async_step_program_form()

    async def async_step_edit_program(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._edit_id = user_input["program"]
            return await self.async_step_program_form()
        return self.async_show_form(
            step_id="edit_program",
            data_schema=vol.Schema({vol.Required("program"): _choice(self._program_choices())}),
        )

    async def async_step_program_form(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        current = next(
            (p for p in self._opts[CONF_PROGRAMS] if p["id"] == self._edit_id),
            {
                "name": "Programm",
                "schedule": "weekly",
                "weekdays": list(range(7)),
                "interval_days": 2,
                "anchor": None,
                "monthday": 1,
                "start_times": ["06:00"],
                "zones": {},
                "use_weather": True,
                "repeat_count": 0,
                "repeat_interval": 0,
                "date_from": None,
                "date_to": None,
            },
        )
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                starts = parse_start_times(user_input["start_times"])
            except ValueError:
                errors["start_times"] = "invalid_start_times"
            mmdd = re.compile(r"^(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
            for key in ("date_from", "date_to"):
                if user_input.get(key) and not mmdd.match(user_input[key]):
                    errors[key] = "invalid_mmdd"
            if not errors:
                seconds = round(user_input["duration"] * 60)
                program = {
                    "id": self._edit_id or _new_id(),
                    "name": user_input[CONF_NAME],
                    "enabled": current.get("enabled", True),
                    "schedule": user_input["schedule"],
                    "weekdays": [int(d) for d in user_input.get("weekdays", [])],
                    "interval_days": int(user_input["interval_days"]),
                    "anchor": user_input.get("anchor") or date.today().isoformat(),
                    "monthday": int(user_input["monthday"]),
                    "start_times": starts,
                    "zones": {z: seconds for z in user_input["zones"]},
                    "use_weather": user_input["use_weather"],
                    "mode": user_input["mode"],
                    "repeat_count": int(user_input["repeat_count"]),
                    "repeat_interval": int(user_input["repeat_interval"]),
                    "date_from": user_input.get("date_from") or None,
                    "date_to": user_input.get("date_to") or None,
                }
                programs = [p for p in self._opts[CONF_PROGRAMS] if p["id"] != program["id"]]
                self._opts[CONF_PROGRAMS] = [*programs, program]
                return self._save()
        durations = set(current["zones"].values())
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=current["name"]): str,
                vol.Required("schedule", default=current["schedule"]): _choice(
                    [(s.value, s.value) for s in ScheduleType]
                ),
                vol.Optional("weekdays", default=[str(d) for d in current["weekdays"]]): _choice(
                    [(str(n), d) for n, d in enumerate(("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"))],
                    multiple=True,
                ),
                vol.Required("interval_days", default=current["interval_days"]): _num(1, 128),
                vol.Optional(
                    "anchor", description={"suggested_value": current.get("anchor")}
                ): sel.DateSelector(),
                vol.Required("monthday", default=current["monthday"]): _num(0, 31),
                vol.Required("start_times", default=", ".join(current["start_times"])): str,
                vol.Required("zones", default=list(current["zones"])): _choice(
                    self._zone_choices(), multiple=True
                ),
                vol.Required(
                    "duration", default=(durations.pop() / 60 if len(durations) == 1 else 0)
                ): _num(0, 1080, 0.5, "min"),
                vol.Required("use_weather", default=current["use_weather"]): bool,
                vol.Required("mode", default=current.get("mode", "fixed")): _choice(
                    [(m.value, m.value) for m in ProgramMode]
                ),
                vol.Required("repeat_count", default=current["repeat_count"]): _num(0, 20),
                vol.Required("repeat_interval", default=current["repeat_interval"]): _num(
                    0, 1440, 1, "min"
                ),
                vol.Optional(
                    "date_from", description={"suggested_value": current.get("date_from")}
                ): str,
                vol.Optional(
                    "date_to", description={"suggested_value": current.get("date_to")}
                ): str,
            }
        )
        return self.async_show_form(step_id="program_form", data_schema=schema, errors=errors)

    async def async_step_remove_programs(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            gone = set(user_input["programs"])
            self._opts[CONF_PROGRAMS] = [
                p for p in self._opts[CONF_PROGRAMS] if p["id"] not in gone
            ]
            return self._save()
        return self.async_show_form(
            step_id="remove_programs",
            data_schema=vol.Schema(
                {vol.Required("programs"): _choice(self._program_choices(), multiple=True)}
            ),
        )

    # ---- masters and settings --------------------------------------------

    async def async_step_masters(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        existing = {m["id"]: m for m in self._opts[CONF_MASTERS]}
        if user_input is not None:
            masters = []
            for mid in MASTER_IDS:
                if entity := user_input.get(f"{mid}_entity"):
                    masters.append(
                        {
                            "id": mid,
                            "entity_id": entity,
                            "on_offset": int(user_input[f"{mid}_on_offset"]),
                            "off_offset": int(user_input[f"{mid}_off_offset"]),
                        }
                    )
            self._opts[CONF_MASTERS] = masters
            valid = {m["id"] for m in masters}
            new = valid - set(existing)
            for zone in self._opts[CONF_ZONES]:
                # A newly added master applies to every zone; edit zones to opt out.
                zone["masters"] = sorted((set(zone["masters"]) & valid) | new)
            return self._save()
        schema: dict[Any, Any] = {}
        for mid in MASTER_IDS:
            m = existing.get(mid, {})
            schema[
                vol.Optional(f"{mid}_entity", description={"suggested_value": m.get("entity_id")})
            ] = sel.EntitySelector(sel.EntitySelectorConfig(domain=OUTPUT_DOMAINS))
            schema[vol.Required(f"{mid}_on_offset", default=m.get("on_offset", 0))] = _num(
                -600, 600, 1, "s"
            )
            schema[vol.Required(f"{mid}_off_offset", default=m.get("off_offset", 0))] = _num(
                -600, 600, 1, "s"
            )
        return self.async_show_form(step_id="masters", data_schema=vol.Schema(schema))

    async def async_step_weather(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        w = self._opts[CONF_WEATHER]
        sources = {
            CONF_WEATHER_ENTITY: "weather",
            CONF_TEMP_SENSOR: "sensor",
            CONF_HUMIDITY_SENSOR: "sensor",
            CONF_WIND_SENSOR: "sensor",
            CONF_RADIATION_SENSOR: "sensor",
            CONF_RAIN_SENSOR: "sensor",
        }
        if user_input is not None:
            for key in sources:
                w[key] = user_input.get(key) or None
            w.update(
                {
                    CONF_WIND_HEIGHT: float(user_input[CONF_WIND_HEIGHT]),
                    CONF_ELEVATION: user_input.get(CONF_ELEVATION),
                    CONF_AUTO_WATER_LEVEL: user_input[CONF_AUTO_WATER_LEVEL],
                    CONF_ETO_BASELINE: float(user_input[CONF_ETO_BASELINE]),
                }
            )
            return self._save()
        schema: dict[Any, Any] = {
            vol.Optional(key, description={"suggested_value": w.get(key)}): sel.EntitySelector(
                sel.EntitySelectorConfig(domain=domain)
            )
            for key, domain in sources.items()
        }
        schema[vol.Required(CONF_WIND_HEIGHT, default=w.get(CONF_WIND_HEIGHT, 10.0))] = _num(
            1, 30, 0.5, "m"
        )
        schema[
            vol.Optional(CONF_ELEVATION, description={"suggested_value": w.get(CONF_ELEVATION)})
        ] = _num(-100, 5000, 1, "m")
        schema[vol.Required(CONF_AUTO_WATER_LEVEL, default=w.get(CONF_AUTO_WATER_LEVEL, False))] = (
            bool
        )
        schema[vol.Required(CONF_ETO_BASELINE, default=w.get(CONF_ETO_BASELINE, 5.0))] = _num(
            1, 12, 0.1, "mm"
        )
        return self.async_show_form(step_id="weather", data_schema=vol.Schema(schema))

    async def async_step_restrictions(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        w = self._opts[CONF_WEATHER]
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                parse_rules(user_input.get(CONF_RULES, ""))
            except ValueError:
                errors[CONF_RULES] = "invalid_rules"
            else:
                w.update(
                    {
                        CONF_SKIP_RAIN: user_input.get(CONF_SKIP_RAIN),
                        CONF_SKIP_TEMP: user_input.get(CONF_SKIP_TEMP),
                        CONF_SKIP_WIND: user_input.get(CONF_SKIP_WIND),
                        CONF_RULES: user_input.get(CONF_RULES, ""),
                    }
                )
                return self._save()
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_SKIP_RAIN, description={"suggested_value": w.get(CONF_SKIP_RAIN)}
                ): _num(0, 100, 0.5, "mm"),
                vol.Optional(
                    CONF_SKIP_TEMP, description={"suggested_value": w.get(CONF_SKIP_TEMP)}
                ): _num(-20, 40, 0.5, "°C"),
                vol.Optional(
                    CONF_SKIP_WIND, description={"suggested_value": w.get(CONF_SKIP_WIND)}
                ): _num(0, 200, 1, "km/h"),
                vol.Optional(
                    CONF_RULES, description={"suggested_value": w.get(CONF_RULES, "")}
                ): sel.TextSelector(sel.TextSelectorConfig(multiline=True)),
            }
        )
        return self.async_show_form(step_id="restrictions", data_schema=schema, errors=errors)

    async def async_step_flow(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        f = self._opts["flow"]
        if user_input is not None:
            f.update(
                {
                    "flow_sensor": user_input.get("flow_sensor") or None,
                    "tolerance": int(user_input["tolerance"]),
                    "settle": int(user_input["settle"]),
                    "leak_threshold": float(user_input["leak_threshold"]),
                    "stop_on_high": user_input["stop_on_high"],
                }
            )
            return self._save()
        schema = vol.Schema(
            {
                vol.Optional(
                    "flow_sensor", description={"suggested_value": f.get("flow_sensor")}
                ): sel.EntitySelector(sel.EntitySelectorConfig(domain="sensor")),
                vol.Required("tolerance", default=f.get("tolerance", 30)): _num(5, 200, 5, "%"),
                vol.Required("settle", default=f.get("settle", 60)): _num(15, 600, 5, "s"),
                vol.Required("leak_threshold", default=f.get("leak_threshold", 0.5)): _num(
                    0.1, 50, 0.1, "L/min"
                ),
                vol.Required("stop_on_high", default=f.get("stop_on_high", True)): bool,
            }
        )
        return self.async_show_form(step_id="flow", data_schema=schema)

    async def async_step_source(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        src = self._opts["source"]
        if user_input is not None:
            src.update(
                {
                    "cistern_sensor": user_input.get("cistern_sensor") or None,
                    "min_level": float(user_input["min_level"]),
                    "hysteresis": float(user_input["hysteresis"]),
                    "pump_master": user_input.get("pump_master") or None,
                    "mains_valve": user_input.get("mains_valve") or None,
                    "price": float(user_input.get("price") or 0),
                }
            )
            return self._save()
        schema: dict[Any, Any] = {
            vol.Optional(
                "cistern_sensor", description={"suggested_value": src.get("cistern_sensor")}
            ): sel.EntitySelector(sel.EntitySelectorConfig(domain=["sensor", "input_number"])),
            vol.Required("min_level", default=src.get("min_level", 15)): _num(0, 100000, 1),
            vol.Required("hysteresis", default=src.get("hysteresis", 5)): _num(0, 100000, 1),
        }
        if self._opts[CONF_MASTERS]:
            schema[
                vol.Optional("pump_master", description={"suggested_value": src.get("pump_master")})
            ] = _choice(self._master_choices())
        schema[
            vol.Optional("mains_valve", description={"suggested_value": src.get("mains_valve")})
        ] = sel.EntitySelector(sel.EntitySelectorConfig(domain=OUTPUT_DOMAINS))
        schema[vol.Optional("price", default=src.get("price", 0))] = _num(0, 100, 0.01)
        return self.async_show_form(step_id="source", data_schema=vol.Schema(schema))

    async def async_step_season(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        season = self._opts["season"]
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                factors = parse_month_factors(user_input.get("month_factors", ""))
            except ValueError:
                errors["month_factors"] = "invalid_month_factors"
            for key in ("winter_from", "winter_to"):
                try:
                    parse_mmdd(user_input.get(key))
                except ValueError:
                    errors[key] = "invalid_mmdd"
            for key in ("window_from", "window_to"):
                if user_input.get(key):
                    try:
                        StartTime.parse(user_input[key])
                    except ValueError:
                        errors[key] = "invalid_start_times"
            if not errors:
                season.update(
                    {
                        "month_factors": factors,
                        "winter_from": parse_mmdd(user_input.get("winter_from")),
                        "winter_to": parse_mmdd(user_input.get("winter_to")),
                        "window_from": user_input.get("window_from") or None,
                        "window_to": user_input.get("window_to") or None,
                    }
                )
                return self._save()

        def suggested(key: str) -> dict[str, Any]:
            return {"suggested_value": season.get(key)}

        schema = vol.Schema(
            {
                vol.Optional(
                    "month_factors",
                    description={
                        "suggested_value": format_month_factors(
                            season.get("month_factors") or [100] * 12
                        )
                    },
                ): str,
                vol.Optional("winter_from", description=suggested("winter_from")): str,
                vol.Optional("winter_to", description=suggested("winter_to")): str,
                vol.Optional("window_from", description=suggested("window_from")): str,
                vol.Optional("window_to", description=suggested("window_to")): str,
            }
        )
        return self.async_show_form(step_id="season", data_schema=schema, errors=errors)

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        s = self._opts[CONF_SETTINGS]
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                limits = parse_group_limits(user_input[CONF_GROUP_LIMITS])
            except ValueError:
                errors[CONF_GROUP_LIMITS] = "invalid_group_limits"
            else:
                s.update(
                    {
                        CONF_GROUP_LIMITS: limits,
                        CONF_MAX_PARALLEL: int(user_input[CONF_MAX_PARALLEL]),
                        CONF_STATION_DELAY: int(user_input[CONF_STATION_DELAY]),
                        CONF_COMMAND_SPACING: int(user_input[CONF_COMMAND_SPACING]),
                        CONF_CONFIRM_TIMEOUT: int(user_input[CONF_CONFIRM_TIMEOUT]),
                    }
                )
                return self._save()
        limits_text = ", ".join(f"{k}={v}" for k, v in s.get(CONF_GROUP_LIMITS, {}).items())
        return self.async_show_form(
            step_id="settings",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_GROUP_LIMITS, default=limits_text): str,
                    vol.Required(CONF_MAX_PARALLEL, default=s.get(CONF_MAX_PARALLEL, 0)): _num(
                        0, 64
                    ),
                    vol.Required(CONF_STATION_DELAY, default=s.get(CONF_STATION_DELAY, 0)): _num(
                        0, 600, 1, "s"
                    ),
                    vol.Required(
                        CONF_COMMAND_SPACING,
                        default=s.get(CONF_COMMAND_SPACING, DEFAULT_COMMAND_SPACING),
                    ): _num(0, 5000, 50, "ms"),
                    vol.Required(
                        CONF_CONFIRM_TIMEOUT,
                        default=s.get(CONF_CONFIRM_TIMEOUT, DEFAULT_CONFIRM_TIMEOUT),
                    ): _num(1, 60, 1, "s"),
                }
            ),
        )
