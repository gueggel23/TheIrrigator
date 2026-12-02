"""Water balance: FAO-56 reference evapotranspiration and a soil bucket per zone.

All values are metric: °C, %, m/s, MJ/m²/day, mm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

SOLAR_CONSTANT = 0.0820  # MJ/m²/min


@dataclass(slots=True)
class DayWeather:
    """Aggregated weather of one day; None means not measured."""

    day: date
    tmin: float
    tmax: float
    rh_mean: float | None = None
    wind: float | None = None  # m/s at `wind_height`
    wind_height: float = 10.0
    solar: float | None = None  # MJ/m²/day
    rain: float = 0.0  # mm

    def to_dict(self) -> dict:
        return {
            "day": self.day.isoformat(),
            "tmin": self.tmin,
            "tmax": self.tmax,
            "rh_mean": self.rh_mean,
            "wind": self.wind,
            "wind_height": self.wind_height,
            "solar": self.solar,
            "rain": self.rain,
        }

    @classmethod
    def from_dict(cls, data: dict) -> DayWeather:
        return cls(
            day=date.fromisoformat(data["day"]),
            tmin=float(data["tmin"]),
            tmax=float(data["tmax"]),
            rh_mean=data.get("rh_mean"),
            wind=data.get("wind"),
            wind_height=float(data.get("wind_height", 10.0)),
            solar=data.get("solar"),
            rain=float(data.get("rain", 0.0)),
        )


def _svp(t: float) -> float:
    """Saturation vapour pressure in kPa."""
    return 0.6108 * math.exp(17.27 * t / (t + 237.3))


def extraterrestrial_radiation(day: date, latitude: float) -> float:
    """Ra in MJ/m²/day (FAO-56 eq. 21)."""
    j = day.timetuple().tm_yday
    phi = math.radians(latitude)
    dr = 1 + 0.033 * math.cos(2 * math.pi * j / 365)
    decl = 0.409 * math.sin(2 * math.pi * j / 365 - 1.39)
    ws = math.acos(max(-1.0, min(1.0, -math.tan(phi) * math.tan(decl))))
    return (
        24
        * 60
        / math.pi
        * SOLAR_CONSTANT
        * dr
        * (ws * math.sin(phi) * math.sin(decl) + math.cos(phi) * math.cos(decl) * math.sin(ws))
    )


def wind_at_2m(speed: float, height: float) -> float:
    """Convert wind speed measured at `height` metres to 2 m (FAO-56 eq. 47)."""
    if abs(height - 2.0) < 0.01:
        return speed
    return speed * 4.87 / math.log(67.8 * height - 5.42)


def eto(weather: DayWeather, latitude: float, elevation: float) -> float:
    """Reference evapotranspiration in mm/day.

    Full Penman-Monteith when humidity and wind are known; solar radiation is
    estimated from the temperature range when not measured. Falls back to
    Hargreaves when humidity or wind is missing.
    """
    tmin, tmax = min(weather.tmin, weather.tmax), max(weather.tmin, weather.tmax)
    tmean = (tmin + tmax) / 2
    ra = extraterrestrial_radiation(weather.day, latitude)
    if weather.rh_mean is None or weather.wind is None:
        return max(0.0, 0.0023 * (tmean + 17.8) * math.sqrt(tmax - tmin) * ra * 0.408)

    pressure = 101.3 * ((293 - 0.0065 * elevation) / 293) ** 5.26
    gamma = 0.000665 * pressure
    es = (_svp(tmax) + _svp(tmin)) / 2
    ea = max(0.0, min(100.0, weather.rh_mean)) / 100 * es
    delta = 4098 * _svp(tmean) / (tmean + 237.3) ** 2
    rs = weather.solar if weather.solar is not None else 0.16 * math.sqrt(tmax - tmin) * ra
    rso = (0.75 + 2e-5 * elevation) * ra
    rns = 0.77 * rs
    rnl = (
        4.903e-9
        * ((tmax + 273.16) ** 4 + (tmin + 273.16) ** 4)
        / 2
        * (0.34 - 0.14 * math.sqrt(ea))
        * (1.35 * min(rs / rso, 1.0) - 0.35 if rso > 0 else 0.0)
    )
    rn = rns - rnl
    u2 = wind_at_2m(max(0.0, weather.wind), weather.wind_height)
    value = (0.408 * delta * rn + gamma * 900 / (tmean + 273) * u2 * (es - ea)) / (
        delta + gamma * (1 + 0.34 * u2)
    )
    return max(0.0, value)


def effective_rain(rain: float) -> float:
    """Share of rain that reaches the root zone; light rain mostly evaporates."""
    if rain < 2.0:
        return 0.0
    return 0.8 * rain


def water_level_from_eto(eto_mm: float, rain_mm: float, baseline: float) -> int:
    """OpenSprinkler-style ETo method: percent of the baseline need."""
    if baseline <= 0:
        return 100
    return max(0, min(250, round(100 * (eto_mm - effective_rain(rain_mm)) / baseline)))
