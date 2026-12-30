"""Reminders (app.planner): set by voice or on the screen, said by the HMI when due
(GET /announcements), moved on when they repeat, and told later when they were missed."""

from datetime import datetime, timedelta

import pytest
from helpers import FakeSource, ScriptedProvider, act, full, use_fakes
from sqlmodel import Session, select

NINE_AM = datetime(2026, 12, 31, 9, 0).astimezone()  # a Thursday


@pytest.fixture
def clock(monkeypatch):
    """SARA's local time, moved on by the test."""
    from app.planner import reminders

    class Clock:
        at = NINE_AM

        def move(self, **delta):
            self.at += timedelta(**delta)

    clock = Clock()
    monkeypatch.setattr(reminders, "now", lambda: clock.at)
    return clock


@pytest.fixture
def plain(client):
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def tell(client, model, text, *actions, person=None) -> dict:
    model.command = {"actions": list(actions), "language": "en"}
    response = client.post("/voice/text", json={"text": text}, headers={"X-Sara-Person": person} if person else {})
    assert response.status_code == 200, response.text
    return response.json()


def raj(client) -> dict:
    return client.post("/people", json={"name": full("Raj")}).json()


def test_a_reminder_by_voice_is_confirmed_kept_and_undone(client, plain, clock):
    raj(client)
    body = tell(client, plain, "remind me to call mom at 6",
                act("remind", "call mom", person="me", when="2026-12-31T18:00"), person="Raj")
    assert body["pending"] and body["reply"] == "Remind you to call mom at 6 pm today? Say yes or no."
    assert client.get("/reminders").json() == []  # nothing until yes
    assert tell(client, plain, "yes", person="Raj")["reply"] == "I'll remind you to call mom at 6 pm today."
    [saved] = client.get("/reminders").json()
    assert (saved["text"], saved["person"], saved["when"], saved["repeat"]) == ("call mom", "Raj", "at 6 pm today",
                                                                              "none")
    assert "It is now Thursday 31 December 2026, 9 am." in plain.prompts[0]
    assert client.post("/voice/undo").json()["reply"].startswith("Undone")
    assert client.get("/reminders").json() == []


def test_what_a_reminder_needs_is_asked_for(client, plain, clock):
    raj(client)
    body = tell(client, plain, "remind me to call mom", act("remind", "call mom", person="me"), person="Raj")
    assert body["reply"] == "When should I remind you to call mom?" and body["listening"]
    body = tell(client, plain, "remind me to call mom at 6", act("remind", "call mom", person="me", when="18:00"))
    assert body["reply"].startswith("Who should I remind to call mom?")  # nobody known on the shared screen
    assert client.get("/reminders").json() == []


def test_times_that_have_passed_mean_the_next_time(client, plain, clock, monkeypatch):
    monkeypatch.setenv("SARA_VOICE_CONFIRM", "false")
    from app.config import get_settings
    get_settings.cache_clear()
    raj(client)
    said = tell(client, plain, "remind Raj to take vitamins at 8",
                act("remind", "take vitamins", person="Raj", when="2026-12-31T08:00"))
    assert said["reply"] == "I'll remind Raj to take vitamins at 8 am tomorrow."
    said = tell(client, plain, "remind us at 7 pm to lock the door", act("remind", "lock the door", when="19:00"))
    assert said["reply"] == "I'll remind everyone to lock the door at 7 pm today."
    said = tell(client, plain, "every weekday at 9 remind Raj about the gym",
                act("remind", "go to the gym", person="Raj", when="2027-01-02T09:00", repeat="weekdays"))
    assert said["reply"] == "I'll remind Raj to go to the gym every weekday at 9 am."
    gym = next(r for r in client.get("/reminders").json() if r["text"] == "go to the gym")
    assert datetime.fromisoformat(gym["due_at"]).astimezone().weekday() == 0  # Saturday the 2nd → Monday
    said = tell(client, plain, "remind Raj to take my vitamins at 10",
                act("remind", "take my vitamins", person="Raj", when="10:00"))
    assert said["reply"] == "I'll remind Raj to take your vitamins at 10 am today."  # said to them
    assert tell(client, plain, "remind Raj", act("remind", "x", person="Raj", when="2026-12-20T09:00"))["reply"] \
        .startswith("That time has passed.")


def test_due_reminders_are_announced_once(client, plain, clock):
    person = raj(client)
    added = client.post("/reminders", json={"text": "call mom", "person_id": person["id"],
                                            "due_at": (NINE_AM + timedelta(minutes=5)).isoformat()})
    assert added.status_code == 201, added.text
    client.patch(f"/people/{person['id']}", json={"morning_at": None})  # only the reminder here
    assert client.get("/announcements").json() == []
    clock.move(minutes=6)
    [said] = client.get("/announcements").json()
    assert (said["id"], said["kind"], said["person"], said["text"]) == (f"r{added.json()['id']}", "reminder", "Raj",
                                                                       "Raj, reminder: call mom.")
    assert said["speech_url"]
    assert client.get("/announcements").json() == [said]  # until the HMI says it was said
    assert client.post(f"/announcements/{said['id']}/said").status_code == 204
    assert client.get("/announcements").json() == []
    [kept] = client.get("/reminders?all=true").json()
    assert kept["status"] == "said" and client.get("/reminders").json() == []


def test_repeating_reminders_move_on(client, plain, clock):
    added = client.post("/reminders", json={"text": "water the plants", "repeat": "daily",
                                            "due_at": (NINE_AM + timedelta(minutes=1)).isoformat()}).json()
    clock.move(minutes=2)
    [said] = client.get("/announcements").json()
    assert said["text"] == "Everyone, reminder: water the plants."
    client.post(f"/announcements/{said['id']}/said")
    client.post(f"/announcements/{said['id']}/said")  # twice: still just the next day
    [again] = client.get("/reminders").json()
    assert again["id"] == added["id"] and again["status"] == "open" and again["when"] == "every day at 9:01 am"
    assert datetime.fromisoformat(again["due_at"]).astimezone().date().day == 1


def test_a_missed_reminder_is_told_the_next_time_they_talk(client, plain, clock):
    person = raj(client)
    client.patch(f"/people/{person['id']}", json={"morning_at": None})
    client.post("/reminders", json={"text": "call mom", "person_id": person["id"],
                                    "due_at": (NINE_AM + timedelta(hours=1)).isoformat()})
    clock.move(hours=3, minutes=1)  # not said within 2 hours (the HMI was off)
    assert client.get("/announcements").json() == []
    assert client.get("/reminders?all=true").json()[0]["status"] == "missed"
    stranger = tell(client, plain, "hi", act("talk", note="greeting"))
    assert "missed" not in stranger["reply"]  # not theirs
    body = tell(client, plain, "hi", act("talk", note="greeting"), person="Raj")
    assert body["reply"].startswith("You missed a reminder: call mom (10 am). ")
    assert "missed" not in tell(client, plain, "hi", act("talk", note="greeting"), person="Raj")["reply"]


def test_reminders_asked_about_done_and_cancelled_by_voice(client, plain, clock, monkeypatch):
    person = raj(client)
    priya = client.post("/people", json={"name": full("Priya")}).json()
    for text, whom, minutes in (("call mom", person["id"], 60), ("go to the gym", person["id"], 120),
                                ("pay the bill", None, 30), ("yoga class", priya["id"], 90)):
        client.post("/reminders", json={"text": text, "person_id": whom,
                                        "due_at": (NINE_AM + timedelta(minutes=minutes)).isoformat()})
    body = tell(client, plain, "what are my reminders?", act("ask_reminders", person="me"), person="Raj")
    assert body["reply"] == ("Your reminders: pay the bill at 9:30 am today (for everyone), call mom at 10 am today, "
                             "go to the gym at 11 am today.")
    body = tell(client, plain, "I've called mom", act("forget_reminder", "call mom", enabled=True), person="Raj")
    assert body["reply"] == "Nice, call mom is done." and not body["pending"]
    body = tell(client, plain, "cancel the gym reminder", act("forget_reminder", "gym", enabled=False), person="Raj")
    assert body["pending"] and body["reply"] == "Cancel the reminder to go to the gym? Say yes or no."
    tell(client, plain, "yes", person="Raj")
    left = [r["text"] for r in client.get(f"/reminders?person={person['id']}").json()]
    assert left == ["pay the bill"]
    client.post("/voice/undo")
    assert [r["text"] for r in client.get(f"/reminders?person={person['id']}").json()] == ["pay the bill",
                                                                                          "go to the gym"]


def test_reminders_go_with_the_person_and_with_restore_defaults(client, plain, clock):
    from app.db.models import Reminder
    from app.db.session import get_engine
    from app.reset.clear import restore_defaults
    person = raj(client)
    for whom in (person["id"], None):
        client.post("/reminders", json={"text": "call mom", "person_id": whom,
                                        "due_at": (NINE_AM + timedelta(hours=1)).isoformat()})
    assert client.delete(f"/people/{person['id']}").status_code == 200
    [left] = client.get("/reminders").json()
    assert left["person_id"] is None
    with Session(get_engine()) as session:
        assert restore_defaults(session)["reminders"] == 1
        assert session.exec(select(Reminder)).all() == []


def test_the_screen_edits_reminders(client, plain, clock):
    added = client.post("/reminders", json={"text": "call mom", "due_at": "2026-12-31T18:00"}).json()
    assert added["when"] == "at 6 pm today"  # a time without a zone is local
    assert client.post("/reminders", json={"text": "x", "due_at": "2026-12-30T18:00"}).status_code == 422
    changed = client.patch(f"/reminders/{added['id']}", json={"text": "call dad", "due_at": "2027-01-01T07:30"}).json()
    assert (changed["text"], changed["when"]) == ("call dad", "at 7:30 am tomorrow")
    assert client.patch(f"/reminders/{added['id']}", json={"status": "cancelled"}).json()["status"] == "cancelled"
    assert client.delete(f"/reminders/{added['id']}").status_code == 204
    assert client.get("/reminders?all=true").json() == []
