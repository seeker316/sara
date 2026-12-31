"""The morning summaries (app.planner.summary): each person's day on their first talk of the
morning (or right after their first command, through GET /announcements), the household's at a
set time, and "what's my day?" on request; in her words or plainly."""

from datetime import date, timedelta

import pytest
from helpers import FakeSource, ScriptedProvider, act, full, persona_answer, use_fakes

from app.ai.base import ProviderError
from test_lookup import FakeWeb  # noqa: F401 (the web fixture uses it)
from test_lookup import web  # noqa: F401
from test_reminders import NINE_AM, clock, tell  # noqa: F401


@pytest.fixture
def ai(client, monkeypatch):
    """The scripted model, with her personality on."""
    from app.config import get_settings
    from app.main import app
    monkeypatch.setenv("SARA_PERSONALITY", "true")
    get_settings.cache_clear()
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def household(client):
    """Raj (college on weekdays, a reminder), Priya (her own reminder), a reminder for everyone,
    and curd expiring today. The household summary is off unless a test turns it on."""
    client.put("/home", json={"summary_at": None})
    raj = client.post("/people", json={"name": full("Raj")}).json()
    priya = client.post("/people", json={"name": full("Priya")}).json()
    client.post(f"/people/{raj['id']}/about", json={"fact": "college till 5 on weekdays", "topic": "work"})
    client.post(f"/people/{raj['id']}/about", json={"fact": "plays the guitar", "topic": "hobby"})
    for text, whom, hours in (("call mom", raj["id"], 9), ("yoga class", priya["id"], 2), ("pay the bill", None, 3)):
        client.post("/reminders", json={"text": text, "person_id": whom,
                                        "due_at": (NINE_AM + timedelta(hours=hours)).isoformat()})
    product = client.post("/products", json={"name": "Curd", "base_unit": "g", "package_size": "400 g"}).json()
    lot = client.post("/inventory/lots", json={"product_id": product["id"], "amount": 400, "unit": "g",
                                               "expires_on": NINE_AM.date().isoformat()})
    assert lot.status_code == 201, lot.text
    return raj, priya


def test_their_first_greeting_of_the_morning_is_their_summary(client, ai, clock, web):
    raj, _ = household(client)
    ai.persona = persona_answer("Good morning Raj! Light rain, carry an umbrella. Call mom at 6, and the curd "
                                "goes off today.")
    body = tell(client, ai, "good morning Sara", act("talk", note="greeting"), person="Raj")
    assert body["reply"].startswith("Good morning Raj! Light rain")
    lines = body["details"].splitlines()
    assert lines[0].startswith("Weather: Bengaluru now 24°C, light rain")
    assert "Reminders today: pay the bill at 12 pm (for everyone) and call mom at 6 pm." in lines
    assert "Your routine: college till 5 on weekdays (today is Thursday)." in lines
    assert "Expiring: Curd (today)." in lines
    assert "yoga" not in body["details"] and "guitar" not in body["details"]  # Priya's; not routine
    assert "their first words to you this morning" in ai.persona_prompts[-1]
    ai.persona = persona_answer("Hi again, Raj!")
    again = tell(client, ai, "hi", act("talk", note="greeting"), person="Raj")
    assert again["reply"] == "Hi again, Raj!" and again["details"] is None  # once a day
    assert client.get("/announcements").json() == []


def test_after_a_first_command_the_summary_comes_next(client, ai, clock, web):
    raj, _ = household(client)
    ai.persona = persona_answer("Added Bread to the shopping list.")
    tell(client, ai, "add bread to the list", act("list_add", "bread"), person="Raj")
    tell(client, ai, "yes", person="Raj")
    ai.persona = persona_answer("Morning Raj! Rain today, call mom at 6, and eat that curd.")
    [said] = client.get("/announcements").json()
    assert (said["id"], said["kind"], said["person"]) == (f"m{raj['id']}-2026-12-31", "summary", "Raj")
    assert said["text"] == "Morning Raj! Rain today, call mom at 6, and eat that curd."
    assert "nobody spoke" in ai.persona_prompts[-1]
    assert client.get("/announcements").json() == [said]  # made once
    client.post(f"/announcements/{said['id']}/said")
    assert client.get("/announcements").json() == []
    history = client.get("/voice/history").json()
    assert history[0]["source"] == "announcement" and history[0]["reply"] == said["text"]


def test_no_personal_summary_for_an_unknown_speaker_or_out_of_time(client, ai, clock, web):
    raj, _ = household(client)
    ai.persona = persona_answer("Hey there!")
    assert tell(client, ai, "hello", act("talk", note="greeting"))["details"] is None  # who's that?
    client.patch(f"/people/{raj['id']}", json={"morning_at": "10:00"})
    assert tell(client, ai, "hello", act("talk", note="greeting"), person="Raj")["details"] is None  # too early
    clock.move(hours=1)
    ai.persona = persona_answer("Morning, Raj!")
    assert tell(client, ai, "hello", act("talk", note="greeting"), person="Raj")["details"]  # now


def test_the_summary_waits_for_their_time_and_stops_at_noon(client, ai, clock, web):
    from app.db.models import Person
    from app.planner import summary
    person = Person(name="Raj Sharma", first_name="Raj", morning_at="07:30")
    for hour, minute, due in ((7, 29, False), (7, 30, True), (11, 59, True), (12, 0, False)):
        assert summary.morning_due(person, NINE_AM.replace(hour=hour, minute=minute)) is due
    person.morning_said_on = date(2026, 12, 31)
    assert not summary.morning_due(person, NINE_AM)
    person.morning_at = None
    assert not summary.morning_due(person, NINE_AM.replace(day=30))


def test_the_household_summary_at_its_time(client, ai, clock, web):
    household(client)
    client.put("/home", json={"summary_at": "08:30"})
    assert client.get("/home").json()["summary_at"] == "08:30"
    ai.persona = ProviderError("timed out")
    [said] = client.get("/announcements").json()
    assert (said["id"], said["kind"], said["person"]) == ("h-2026-12-31", "household", None)
    assert said["text"].startswith("Good morning, everyone. Bengaluru now 24°C")
    assert "pay the bill" in said["details"] and "call mom" not in said["details"]  # nothing personal
    assert "yoga" not in said["details"] and "Curd" in said["details"]
    client.post(f"/announcements/{said['id']}/said")
    assert client.get("/announcements").json() == []
    clock.move(days=1, hours=2)  # 11 am the next day: past its 2 hours
    assert client.get("/announcements").json() == []


def test_whats_my_day_on_request(client, ai, clock, web):
    raj, _ = household(client)
    ai.persona = persona_answer("Rain today, Raj. College till 5, call mom at 6, and finish that curd.")
    body = tell(client, ai, "what's my day?", act("my_day", person="me"), person="Raj")
    assert body["reply"] == "Rain today, Raj. College till 5, call mom at 6, and finish that curd."
    assert "Your routine: college till 5 on weekdays" in body["details"]
    assert "their day, from the home system" in ai.persona_prompts[-1]
    ai.persona = persona_answer("Hi Raj!")
    assert tell(client, ai, "hi", act("talk", note="greeting"), person="Raj")["details"] is None  # had it


def test_the_time_of_the_summary_is_set_on_the_screen_or_by_voice(client, ai, clock, web, monkeypatch):
    raj = client.post("/people", json={"name": full("Raj")}).json()
    assert raj["morning_at"] == "05:00"  # on by default, from 5 am
    assert client.patch(f"/people/{raj['id']}", json={"morning_at": "7:15"}).json()["morning_at"] == "07:15"
    assert client.patch(f"/people/{raj['id']}", json={"morning_at": "13:00"}).status_code == 422
    assert client.patch(f"/people/{raj['id']}", json={}).status_code == 422
    renamed = client.patch(f"/people/{raj['id']}", json={"name": "Raj Verma"}).json()
    assert renamed["morning_at"] == "07:15"  # a rename leaves it
    ai.persona = ProviderError("off")
    body = tell(client, ai, "morning summary from 7 please", act("set_morning", person="me", when="07:00"),
                person="Raj")
    assert body["reply"] == "I'll give you your morning summary the first time you talk to me after 7 am."
    ai.persona = ProviderError("off")
    body = tell(client, ai, "stop the morning summary", act("set_morning", person="me", enabled=False), person="Raj")
    assert body["reply"] == "No more morning summaries for you."
    assert client.get("/people").json()[0]["morning_at"] is None
    client.post("/voice/undo")
    assert client.get("/people").json()[0]["morning_at"] == "07:00"


def test_a_reminder_in_her_words_keeps_what_it_is_about(client, ai, clock, web):
    raj = client.post("/people", json={"name": full("Raj")}).json()
    client.put("/home", json={"summary_at": None})
    for text in ("call mom", "pay the electricity bill"):
        client.post("/reminders", json={"text": text, "person_id": raj["id"],
                                        "due_at": (NINE_AM + timedelta(minutes=1)).isoformat()})
    clock.move(minutes=2)
    ai.persona = [persona_answer("Raj! It's time, mummy ko call karo."), persona_answer("Hey Raj, time to relax!")]
    first, second = client.get("/announcements").json()
    assert first["text"] == "Raj! It's time, mummy ko call karo." and first["listening"] is True
    assert second["text"] == "Raj, reminder: pay the electricity bill."  # hers lost the bill
    assert "nobody spoke: you're speaking up on your own" in ai.persona_prompts[0]


def test_quiet_hours_on_the_screen(client, ai, clock):
    assert client.get("/home").json()["quiet_from"] == "23:00"
    body = client.put("/home", json={"quiet_from": "22:30", "quiet_until": "06:30"}).json()
    assert (body["quiet_from"], body["quiet_until"]) == ("22:30", "06:30")
    assert client.put("/home", json={"quiet_from": "22:30"}).status_code == 422  # both together
    off = client.put("/home", json={"quiet_from": None, "quiet_until": None}).json()
    assert off["quiet_from"] is None and off["quiet_until"] is None
