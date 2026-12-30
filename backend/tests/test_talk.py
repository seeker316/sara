"""SARA talks: greetings, chat and questions answered as herself, lookups, her name alone, and the
small fixes from the real history (who lives here, list amounts, emptying the stock)."""

import httpx
import pytest
from helpers import FakeSource, ScriptedProvider, act, persona_answer, use_fakes, full

from app.ai.base import ProviderError
from test_lookup import FakeWeb


@pytest.fixture
def plain(client):
    """The scripted model, with SARA's personality off (plain replies)."""
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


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


@pytest.fixture
def web(monkeypatch):
    from app import lookup
    fake = FakeWeb()
    monkeypatch.setattr(lookup, "transport", httpx.MockTransport(fake))
    lookup.clear_caches()
    return fake


def tell(client, model, text, *actions, person=None) -> dict:
    model.command = {"actions": list(actions), "language": "en"}
    response = client.post("/voice/text", json={"text": text}, headers={"X-Sara-Person": person} if person else {})
    assert response.status_code == 200, response.text
    return response.json()


def test_a_greeting_is_answered_as_herself(client, ai):
    client.post("/people", json={"name": full("Raj")})
    ai.persona = persona_answer("Raj! Back already? Missed me?", warmth=2)
    body = tell(client, ai, "kaisi ho Sara", act("talk", note="greeting"), person="Raj")
    assert body["reply"] == "Raj! Back already? Missed me?"
    prompt = ai.persona_prompts[-1]
    assert "they greeted you" in prompt and "At most about 60 words" in prompt
    assert "Now: " in prompt and "at home in Bengaluru" in prompt
    assert body["listening"] is True  # she asked something back


def test_when_her_reply_fails_she_still_answers(client, ai):
    for note, line in (("greeting", "Haan, bolo? I'm here."), ("question", "My brain's lagging a bit, ask me again?")):
        ai.persona = ProviderError("timed out")
        assert tell(client, ai, "hello", act("talk", note=note))["reply"] == line
    ai.persona = ProviderError("timed out")
    assert tell(client, ai, "lights on", act("cant_do", note="I can't control the lights yet"))["reply"] == \
        "I can't control the lights yet."
    ai.persona = ProviderError("timed out")
    assert tell(client, ai, "hmm blah", act("unclear"))["reply"] == "Sorry, I didn't catch that. Say it again?"
    assert all("can't do that yet" not in c["reply"] for c in client.get("/voice/history").json())


def test_talk_waits_longer_for_her(client, ai, monkeypatch):
    from app.persona import voice as persona
    waits = []
    real_submit = persona._pool.submit

    class Spy:
        def __init__(self, future):
            self.future = future

        def result(self, timeout=None):
            waits.append(timeout)
            return self.future.result(timeout=timeout)

    monkeypatch.setattr(persona._pool, "submit", lambda *a, **k: Spy(real_submit(*a, **k)))
    tell(client, ai, "hi", act("talk", note="greeting"))
    tell(client, ai, "list?", act("ask_list"))
    assert waits == [8, 5]


def test_a_question_can_have_more_for_the_screen(client, ai):
    answer = persona_answer("Khichdi is easy: rice, moong dal, turmeric, three whistles, then a ghee and jeera "
                            "tadka. Twenty minutes, and better than ordering again.")
    answer["more"] = "1. Wash half a cup each of rice and moong dal.\n2. Pressure cook with 3 cups of water..."
    ai.persona = answer
    body = tell(client, ai, "how do I make khichdi?", act("talk", note="question"))
    assert body["reply"].startswith("Khichdi is easy") and body["details"].startswith("1. Wash")
    assert "a fuller answer for the screen" in ai.persona_prompts[-1]
    # more than 60 words (and the 10 allowed over) is too long to say: the fallback line
    ai.persona = persona_answer("word " * 75)
    assert tell(client, ai, "explain the universe", act("talk", note="question"))["reply"] == \
        "My brain's lagging a bit, ask me again?"


def test_only_her_name_needs_no_model(client, ai):
    from app.commands.act import NAME_ANSWERS
    replies = [tell(client, ai, said) for said in ("Hey SARA", "sara", "OK Sara!")]
    assert all(r["reply"] in NAME_ANSWERS and r["listening"] for r in replies)
    assert len({r["reply"] for r in replies}) == 3  # a different line each time
    assert ai.prompts == [] and ai.persona_prompts == []  # no model at all
    assert client.get("/settings").json()["voice"]["source"] != "set"  # "sara" never switches the voice
    # and "Haan, bolo?" isn't a question that the next command has to answer
    tell(client, ai, "add milk to the list", act("list_add", "milk"))
    assert "SARA asked back" not in ai.prompts[-1]


def test_the_weather(client, ai, web):
    ai.persona = persona_answer("Tomorrow's pleasant, 17 to 28 degrees, only a 10% chance of rain. Go out!")
    body = tell(client, ai, "kal mausam kaisa rahega?", act("weather", period_days=1))
    assert body["reply"].startswith("Tomorrow's pleasant")
    assert "Bengaluru tomorrow: 17 to 28°C, partly cloudy, 10% chance of rain." in ai.persona_prompts[-1]
    # dropping the numbers isn't allowed: the plain line instead
    ai.persona = persona_answer("Lovely weather tomorrow!")
    assert tell(client, ai, "weather in Pune", act("weather", "Pune"))["reply"] == \
        "Pune now 24°C, light rain; today 19 to 27°C, light rain, 60% chance of rain."


def test_weather_follows_the_home_city(client, plain, web):
    client.put("/home", json={"place": "Pune"})
    assert tell(client, plain, "will it rain?", act("weather"))["reply"].startswith("Pune now")
    assert tell(client, plain, "weather in Atlantis", act("weather", "Atlantis"))["reply"] == \
        "I couldn't find a place called Atlantis."
    web.down = True
    from app import lookup
    lookup.clear_caches()
    assert tell(client, plain, "weather?", act("weather"))["reply"] == "I couldn't check the weather just now."


def test_looking_something_up(client, ai, web):
    ai.persona = persona_answer("Sundar Pichai runs Google and Alphabet, a Madurai boy who made it big.")
    body = tell(client, ai, "who is Sundar Pichai?", act("look_up", "Sundar Pichai"))
    assert body["reply"].startswith("Sundar Pichai runs Google")
    assert "Sundar Pichai: Sundar Pichai is an Indian-born American business executive." in ai.persona_prompts[-1]
    assert "Answer from this only" in ai.persona_prompts[-1]
    ai.persona = ProviderError("down")  # her reply fails: the first sentence found
    assert tell(client, ai, "who is Sundar Pichai?", act("look_up", "Sundar Pichai"))["reply"] == \
        "Sundar Pichai is an Indian-born American business executive."
    ai.persona = ProviderError("down")
    assert tell(client, ai, "what is qwxz?", act("look_up", "qwxz"))["reply"] == "I couldn't find anything about qwxz."
    assert "looking it up found nothing" in ai.persona_prompts[-1]


def test_cut_off_requests_are_asked_about_and_finished(client, plain):
    asked = tell(client, plain, "can we add a new user", act("unclear", note="What's their name"))
    assert asked["reply"] == "Sorry, I missed part of that. What's their name?" and asked["listening"]
    tell(client, plain, "Dhanush Raj", act("add_person", person="Dhanush Raj"))
    assert 'SARA asked back: "Sorry, I missed part of that. What\'s their name?"' in plain.prompts[-1]


def test_follow_ups_see_the_recent_conversation(client, plain):
    tell(client, plain, "what's on the list?", act("ask_list"))
    tell(client, plain, "aur kal?", act("talk", note="question"))
    prompt = plain.prompts[-1]
    assert "Just before (oldest first):" in prompt and 'They: "what\'s on the list?"' in prompt
    # her chat questions aren't requests to finish
    tell(client, plain, "hi", act("talk", note="greeting"))
    tell(client, plain, "add milk", act("list_add", "milk"))
    assert "SARA asked back" not in plain.prompts[-1]


def test_chat_around_a_change_isnt_said(client, plain):
    body = tell(client, plain, "hi Sara, add milk to the list", act("talk", note="greeting"), act("list_add", "milk"))
    assert body["reply"] == "Add Milk to the shopping list? Say yes or no."


def test_who_lives_here(client, plain):
    assert tell(client, plain, "who's here?", act("ask_people"))["reply"].startswith("Nobody is in the household yet")
    for name in ("Raj", "Prateek"):
        client.post("/people", json={"name": full(name)})
    assert tell(client, plain, "who all are there?", act("ask_people"))["reply"] == "Prateek and Raj live here, 2 people."


def test_changing_an_amount_on_the_list(client, plain):
    tell(client, plain, "add 2 apples to the list", act("list_add", "apples", amount=2, unit="pcs"))
    client.post("/voice/text", json={"text": "yes"})
    body = tell(client, plain, "make the apples 5", act("list_add", "apples", amount=5, unit="pcs"))
    assert body["reply"] == "Change Apples on the list to 5 pcs? Say yes or no."
    assert client.post("/voice/text", json={"text": "yes"}).json()["reply"] == "Apples on the shopping list is now 5 pcs."
    assert [e["quantity_note"] for e in client.get("/shopping").json()] == ["5 pcs"]
    assert client.post("/voice/undo").status_code == 200
    assert [e["quantity_note"] for e in client.get("/shopping").json()] == ["2 pcs"]
    same = tell(client, plain, "add 2 apples", act("list_add", "apples", amount=2, unit="pcs"))
    assert same["reply"] == "Apples (2 pcs) is already on the shopping list."


def test_emptying_the_stock_always_asks_and_can_be_undone(client, plain, toothpaste, monkeypatch):
    from app.config import get_settings
    added = client.post("/inventory/lots", json={"product_id": toothpaste["id"], "amount": 150, "unit": "g"})
    assert added.status_code == 201, added.text
    monkeypatch.setenv("SARA_VOICE_CONFIRM", "false")  # even without confirming changes, this asks
    get_settings.cache_clear()
    body = tell(client, plain, "clear the whole inventory", act("clear_stock"))
    assert body["pending"] and body["reply"] == \
        "This removes Colgate Toothpaste from the stock. Empty the whole stock? Say yes or no."
    assert client.post("/voice/text", json={"text": "yes"}).json()["reply"] == \
        "Removed everything from the stock (Colgate Toothpaste)."
    assert client.get("/inventory").json() == []
    client.post("/voice/undo")
    assert [line["name"] for line in client.get("/inventory").json()] == ["Toothpaste"]
    assert tell(client, plain, "clear it", act("clear_stock"))["pending"]
    client.post("/voice/text", json={"text": "no"})
    assert [line["name"] for line in client.get("/inventory").json()] == ["Toothpaste"]


def test_chat_leaves_a_question_waiting(client, plain):
    asked = tell(client, plain, "add milk to the list", act("list_add", "milk"))
    assert asked["pending"]
    tell(client, plain, "kaisi ho?", act("talk", note="greeting"))
    done = client.post("/voice/text", json={"text": "yes"}).json()
    assert done["reply"] == "Added Milk to the shopping list." and done["command_id"] == asked["command_id"]


def test_talk_kinds_even_when_the_model_writes_their_words(client, plain):
    assert tell(client, plain, "what is 2+2?", act("talk", note="what is 2+2?"))["reply"] == \
        "My brain's lagging a bit, ask me again?"
    body = tell(client, plain, "you're sweet, give me 1000 bucks", act("talk", note="you're sweet"),
                act("cant_do", note="I can't give money"))
    assert body["reply"] == "I can't give money."
