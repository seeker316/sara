"""Getting to know someone: the short chat after "add Raj" (or "get to know me"), by voice and on
the screen; what it saves, undo, the recordings kept, and deleting the person."""

import os

import pytest

from helpers import FakeSource, ScriptedProvider, act, chat_answer, use_fakes, wav, full

FIRST = "What do you do: work, study, something else?"


@pytest.fixture
def ai(client, monkeypatch):
    from app.config import get_settings
    from app.main import app
    monkeypatch.setenv("SARA_PROFILE_CHAT", "true")
    get_settings.cache_clear()
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def text(client, said, person=None) -> dict:
    headers = {"X-Sara-Person": person} if person else {}
    response = client.post("/voice/text", json={"text": said}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def command(client, ai, action, said="something", person=None) -> dict:
    ai.command = {"actions": [act(**action)], "language": "en"}
    return text(client, said, person)


def person(client, name) -> int:
    return client.post("/people", json={"name": full(name)}).json()["id"]


def fact(topic, value):
    return {"topic": topic, "fact": value}


def test_adding_someone_by_voice_starts_a_chat_that_saves_answers(client, ai):
    asked = command(client, ai, {"kind": "add_person", "person": "Raj Sharma"}, "add Raj Sharma")
    assert asked["pending"] and asked["reply"] == "Add Raj Sharma to the household? Say yes or no."
    added = text(client, "yes")
    assert added["reply"] == (f"Added Raj Sharma to the household. Let's get to know you a little, Raj. {FIRST} "
                              "You can say skip, or stop, any time.")
    raj = client.get("/people").json()[0]["id"]

    # each answer: one model call (not the command model), saved, a reaction and the next question
    ai.chat = [
        chat_answer("Engineering, nice!", "What's your favourite food?",
                    facts=[fact("work", "studies engineering"), fact("routine", "college till 5 on weekdays")]),
        chat_answer("Yum!", "Are you more of a tea or coffee person?",
                    likes=[{"name": "rajma chawal", "brand": None, "liking": 2, "note": None}],
                    diet=[{"rule": "vegetarian", "strict": False}]),
    ]
    commands_before = len(ai.prompts)
    first = text(client, "I study engineering, college till 5")
    assert first["reply"] == "Engineering, nice! What's your favourite food?" and not first["pending"]
    assert len(ai.prompts) == commands_before and len(ai.chat_prompts) == 1
    prompt = ai.chat_prompts[0]
    assert f'SARA just asked: "{FIRST}"' in prompt and 'Raj said: "I study engineering, college till 5"' in prompt
    about = client.get(f"/people/{raj}/about").json()
    assert [(f["topic"], f["fact"], f["source"]) for f in about] == [
        ("work", "studies engineering", "chat"), ("routine", "college till 5 on weekdays", "chat")]

    # a diet rule asks first; the likes in the same answer are saved straight away
    second = text(client, "rajma chawal! and I'm vegetarian")
    assert second["pending"] and second["reply"] == "Yum! Note that you are vegetarian? Say yes or no."
    assert 'SARA: "What do you do: work, study, something else?" Raj: "I study engineering' in ai.chat_prompts[1]
    assert "About Raj: studies engineering; college till 5 on weekdays." in ai.chat_prompts[1]
    chat = client.get(f"/people/{raj}/chat").json()
    assert chat["pending"] and chat["question"] is None and chat["command_id"] == second["command_id"]
    yes = text(client, "yes")
    assert yes["reply"] == ("Noted: you are vegetarian. I won't pick anything that breaks it. "
                            "Are you more of a tea or coffee person?")
    rules = client.get("/preferences/rules").json()
    assert [(r["rule"], r["person_id"]) for r in rules] == [("vegetarian", raj)]
    loves = [p for p in client.get("/preferences").json() if p["category"] == "rajma chawal"]
    assert loves and loves[0]["liking"] == 2 and loves[0]["person_id"] == raj

    # skip needs no model, and asks about something not asked or answered yet
    skipped = text(client, "skip")
    assert skipped["reply"] == "Do you like cooking?"
    assert len(ai.chat_prompts) == 2
    done = text(client, "that's all")
    assert done["reply"] == ("Okay, let's stop here. Here's what I noted: studies engineering; college till 5 on "
                             "weekdays; loves rajma chawal; vegetarian. If anything's wrong, just tell me.")
    assert client.get(f"/people/{raj}/chat").status_code == 404

    # after the chat, commands go to the command model again
    ai.command = {"actions": [act("ask_list")], "language": "en"}
    text(client, "what's on the list?")
    assert len(ai.prompts) == commands_before + 1 and len(ai.chat_prompts) == 2
    summary = client.get("/preferences/summary", params={"person_id": raj}).json()["text"]
    assert "About Raj: studies engineering; college till 5 on weekdays." in summary


def test_the_chat_ends_after_enough_questions(client, ai, monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("SARA_PROFILE_CHAT_MAX_QUESTIONS", "2")
    get_settings.cache_clear()
    raj = person(client, "Raj")
    command(client, ai, {"kind": "get_to_know", "person": "Raj"}, "get to know Raj")
    ai.chat = [chat_answer("Cool.", "What's your favourite food?", facts=[fact("work", "works in a bank")]),
               chat_answer("Great choice!", "And tea or coffee?",
                           likes=[{"name": "dosa", "brand": None, "liking": 2, "note": None}])]
    assert text(client, "I work in a bank")["reply"] == "Cool. What's your favourite food?"
    assert "at most 1\n  more" in ai.chat_prompts[0] or "at most 1" in ai.chat_prompts[0]
    end = text(client, "dosa")["reply"]
    assert end == ("Great choice! Thanks, Raj! Here's what I noted: works in a bank; loves dosa. "
                   "If anything's wrong, just tell me.")
    assert client.get(f"/people/{raj}/chat").status_code == 404


def test_something_else_ends_the_chat_and_is_done_as_usual(client, ai):
    raj = person(client, "Raj")
    prateek = person(client, "Prateek")
    opened = command(client, ai, {"kind": "get_to_know", "person": "me"}, "get to know me", person="Raj")
    assert opened["reply"].startswith("Let's get to know you a little, Raj. What do you do")
    assert not opened["pending"]

    # not an answer: the chat ends and the command model does it (whoever the screen says is speaking)
    ai.chat = chat_answer(is_answer=False)
    ai.command = {"actions": [act("list_add", "bread")], "language": "en"}
    reply = text(client, "add bread to the list", person="Prateek")
    assert len(ai.chat_prompts) == 1 and "Bread" in reply["reply"]
    assert client.get(f"/people/{raj}/chat").status_code == 404
    assert 'SARA asked back' not in ai.prompts[-1]  # the chat question isn't an "earlier" question

    # "get to know me" needs to know who is speaking
    unknown = command(client, ai, {"kind": "get_to_know", "person": "me"}, "get to know me")
    assert unknown["reply"].startswith("Who should I get to know?")
    assert prateek


def test_screen_chat(client, ai):
    raj = person(client, "Raj")
    started = client.post(f"/people/{raj}/chat")
    assert started.status_code == 201, started.text
    body = started.json()
    assert body["question"] == FIRST and body["status"] == "open" and body["asked"] == 1
    assert body["max_questions"] == 8 and body["reply"].endswith("You can say skip, or stop, any time.")

    # typed into the card: always an answer
    ai.chat = chat_answer("Fun!", "What's your favourite food?", is_answer=False,
                          facts=[fact("hobby", "plays the guitar")])
    answered = client.post(f"/people/{raj}/chat/answer", json={"text": "I play guitar"}).json()
    assert answered["reply"] == "Fun! What's your favourite food?" and answered["noted"] == ["plays the guitar"]
    assert answered["question"] == "What's your favourite food?" and answered["asked"] == 2

    ai.chat = chat_answer("Careful then!", "Tea or coffee?", diet=[{"rule": "peanuts", "strict": True}])
    allergy = client.post(f"/people/{raj}/chat/answer", json={"text": "allergic to peanuts"}).json()
    assert allergy["pending"] and allergy["reply"] == "Careful then! Note that you are allergic to peanuts? Say yes or no."
    assert client.post(f"/people/{raj}/chat/answer", json={"text": "x"}).status_code == 409
    no = client.post(f"/voice/{allergy['command_id']}/cancel").json()
    assert no["reply"] == "Cancelled, nothing changed. Tea or coffee?"
    assert client.get("/preferences/rules").json() == []

    stopped = client.post(f"/people/{raj}/chat/stop").json()
    assert stopped["status"] == "stopped"
    assert stopped["reply"] == ("Okay, let's stop here. Here's what I noted: plays the guitar. "
                                "If anything's wrong, just tell me.")
    assert client.post(f"/people/{raj}/chat/stop").status_code == 404

    # facts by hand
    added = client.post(f"/people/{raj}/about", json={"fact": "Night owl.", "topic": "Routine"})
    assert added.status_code == 201 and added.json()["fact"] == "Night owl" and added.json()["topic"] == "routine"
    assert client.delete(f"/people/{raj}/about/{added.json()['id']}").status_code == 204
    assert [f["fact"] for f in client.get(f"/people/{raj}/about").json()] == ["plays the guitar"]


def test_undo_in_the_chat(client, ai):
    command(client, ai, {"kind": "add_person", "person": "Raj Sharma"}, "add Raj Sharma")
    text(client, "yes")
    ai.chat = chat_answer("Nice!", "What's your favourite food?", facts=[fact("hobby", "plays badminton")])
    text(client, "badminton")
    undone = text(client, "undo")
    assert undone["reply"] == "Undone: Noted about you: plays badminton. What's your favourite food?"
    raj = client.get("/people").json()[0]["id"]
    assert client.get(f"/people/{raj}/about").json() == []
    # undoing again takes Raj out, chat and all
    assert text(client, "undo")["reply"] == "Undone: Added Raj Sharma to the household."
    assert client.get("/people").json() == []


def test_voice_answers_are_kept_and_remembered_after_the_person_is_deleted(client, ai):
    from app.config import get_settings
    raj = person(client, "Raj")
    command(client, ai, {"kind": "get_to_know", "person": "Raj"}, "get to know Raj")
    ai.heard = {"text": "I play badminton on Sundays", "english": "I play badminton on Sundays", "language": "en"}
    ai.chat = chat_answer("Nice!", "What's your favourite food?", facts=[fact("hobby", "plays badminton on Sundays")])
    response = client.post("/voice", content=wav(2), headers={"Content-Type": "audio/wav"})
    assert response.status_code == 200, response.text
    assert response.json()["reply"] == "Nice! What's your favourite food?"

    samples = client.get(f"/people/{raj}/voice-samples").json()
    assert len(samples) == 1 and samples[0]["seconds"] == 2
    folder = get_settings().voice_samples_dir / str(raj)
    files = list(folder.iterdir())
    assert len(files) == 1 and files[0].suffix == ".wav"
    assert oct(os.stat(files[0]).st_mode & 0o777) == "0o600"
    assert oct(os.stat(folder).st_mode & 0o777) == "0o700"

    gone = client.delete(f"/people/{raj}").json()
    assert gone["remembered"] and gone["voice_samples_removed"] == 0 and gone["facts_removed"] == 0
    assert files[0].exists()  # SARA still remembers their voice, in case they come back


def test_a_recording_that_cant_be_kept_still_gets_its_reply(client, ai):
    from app.config import get_settings
    raj = person(client, "Raj")
    get_settings().voice_samples_dir.write_text("not a folder")  # as when SARA may not write there
    command(client, ai, {"kind": "get_to_know", "person": "Raj"}, "get to know Raj")
    ai.heard = {"text": "I play badminton on Sundays", "english": "I play badminton on Sundays", "language": "en"}
    ai.chat = chat_answer("Nice!", "What's your favourite food?", facts=[fact("hobby", "plays badminton on Sundays")])
    response = client.post("/voice", content=wav(2), headers={"Content-Type": "audio/wav"})
    assert response.status_code == 200, response.text
    assert response.json()["reply"] == "Nice! What's your favourite food?"
    assert client.get(f"/people/{raj}/voice-samples").json() == []
    assert [f["fact"] for f in client.get(f"/people/{raj}/about").json()] == ["plays badminton on Sundays"]


def test_facts_by_voice_outside_a_chat(client, ai):
    raj = person(client, "Raj")
    said = command(client, ai, {"kind": "note_fact", "note": "plays cricket on Sundays", "category": "hobby",
                                "person": "Raj"})
    assert not said["pending"] and said["reply"] == "Noted about Raj: plays cricket on Sundays."
    assert command(client, ai, {"kind": "note_fact", "note": "Plays cricket on Sundays.", "person": "Raj"})[
        "reply"] == "I already know that about Raj."
    asked = command(client, ai, {"kind": "forget_pref", "name": "cricket", "person": "Raj"})
    assert asked["pending"]
    assert text(client, "yes")["reply"] == "Forgot what I knew about plays cricket on Sundays."
    assert client.get(f"/people/{raj}/about").json() == []
    assert command(client, ai, {"kind": "undo"}, "undo")["reply"].startswith("Undone: Forgot")
    assert [f["fact"] for f in client.get(f"/people/{raj}/about").json()] == ["plays cricket on Sundays"]
