"""The weather, from Open-Meteo (free, no key): a place is found by name, then its forecast is
read. The home place is a setting ("home_place"), changeable from the screen (PUT /home)."""

from dataclasses import dataclass
from datetime import date
from typing import Optional

from sqlmodel import Session

from app.config import get_settings
from app.db.models import Setting, utcnow
from app.lookup import Unavailable, cache, get_json

GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
HOME_KEY = "home_place"
MAX_DAYS = 6

_places = cache(24 * 3600)
_forecasts = cache(30 * 60)

# WMO weather codes, as Open-Meteo gives them
CODES = {0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy", 45: "fog", 48: "fog",
         51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
         61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
         71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
         82: "heavy showers", 85: "snow showers", 86: "snow showers", 95: "thunderstorms",
         96: "thunderstorms with hail", 99: "thunderstorms with hail"}


class NotFound(Exception):
    pass


@dataclass
class Place:
    name: str  # "Pune"
    label: str  # "Pune, Maharashtra, India"
    latitude: float
    longitude: float


def find_place(name: str) -> Place:
    """The best match for a place name, or NotFound / Unavailable."""
    key = " ".join(name.lower().split())
    if not key:
        raise NotFound(name)
    hit, place = _places.get(key)
    if hit:
        if place is None:
            raise NotFound(name)
        return place
    data = get_json(GEOCODE, {"name": name, "count": 1, "language": "en", "format": "json"}) or {}
    results = data.get("results") or []
    if not results:
        _places.put(key, None)
        raise NotFound(name)
    r = results[0]
    label = ", ".join(dict.fromkeys(p for p in (r.get("name"), r.get("admin1"), r.get("country")) if p))
    return _places.put(key, Place(r["name"], label, float(r["latitude"]), float(r["longitude"])))


def home_place(session: Session) -> str:
    row = session.get(Setting, HOME_KEY)
    return row.value if row and row.value else get_settings().home_place


def set_home_place(session: Session, name: str) -> Place:
    """Check the place exists, then keep its name as home (NotFound / Unavailable otherwise)."""
    place = find_place(name)
    row = session.get(Setting, HOME_KEY) or Setting(key=HOME_KEY, value="")
    row.value, row.updated_at = place.name, utcnow()
    session.add(row)
    session.commit()
    return place


def _forecast(place: Place) -> dict:
    key = (round(place.latitude, 2), round(place.longitude, 2))
    hit, data = _forecasts.get(key)
    if hit:
        return data
    data = get_json(FORECAST, {
        "latitude": place.latitude, "longitude": place.longitude, "timezone": "auto", "forecast_days": MAX_DAYS + 1,
        "current": "temperature_2m,weather_code",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"})
    if not data or "daily" not in data:
        raise Unavailable("no forecast")
    return _forecasts.put(key, data)


def _deg(value) -> str:
    return f"{round(value)}°C"


def report(name: str, day: int = 0) -> str:
    """One line with the numbers: "Bengaluru now 24°C, light rain; today 19 to 27°C, 60% chance
    of rain." `day`: 0 today, 1 tomorrow, up to 6."""
    place = find_place(name)
    data = _forecast(place)
    day = max(0, min(MAX_DAYS, day))
    daily = data["daily"]
    if day >= len(daily.get("time", [])):
        raise Unavailable("day out of range")

    def at(field: str):
        values = daily.get(field) or []
        return values[day] if day < len(values) else None

    rain = at("precipitation_probability_max")
    # "0% chance" has a number her reply would have to keep (app.persona): said in words instead
    rain_words = "" if rain is None else ", no rain expected" if round(rain) == 0 else f", {round(rain)}% chance of rain"
    sky = CODES.get(at("weather_code"), "mixed weather")
    span = f"{round(at('temperature_2m_min'))} to {_deg(at('temperature_2m_max'))}"
    if day == 0:
        now = data.get("current") or {}
        current = ""
        if now.get("temperature_2m") is not None:
            current = f" now {_deg(now['temperature_2m'])}, {CODES.get(now.get('weather_code'), 'mixed weather')};"
        return f"{place.name}{current} today {span}, {sky}{rain_words}."
    when = "tomorrow" if day == 1 else date.fromisoformat(daily["time"][day]).strftime("on %A")
    return f"{place.name} {when}: {span}, {sky}{rain_words}."


def day_offset(days: Optional[float]) -> int:
    try:
        return max(0, min(MAX_DAYS, int(round(days or 0))))
    except (TypeError, ValueError):
        return 0
