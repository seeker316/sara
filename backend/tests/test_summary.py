"""The morning summary (app.planner.summary): each person's day, said once in the morning by the
HMI (GET /announcements) or on request ("what's my day?"), in her words or plainly."""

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
    """Raj (college on weekdays, a reminder), Priya (her own reminder), and curd expiring today."""
    raj = client.post("/people", json={"name": full("Raj")}).json()
    priya = client.post("/people", json={"name": full("Priya")}).json()
    client.patch(f"/people/{priya['id']}", json={"morning_at": None})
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


def test_the_morning_summary_is_theirs_and_said_once(client, ai, clock, web):
    raj, _ = household(client)
    ai.persona = persona_answer("Good morning Raj! Light rain, carry an umbrella. Call mom at 6, and the curd "
                                "goes off today.")
    [said] = client.get("/announcements").json()
    assert (said["id"], said["kind"], said["person"]) == (f"m{raj['id']}-2026-12-31", "summary", "Raj")
    assert said["text"].startswith("Good morning Raj!") and said["speech_url"]
    lines = said["details"].splitlines()
    assert lines[0].startswith("Weather: Bengaluru now 24°C, light rain")
    assert "Reminders today: pay the bill at 12 pm (for everyone) and call mom at 6 pm." in lines
    assert "Your routine: college till 5 on weekdays (today is Thursday)." in lines
    assert "Expiring: Curd (today)." in lines
    assert "yoga" not in said["details"] and "guitar" not in said["details"]  # Priya's; not routine
    prompt = ai.persona_prompts[-1]
    assert "their day, from the home system" in prompt and "nobody spoke" in prompt
    assert client.get("/announcements").json() == [said] and len(ai.persona_prompts) == 1  # made once
    client.post(f"/announcements/{said['id']}/said")
    assert client.get("/announcements").json() == []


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


def test_when_her_words_fail_the_plain_summary_is_said(client, ai, clock, web):
    household(client)
    ai.persona = ProviderError("timed out")
    [said] = client.get("/announcements").json()
    assert said["text"].startswith("Good morning, Raj. Bengaluru now 24°C")
    assert "Reminders today:" in said["text"]


def test_whats_my_day_on_request(client, ai, clock, web):
    raj, _ = household(client)
    ai.persona = persona_answer("Rain today, Raj. College till 5, call mom at 6, and finish that curd.")
    body = tell(client, ai, "what's my day?", act("my_day", person="me"), person="Raj")
    assert body["reply"] == "Rain today, Raj. College till 5, call mom at 6, and finish that curd."
    assert "Your routine: college till 5 on weekdays" in body["details"]
    assert "their day, from the home system" in ai.persona_prompts[-1]


def test_the_time_of_the_summary_is_set_on_the_screen_or_by_voice(client, ai, clock, web, monkeypatch):
    raj = client.post("/people", json={"name": full("Raj")}).json()
    assert raj["morning_at"] == "08:00"  # on by default
    assert client.patch(f"/people/{raj['id']}", json={"morning_at": "7:15"}).json()["morning_at"] == "07:15"
    assert client.patch(f"/people/{raj['id']}", json={"morning_at": "13:00"}).status_code == 422
    assert client.patch(f"/people/{raj['id']}", json={}).status_code == 422
    renamed = client.patch(f"/people/{raj['id']}", json={"name": "Raj Verma"}).json()
    assert renamed["morning_at"] == "07:15"  # a rename leaves it
    ai.persona = ProviderError("off")
    body = tell(client, ai, "morning summary at 7 please", act("set_morning", person="me", when="07:00"),
                person="Raj")
    assert body["reply"] == "I'll give you your morning summary at 7 am." and not body["pending"]
    ai.persona = ProviderError("off")
    body = tell(client, ai, "stop the morning summary", act("set_morning", person="me", enabled=False), person="Raj")
    assert body["reply"] == "No more morning summaries for you."
    assert client.get("/people").json()[0]["morning_at"] is None
    client.post("/voice/undo")
    assert client.get("/people").json()[0]["morning_at"] == "07:00"


def test_a_reminder_in_her_words_keeps_what_it_is_about(client, ai, clock, web):
    raj = client.post("/people", json={"name": full("Raj")}).json()
    client.patch(f"/people/{raj['id']}", json={"morning_at": None})
    for text in ("call mom", "pay the electricity bill"):
        client.post("/reminders", json={"text": text, "person_id": raj["id"],
                                        "due_at": (NINE_AM + timedelta(minutes=1)).isoformat()})
    clock.move(minutes=2)
    ai.persona = [persona_answer("Raj! It's time, mummy ko call karo."), persona_answer("Hey Raj, time to relax!")]
    first, second = client.get("/announcements").json()
    assert first["text"] == "Raj! It's time, mummy ko call karo."
    assert second["text"] == "Raj, reminder: pay the electricity bill."  # hers lost the bill
    assert "nobody spoke: you're speaking up on your own" in ai.persona_prompts[0]
