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
from .core.models import ScheduleType, StartTime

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
                options={CONF_ZONES: [], CONF_PROGRAMS: [], CONF_MASTERS: [], CONF_SETTINGS: {}},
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
                CONF_ZONES: [dict(z) for z in src.get(CONF_ZONES, [])],
                CONF_PROGRAMS: [dict(p) for p in src.get(CONF_PROGRAMS, [])],
                CONF_MASTERS: [dict(m) for m in src.get(CONF_MASTERS, [])],
                CONF_SETTINGS: dict(src.get(CONF_SETTINGS, {})),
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
        menu += ["masters", "settings"]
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
