"""Free lookups (app.lookup): the weather from Open-Meteo, facts from Wikipedia, and the home city
(GET/PUT /home). A fake web answers instead of the internet."""

import httpx
import pytest


class FakeWeb:
    """Answers like Open-Meteo and Wikipedia, and counts what it was asked."""

    def __init__(self):
        self.places = {"bengaluru": ("Bengaluru", "Karnataka", "India", 12.97, 77.59),
                       "pune": ("Pune", "Maharashtra", "India", 18.52, 73.86)}
        self.pages = {"sundar pichai": ("Sundar_Pichai", "Sundar Pichai",
                                        "Sundar Pichai is an Indian-born American business executive. He is the CEO "
                                        "of Alphabet and Google. He was born in Madurai in 1972.", "standard"),
                      "mercury": ("Mercury", "Mercury", "Mercury may refer to several things.", "disambiguation")}
        self.requests: list[httpx.Request] = []
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            return httpx.Response(503)
        url, q = request.url, request.url.params
        if url.host == "geocoding-api.open-meteo.com":
            hit = self.places.get(q["name"].lower())
            results = [dict(zip(("name", "admin1", "country", "latitude", "longitude"), hit))] if hit else []
            return httpx.Response(200, json={"results": results} if results else {})
        if url.host == "api.open-meteo.com":
            days = [f"2026-12-{31:02d}", "2027-01-01", "2027-01-02", "2027-01-03", "2027-01-04", "2027-01-05",
                    "2027-01-06"]
            return httpx.Response(200, json={
                "current": {"temperature_2m": 23.6, "weather_code": 61},
                "daily": {"time": days, "weather_code": [61, 2, 0, 3, 95, 1, 1],
                          "temperature_2m_min": [18.6, 17.2, 16, 17, 18, 19, 18],
                          "temperature_2m_max": [27.4, 28, 29, 27, 26, 27, 28],
                          "precipitation_probability_max": [60, 10, 0, 20, 80, 5, 5]}})
        if url.path.endswith("/search/page"):
            page = self.pages.get(q["q"].lower())
            return httpx.Response(200, json={"pages": [{"key": page[0], "title": page[1]}] if page else []})
        if "/page/summary/" in url.path:
            key = url.path.rsplit("/", 1)[1]
            page = next((p for p in self.pages.values() if p[0] == key), None)
            if page is None:
                return httpx.Response(404)
            return httpx.Response(200, json={"title": page[1], "extract": page[2], "type": page[3]})
        return httpx.Response(404)


@pytest.fixture
def web(monkeypatch):
    from app import lookup
    fake = FakeWeb()
    monkeypatch.setattr(lookup, "transport", httpx.MockTransport(fake))
    lookup.clear_caches()
    return fake


def test_weather_today_tomorrow_and_later(web):
    from app.lookup import weather
    assert weather.report("Bengaluru") == \
        "Bengaluru now 24°C, light rain; today 19 to 27°C, light rain, 60% chance of rain."
    assert weather.report("bengaluru", 1) == "Bengaluru tomorrow: 17 to 28°C, partly cloudy, 10% chance of rain."
    assert weather.report("Pune", 4) == "Pune on Monday: 18 to 26°C, thunderstorms, 80% chance of rain."
    assert weather.report("Pune", 2).endswith("clear sky, no rain expected.")  # no "0%" for her to keep
    assert weather.day_offset(9) == 6 and weather.day_offset(None) == 0


def test_weather_is_cached_and_says_when_it_cant(web):
    from app.lookup import Unavailable, weather
    weather.report("Bengaluru")
    asked = len(web.requests)
    weather.report("Bengaluru", 2)  # the same place: nothing asked again
    assert len(web.requests) == asked
    with pytest.raises(weather.NotFound):
        weather.report("Atlantis")
    web.down = True
    with pytest.raises(Unavailable):
        weather.report("Pune")


def test_only_the_place_is_sent(web):
    from app.lookup import USER_AGENT, weather
    weather.report("Pune")
    sent = " ".join(str(r.url) for r in web.requests)
    assert "Pune" in sent and all(r.headers["user-agent"] == USER_AGENT for r in web.requests)


def test_wikipedia_summary(web):
    from app.lookup import Unavailable, wiki
    title, text = wiki.summary("Sundar Pichai")
    assert title == "Sundar Pichai"
    assert text == "Sundar Pichai is an Indian-born American business executive. He is the CEO of Alphabet and Google."
    assert wiki.summary("mercury") is None  # a page of meanings is no answer
    assert wiki.summary("qwxz nothing") is None
    web.down = True
    assert wiki.summary("Sundar Pichai")[0] == "Sundar Pichai"  # cached
    with pytest.raises(Unavailable):
        wiki.summary("ISRO")


def place(body: dict) -> dict:
    return {k: body[k] for k in ("place", "resolved", "source")}


def test_the_home_city_can_be_changed(client, web):
    home = client.get("/home").json()
    assert place(home) == {"place": "Bengaluru", "resolved": "Bengaluru, Karnataka, India", "source": "default"}
    changed = client.put("/home", json={"place": " pune "})
    assert changed.status_code == 200 and place(changed.json()) == {"place": "Pune", "source": "set",
                                                                    "resolved": "Pune, Maharashtra, India"}
    assert client.get("/home").json()["place"] == "Pune"
    wrong = client.put("/home", json={"place": "Atlantis"})
    assert wrong.status_code == 422 and "Atlantis" in wrong.json()["detail"]
    web.down = True
    assert client.put("/home", json={"place": "Delhi"}).status_code == 503
    assert place(client.get("/home").json()) == {"place": "Pune", "resolved": "Pune, Maharashtra, India",
                                                 "source": "set"}


def test_restore_defaults_puts_the_home_city_back(client, web):
    from sqlmodel import Session
    from app.db.session import get_engine
    from app.reset.clear import restore_defaults
    client.put("/home", json={"place": "Pune", "summary_at": None, "quiet_from": "22:00", "quiet_until": "06:00"})
    with Session(get_engine()) as session:
        restore_defaults(session)
    home = client.get("/home").json()
    assert home["source"] == "default"
    assert (home["summary_at"], home["quiet_from"], home["quiet_until"]) == ("08:00", "23:00", "07:00")
