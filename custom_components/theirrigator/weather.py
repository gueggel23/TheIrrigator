"""Collects weather, soil moisture and restriction data from Home Assistant.

* samples temperature, humidity, wind, solar radiation and rain every 10 minutes
  from local sensors, falling back to the weather entity's current values;
* books the finished day into the water balance shortly after midnight;
* evaluates restrictions (forecast rain, frost, wind, custom entity rules);
* hands fresh soil moisture readings to the controller.
"""

from __future__ import annotations

import logging
import operator
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfLength,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import (
    DistanceConverter,
    SpeedConverter,
    TemperatureConverter,
)

from .core.controller import Controller
from .core.water import DayWeather

_LOGGER = logging.getLogger(__name__)

CONF_WEATHER = "weather"
CONF_WEATHER_ENTITY = "weather_entity"
CONF_TEMP_SENSOR = "temperature_sensor"
CONF_HUMIDITY_SENSOR = "humidity_sensor"
CONF_WIND_SENSOR = "wind_sensor"
CONF_WIND_HEIGHT = "wind_height"
CONF_RADIATION_SENSOR = "radiation_sensor"
CONF_RAIN_SENSOR = "rain_sensor"
CONF_ELEVATION = "elevation"
CONF_AUTO_WATER_LEVEL = "auto_water_level"
CONF_ETO_BASELINE = "eto_baseline"
CONF_SKIP_RAIN = "skip_rain_forecast"
CONF_SKIP_TEMP = "skip_min_temperature"
CONF_SKIP_WIND = "skip_max_wind"
CONF_RULES = "rules"

MOISTURE_MAX_AGE = timedelta(hours=6)
FORECAST_MAX_AGE = timedelta(minutes=30)
SAMPLE_INTERVAL = timedelta(minutes=10)

OPS = {
    ">=": operator.ge,
    "<=": operator.le,
    "!=": operator.ne,
    ">": operator.gt,
    "<": operator.lt,
    "==": operator.eq,
    "=": operator.eq,
}
RULE_RE = re.compile(r"^\s*([a-z_]+\.[a-z0-9_]+)\s*(>=|<=|!=|==|=|>|<)\s*(.+?)\s*$")


@dataclass
class Rule:
    entity_id: str
    op: str
    value: str

    def __str__(self) -> str:
        return f"{self.entity_id} {self.op} {self.value}"


def parse_rules(text: str) -> list[Rule]:
    """One rule per line: `binary_sensor.party == on`, `sensor.wind > 30`."""
    rules = []
    for line in filter(None, (raw.strip() for raw in (text or "").splitlines())):
        match = RULE_RE.match(line)
        if not match:
            raise ValueError(line)
        rules.append(Rule(*match.groups()))
    return rules


def rule_active(rule: Rule, state: State | None) -> bool:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return False
    try:
        return OPS[rule.op](float(state.state), float(rule.value))
    except ValueError:
        return (
            OPS[rule.op](state.state.casefold(), rule.value.casefold())
            if rule.op in ("==", "=", "!=")
            else False
        )


@dataclass
class DayAggregate:
    """Running aggregate of the current local day."""

    day: str
    tmin: float | None = None
    tmax: float | None = None
    rh_sum: float = 0.0
    rh_n: int = 0
    wind_sum: float = 0.0
    wind_n: int = 0
    rad_mj: float = 0.0
    rad_n: int = 0
    rain: float = 0.0
    rain_last: float | None = None
    rain_forecast: float | None = None

    def to_weather(self, wind_height: float) -> DayWeather | None:
        if self.tmin is None or self.tmax is None:
            return None
        rain = self.rain if self.rain_last is not None else (self.rain_forecast or 0.0)
        # Solar radiation needs most of the day covered to be trusted.
        solar = self.rad_mj * (144 / self.rad_n) if self.rad_n >= 100 else None
        return DayWeather(
            day=date.fromisoformat(self.day),
            tmin=self.tmin,
            tmax=self.tmax,
            rh_mean=self.rh_sum / self.rh_n if self.rh_n else None,
            wind=self.wind_sum / self.wind_n if self.wind_n else None,
            wind_height=wind_height,
            solar=solar,
            rain=rain,
        )


class WeatherCollector:
    """Feeds weather, moisture and restrictions into the controller."""

    def __init__(self, hass: HomeAssistant, controller: Controller, conf: dict[str, Any]) -> None:
        self.hass = hass
        self.controller = controller
        self.conf = conf
        self.rules = parse_rules(conf.get(CONF_RULES, ""))
        self.today: DayAggregate = DayAggregate(dt_util.now().date().isoformat())
        self.forecast_rain: float | None = None
        self.forecast_time: datetime | None = None

    # ---- reading values ----------------------------------------------------

    def _state(self, key: str) -> State | None:
        entity_id = self.conf.get(key)
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        return state

    @staticmethod
    def _float(value: Any) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _weather_attr(self, attr: str) -> tuple[float | None, str | None]:
        state = self._state(CONF_WEATHER_ENTITY)
        if state is None:
            return None, None
        return self._float(state.attributes.get(attr)), state.attributes.get(f"{attr}_unit")

    def temperature(self) -> float | None:
        if state := self._state(CONF_TEMP_SENSOR):
            value, unit = self._float(state.state), state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        else:
            value, unit = self._weather_attr("temperature")
        if value is None:
            return None
        return TemperatureConverter.convert(
            value, unit or UnitOfTemperature.CELSIUS, UnitOfTemperature.CELSIUS
        )

    def humidity(self) -> float | None:
        if state := self._state(CONF_HUMIDITY_SENSOR):
            return self._float(state.state)
        return self._weather_attr("humidity")[0]

    def wind(self) -> float | None:
        """Wind speed in m/s."""
        if state := self._state(CONF_WIND_SENSOR):
            value, unit = self._float(state.state), state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        else:
            value, unit = self._weather_attr("wind_speed")
        if value is None:
            return None
        return SpeedConverter.convert(
            value, unit or UnitOfSpeed.KILOMETERS_PER_HOUR, UnitOfSpeed.METERS_PER_SECOND
        )

    def radiation(self) -> float | None:
        """Global radiation in W/m²."""
        state = self._state(CONF_RADIATION_SENSOR)
        return self._float(state.state) if state else None

    def rain_total(self) -> float | None:
        """Rain counter in mm (daily or ever-increasing total)."""
        state = self._state(CONF_RAIN_SENSOR)
        if state is None or (value := self._float(state.state)) is None:
            return None
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) or UnitOfLength.MILLIMETERS
        try:
            return DistanceConverter.convert(value, unit, UnitOfLength.MILLIMETERS)
        except HomeAssistantError:
            return value

    # ---- sampling and day close ---------------------------------------------

    def sample(self, now: datetime) -> None:
        local_day = dt_util.as_local(now).date().isoformat()
        if local_day != self.today.day:
            self.close_day()
            self.today = DayAggregate(local_day)
        t = self.today
        if (temp := self.temperature()) is not None:
            t.tmin = temp if t.tmin is None else min(t.tmin, temp)
            t.tmax = temp if t.tmax is None else max(t.tmax, temp)
        if (rh := self.humidity()) is not None:
            t.rh_sum, t.rh_n = t.rh_sum + rh, t.rh_n + 1
        if (wind := self.wind()) is not None:
            t.wind_sum, t.wind_n = t.wind_sum + wind, t.wind_n + 1
        if (rad := self.radiation()) is not None:
            t.rad_mj += rad * SAMPLE_INTERVAL.total_seconds() / 1e6
            t.rad_n += 1
        if (total := self.rain_total()) is not None:
            if t.rain_last is not None:
                # A counter that dropped was reset (daily sensor at midnight).
                t.rain += total - t.rain_last if total >= t.rain_last else total
            t.rain_last = total
        if t.rain_forecast is None and self.forecast_rain is not None:
            t.rain_forecast = self.forecast_rain

    def close_day(self) -> float | None:
        weather = self.today.to_weather(float(self.conf.get(CONF_WIND_HEIGHT, 10)))
        if weather is None:
            _LOGGER.warning(
                "No temperature samples for %s, water balance not updated", self.today.day
            )
            return None
        value = self.controller.close_day(weather)
        _LOGGER.info("Closed %s: ETo %.2f mm, rain %.1f mm", weather.day, value, weather.rain)
        return value

    # ---- forecast, restrictions, moisture -----------------------------------

    async def async_update_forecast(self, now: datetime) -> None:
        entity_id = self.conf.get(CONF_WEATHER_ENTITY)
        if not entity_id or (self.forecast_time and now - self.forecast_time < FORECAST_MAX_AGE):
            return
        self.forecast_time = now
        state = self.hass.states.get(entity_id)
        unit = (state.attributes.get("precipitation_unit") if state else None) or "mm"
        for kind, horizon in (("hourly", 24), ("daily", 1)):
            try:
                response = await self.hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"entity_id": entity_id, "type": kind},
                    blocking=True,
                    return_response=True,
                )
            except HomeAssistantError:
                continue
            entries = (response or {}).get(entity_id, {}).get("forecast", [])[:horizon]
            if entries:
                total = sum(self._float(e.get("precipitation")) or 0.0 for e in entries)
                try:
                    total = DistanceConverter.convert(total, unit, UnitOfLength.MILLIMETERS)
                except HomeAssistantError:
                    pass
                self.forecast_rain = total
                return
        self.forecast_rain = None

    def restriction_reasons(self) -> list[str]:
        reasons = []
        skip_rain = self._float(self.conf.get(CONF_SKIP_RAIN))
        if skip_rain and self.forecast_rain is not None and self.forecast_rain >= skip_rain:
            reasons.append(f"Regen erwartet: {self.forecast_rain:.1f} mm")
        skip_temp = self._float(self.conf.get(CONF_SKIP_TEMP))
        if skip_temp is not None and (temp := self.temperature()) is not None and temp < skip_temp:
            reasons.append(f"Zu kalt: {temp:.1f} °C")
        skip_wind = self._float(self.conf.get(CONF_SKIP_WIND))
        if skip_wind and (wind := self.wind()) is not None and wind * 3.6 > skip_wind:
            reasons.append(f"Wind: {wind * 3.6:.0f} km/h")
        for rule in self.rules:
            if rule_active(rule, self.hass.states.get(rule.entity_id)):
                reasons.append(str(rule))
        return reasons

    def moisture(self, now: datetime) -> dict[str, float | None]:
        result: dict[str, float | None] = {}
        for zone in self.controller.config.zones.values():
            if not zone.moisture_entity:
                continue
            state = self.hass.states.get(zone.moisture_entity)
            fresh = state is not None and now - state.last_reported <= MOISTURE_MAX_AGE
            result[zone.id] = self._float(state.state) if fresh and state else None
        return result

    async def async_refresh(self, now: datetime) -> None:
        """Update forecast, restrictions and moisture before schedules are checked."""
        await self.async_update_forecast(now)
        self.controller.blocked = self.restriction_reasons()
        self.controller.moisture = self.moisture(now)

    # ---- persistence ----------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return asdict(self.today)

    def restore(self, data: dict[str, Any] | None) -> None:
        if data and data.get("day"):
            self.today = DayAggregate(**data)
