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


def only_reminders(client, *people) -> None:
    """No household summary and no morning summaries for these people: only reminders are said."""
    client.put("/home", json={"summary_at": None})
    for person in people:
        client.patch(f"/people/{person['id']}", json={"morning_at": None})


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
    only_reminders(client, person)
    assert client.get("/announcements").json() == []
    clock.move(minutes=6)
    [said] = client.get("/announcements").json()
    assert (said["id"], said["kind"], said["person"], said["text"]) == (f"r{added.json()['id']}", "reminder", "Raj",
                                                                       "Raj, reminder: call mom.")
    assert said["speech_url"] and said["listening"]  # the mic stays open for "baad mein"
    assert client.get("/announcements").json() == [said]  # until the HMI says it was said
    assert client.post(f"/announcements/{said['id']}/said").status_code == 204
    assert client.get("/announcements").json() == []
    [kept] = client.get("/reminders?all=true").json()
    assert kept["status"] == "said" and client.get("/reminders").json() == []
    [logged] = client.get("/voice/history").json()  # in the conversation, for what's said next
    assert (logged["source"], logged["reply"]) == ("announcement", "Raj, reminder: call mom.")


def test_repeating_reminders_move_on(client, plain, clock):
    only_reminders(client)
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
    only_reminders(client, person)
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


# ---------- round 2: snooze, changes, repeats, important ones, quiet hours, buying ----------

def say_due(client, clock, **delta) -> dict:
    """Move the clock on, take the one announcement due and tell SARA it was said."""
    clock.move(**delta)
    [said] = client.get("/announcements").json()
    assert client.post(f"/announcements/{said['id']}/said").status_code == 204
    return said


def test_baad_mein_after_a_reminder_gives_it_again_later(client, plain, clock):
    person = raj(client)
    only_reminders(client, person)
    client.post("/reminders", json={"text": "call mom", "person_id": person["id"],
                                    "due_at": (NINE_AM + timedelta(minutes=5)).isoformat()})
    say_due(client, clock, minutes=6)
    body = tell(client, plain, "baad mein", act("snooze"), person="Raj")
    assert body["reply"] == "Okay, I'll remind you to call mom again at 9:16 am today." and not body["pending"]
    assert [r["when"] for r in client.get("/reminders").json()] == ["at 9:16 am today"]
    clock.move(minutes=10)
    assert client.get("/announcements").json()[0]["text"] == "Raj, reminder: call mom."
    client.post("/voice/undo")
    assert client.get("/reminders?all=true").json()[0]["status"] == "said"
    body = tell(client, plain, "remind me about calling mom at 11", act("snooze", "calling mom", when="11:00"),
                person="Raj")  # named: still the one just said
    assert body["reply"] == "Okay, I'll remind you to call mom again at 11 am today."
    client.post("/people", json={"name": full("Priya")})
    body = tell(client, plain, "baad mein", act("snooze"), person="Priya")
    assert body["reply"] == "Which reminder should I give you later?"  # Raj's, not hers


def test_putting_off_a_repeating_reminder_keeps_its_repeat(client, plain, clock):
    only_reminders(client)
    client.post("/reminders", json={"text": "water the plants", "repeat": "daily",
                                    "due_at": (NINE_AM + timedelta(minutes=1)).isoformat()})
    say_due(client, clock, minutes=2)
    body = tell(client, plain, "half an hour later", act("snooze", when="2026-12-31T09:32"))
    assert body["reply"] == "Okay, I'll remind you to water the plants again at 9:32 am today."
    whens = sorted((r["repeat"], r["when"]) for r in client.get("/reminders").json())
    assert whens == [("daily", "every day at 9:01 am"), ("none", "at 9:32 am today")]
    client.post("/voice/undo")
    assert [r["repeat"] for r in client.get("/reminders").json()] == ["daily"]


def test_nothing_to_put_off(client, plain, clock):
    raj(client)
    body = tell(client, plain, "baad mein", act("snooze"), person="Raj")
    assert body["reply"] == "Which reminder should I give you later?"


def test_a_reminder_is_moved_or_made_to_repeat_by_voice(client, plain, clock):
    person = raj(client)
    client.post("/reminders", json={"text": "go to the gym", "person_id": person["id"],
                                    "due_at": (NINE_AM + timedelta(hours=2)).isoformat()})
    body = tell(client, plain, "move the gym reminder to 8 pm",
                act("change_reminder", "gym", when="2026-12-31T20:00"), person="Raj")
    assert body["pending"] and body["reply"] == "Make the reminder to go to the gym at 8 pm today? Say yes or no."
    assert tell(client, plain, "yes", person="Raj")["reply"] == "The reminder to go to the gym is now at 8 pm today."
    body = tell(client, plain, "make it every Monday and Thursday", act("change_reminder", "gym", repeat="mon,thu"),
                person="Raj")
    assert body["reply"] == "Make the reminder to go to the gym every Monday and Thursday at 8 pm? Say yes or no."
    tell(client, plain, "yes", person="Raj")
    [gym] = client.get("/reminders").json()
    assert (gym["repeat"], gym["when"]) == ("mon,thu", "every Monday and Thursday at 8 pm")
    client.post("/voice/undo")
    [gym] = client.get("/reminders").json()
    assert (gym["repeat"], gym["when"]) == ("none", "at 8 pm today")
    body = tell(client, plain, "change the gym reminder", act("change_reminder", "gym"), person="Raj")
    assert body["reply"] == "What should I change the reminder to go to the gym to?"


def test_more_ways_to_repeat():
    from app.planner.reminders import following, valid_repeat, when_words
    at = datetime(2027, 1, 31, 9, 0).astimezone()
    assert following(at, "monthly", 31).day == 28  # February has no 31st
    assert following(following(at, "monthly", 31), "monthly", 31).date().isoformat() == "2027-03-31"
    leap = datetime(2028, 2, 29, 9, 0).astimezone()
    assert following(leap, "yearly", 29).date().isoformat() == "2029-02-28"
    assert following(following(leap, "yearly", 29), "yearly", 29).date().isoformat() == "2030-02-28"
    assert valid_repeat("Thursday and monday") == "mon,thu" and valid_repeat("WEEKDAYS") == "weekdays"
    assert valid_repeat("fortnightly") is None and valid_repeat("") is None
    thursday = NINE_AM.replace(hour=19)
    assert following(thursday, "mon,thu").date().isoformat() == "2027-01-04"
    assert following(following(thursday, "mon,thu"), "mon,thu").date().isoformat() == "2027-01-07"
    assert when_words(NINE_AM, "monthly", anchor_day=5) == "every month on the 5th at 9 am"
    assert when_words(NINE_AM, "monthly", anchor_day=22) == "every month on the 22nd at 9 am"
    assert when_words(NINE_AM.replace(month=3, day=5), "yearly") == "every year on 5 March at 9 am"
    assert when_words(thursday, "mon,thu") == "every Monday and Thursday at 7 pm"
    assert when_words(thursday, "sat") == "every Saturday at 7 pm"


def test_monthly_and_yearly_reminders_by_voice(client, plain, clock, monkeypatch):
    monkeypatch.setenv("SARA_VOICE_CONFIRM", "false")
    from app.config import get_settings
    get_settings.cache_clear()
    said = tell(client, plain, "every month on the 5th remind us to pay rent",
                act("remind", "pay rent", when="2026-12-05T10:00", repeat="monthly"))
    assert said["reply"] == "I'll remind everyone to pay rent every month on the 5th at 10 am."
    said = tell(client, plain, "every month on the 31st at 8 remind us to pay the EMI",
                act("remind", "pay the EMI", when="2026-12-31T08:00", repeat="monthly"))
    assert said["reply"] == "I'll remind everyone to pay the EMI every month on the 31st at 8 am."
    tell(client, plain, "remind us of mom's birthday every year on 5 March",
         act("remind", "wish mom happy birthday", when="2027-03-05T09:00", repeat="yearly"))
    dates = {r["text"]: r["due_at"][:10] for r in client.get("/reminders").json()}
    assert dates == {"pay rent": "2027-01-05", "pay the EMI": "2027-01-31", "wish mom happy birthday": "2027-03-05"}
    said = tell(client, plain, "on the 5th remind us to pay the maid",
                act("remind", "pay the maid", when="2027-01-05T09:00".replace("09:00", f"{NINE_AM:%H:%M}"),
                    repeat="monthly"))
    assert said["reply"].endswith("every month on the 5th at 9 am.")
    clock.move(minutes=41)
    said = tell(client, plain, "every month on the 5th remind us to pay the cook",
                act("remind", "pay the cook", when="2027-01-05T09:41", repeat="monthly"))
    assert said["reply"] == "I'll remind everyone to pay the cook every month on the 5th at 9 am."  # not "now"


def test_her_words_dont_turn_a_time_round():
    from app.persona.voice import keeps_facts
    plain = "Remind you to take your medicine at 9 am today? Say yes or no."
    assert keeps_facts(plain, "Medicine at 9 pm today, okay? Yes or no?", [], True) == "changed a time"
    assert keeps_facts(plain, "Medicine at 9 am today, okay? Yes or no?", [], True) is None


def test_haan_after_is_it_done_marks_it_done(client, plain, clock):
    person = raj(client)
    only_reminders(client, person)
    client.post("/reminders", json={"text": "take your medicine", "person_id": person["id"], "important": True,
                                    "due_at": (NINE_AM + timedelta(minutes=1)).isoformat()})
    say_due(client, clock, minutes=1)
    assert say_due(client, clock, minutes=20)["text"].endswith("Is it done?")
    body = tell(client, plain, "haan le li", act("confirm"), person="Raj")
    assert body["reply"] == "Nice, take your medicine is done."
    clock.move(minutes=25)
    assert client.get("/announcements").json() == []
    assert tell(client, plain, "yes", act("confirm"), person="Raj")["reply"] == "There's nothing waiting for a yes or no."


def test_an_important_reminder_asks_again_until_done(client, plain, clock):
    from app.planner.reminders import MAX_NAGS
    person = raj(client)
    only_reminders(client, person)
    body = tell(client, plain, "remind me to take my medicine at 9:05, it's important",
                act("remind", "take my medicine", person="me", when="09:05", strict=True), person="Raj")
    assert body["reply"] == ("Remind you to take your medicine at 9:05 am today, and keep asking until it's done? "
                             "Say yes or no.")
    tell(client, plain, "yes", person="Raj")
    assert client.get("/reminders").json()[0]["important"] is True
    assert say_due(client, clock, minutes=5)["text"] == "Raj, reminder: take your medicine."
    clock.move(minutes=19)
    assert client.get("/announcements").json() == []  # not yet
    for _ in range(MAX_NAGS):  # asked again every 20 minutes
        again = say_due(client, clock, minutes=1 if _ == 0 else 20)
        assert again["text"] == "Raj, asking again: take your medicine. Is it done?" and again["listening"]
    assert "(not done yet)" in tell(client, plain, "my reminders?", act("ask_reminders", person="me"),
                                    person="Raj")["reply"]
    clock.move(minutes=20)
    assert client.get("/announcements").json() == []  # asked enough: missed, and told
    assert client.get("/reminders?all=true").json()[0]["status"] == "missed"
    body = tell(client, plain, "hi", act("talk", note="greeting"), person="Raj")
    assert body["reply"].startswith("You missed a reminder: take your medicine (9:05 am).")


def test_le_li_stops_the_asking(client, plain, clock):
    person = raj(client)
    only_reminders(client, person)
    for text, repeat in (("take your medicine", "none"), ("take your vitamins", "daily")):
        client.post("/reminders", json={"text": text, "person_id": person["id"], "repeat": repeat,
                                        "important": True, "due_at": (NINE_AM + timedelta(minutes=5)).isoformat()})
    clock.move(minutes=5)
    for said in client.get("/announcements").json():
        client.post(f"/announcements/{said['id']}/said")
    body = tell(client, plain, "le li", act("forget_reminder", "medicine", enabled=True), person="Raj")
    assert body["reply"] == "Nice, take your medicine is done."
    body = tell(client, plain, "vitamins bhi le li", act("forget_reminder", "vitamins", enabled=True), person="Raj")
    assert body["reply"] == "Done. I'll remind you again every day at 9:05 am."
    clock.move(minutes=30)
    assert client.get("/announcements").json() == []
    [vitamins] = client.get("/reminders").json()
    assert vitamins["status"] == "open" and vitamins["due_at"][:10] == "2027-01-01"


def test_the_screen_marks_an_important_one_done(client, plain, clock):
    only_reminders(client)
    added = client.post("/reminders", json={"text": "pay the bill", "important": True,
                                            "due_at": (NINE_AM + timedelta(minutes=1)).isoformat()}).json()
    assert added["important"] is True
    say_due(client, clock, minutes=1)
    assert client.patch(f"/reminders/{added['id']}", json={"status": "done"}).json()["status"] == "done"
    clock.move(minutes=25)
    assert client.get("/announcements").json() == []


def test_quiet_hours_hold_back_all_but_what_was_set_for_then(client, plain, clock):
    only_reminders(client)
    client.put("/home", json={"summary_at": "06:00"})
    for text, hour, minute, important in (("lock the door", 22, 50, True), ("watch the fireworks", 23, 59, False)):
        client.post("/reminders", json={"text": text, "important": important,
                                        "due_at": NINE_AM.replace(hour=hour, minute=minute).isoformat()})
    assert say_due(client, clock, hours=13, minutes=50)["text"] == "Everyone, reminder: lock the door."
    clock.move(minutes=25)  # 23:15, in quiet hours: not asked again
    assert client.get("/announcements").json() == []
    assert say_due(client, clock, minutes=44)["text"] == "Everyone, reminder: watch the fireworks."  # set for then
    clock.move(hours=6, minutes=31)  # 06:30: quiet till 7, the household summary waits
    assert client.get("/announcements").json() == []
    clock.move(minutes=30)
    [household] = client.get("/announcements").json()
    assert household["kind"] == "household"
    status = {r["text"]: r["status"] for r in client.get("/reminders?all=true").json()}
    assert status == {"lock the door": "missed", "watch the fireworks": "said"}  # not asked again by morning
    client.put("/home", json={"quiet_from": None, "quiet_until": None})
    assert client.get("/home").json()["quiet_from"] is None


def test_a_reminder_held_back_in_quiet_hours_past_its_time_is_not_said_late(client, plain, clock):
    only_reminders(client)
    client.post("/reminders", json={"text": "take the cake out", "due_at": NINE_AM.replace(hour=23, minute=30).isoformat()})
    clock.move(hours=14, minutes=36)  # 23:36: the HMI was busy
    assert client.get("/announcements").json() == []


def test_remind_me_to_buy_milk_also_lists_it(client, plain, clock):
    raj(client)
    body = tell(client, plain, "remind me to buy milk at 6", act("remind", "buy milk", person="me", when="18:00"),
                person="Raj")
    assert body["pending"] and "remind you to buy milk at 6 pm today" in body["reply"].lower()
    assert "Milk to the shopping list" in body["reply"]
    tell(client, plain, "yes", person="Raj")
    assert [e["name"] for e in client.get("/shopping").json()] == ["Milk"]
    assert [r["text"] for r in client.get("/reminders").json()] == ["buy milk"]
    client.post("/voice/undo")
    assert client.get("/shopping").json() == [] and client.get("/reminders").json() == []
    body = tell(client, plain, "remind me to buy milk at 6",
                act("remind", "buy milk", person="me", when="18:00"), act("list_add", "milk"), person="Raj")
    assert body["reply"].count("Milk") == 1  # the model listed it already: not twice


def test_the_household_summary_and_quiet_hours_on_the_screen(client, plain, clock):
    home = client.get("/home").json()
    assert (home["summary_at"], home["quiet_from"], home["quiet_until"]) == ("08:00", "23:00", "07:00")
    assert client.put("/home", json={"summary_at": "25:00"}).status_code == 422
    assert client.put("/home", json={"quiet_from": "nine", "quiet_until": "07:00"}).status_code == 422
    assert client.put("/home", json={"summary_at": "7:30"}).json()["summary_at"] == "07:30"
    assert client.get("/home").json()["place"] == home["place"]  # untouched
