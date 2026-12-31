"""SARA's personality: replies said her way (and the guards that keep the plain one), her bond with
each person, her mood, flirting, tone of voice, and switching it off."""

import random
import time
from datetime import timedelta

import pytest
from helpers import FakeSource, ScriptedProvider, act, persona_answer, use_fakes, wav, full

from app.ai.base import ProviderError


@pytest.fixture
def ai(client, monkeypatch):
    from app.config import get_settings
    from app.main import app
    monkeypatch.setenv("SARA_PERSONALITY", "true")
    get_settings.cache_clear()
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def say(client, ai, said, *actions, person=None):
    ai.command = {"actions": list(actions) or [act("ask_list")], "language": "en"}
    headers = {"X-Sara-Person": person} if person else {}
    response = client.post("/voice/text", json={"text": said}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def person(client, name) -> int:
    return client.post("/people", json={"name": full(name)}).json()["id"]


def bond(client, pid) -> dict:
    return client.get(f"/people/{pid}/bond").json()


def test_the_reply_is_said_her_way_and_kept(client, ai, monkeypatch):
    from app.persona import voice
    monkeypatch.setattr(voice, "FACT_CHANCE", 1)  # the turn she may bring up what she knows
    raj = person(client, "Raj")
    ai.persona = persona_answer("Empty list, Raj! Fridge is living its minimalist era.", read=["playful"], play=4,
                                warmth=2, stance="Playful with Raj, keep it light.", style="short, jokey",
                                remember="likes cricket", mood="cheerful", strength=0.6)
    body = say(client, ai, "kya hai list mein, boss?", person="Raj")
    assert body["reply"] == "Empty list, Raj! Fridge is living its minimalist era."
    # the command keeps her words, and they are what is spoken
    command = client.get("/voice/history").json()[0]
    assert command["reply"] == body["reply"]
    assert client.get(body["speech_url"]).status_code == 200
    # what the model saw: who, what they said, the plain reply
    prompt = ai.persona_prompts[-1]
    assert "Talking to: Raj. You haven't talked before." in prompt
    assert 'They just said: "kya hai list mein, boss?"' in prompt
    assert 'The plain reply (correct, from the home system): "The shopping list is empty."' in prompt
    assert "how you want to be with this person from now on" in prompt  # the first talk: she decides
    # what she kept
    b = bond(client, raj)
    assert (b["play"], b["warmth"], b["talks"]) == (4, 2, 1)
    assert b["stance"] == "Playful with Raj, keep it light." and b["style"] == "short, jokey"
    assert (b["sara_mood"], b["sara_mood_strength"]) == ("cheerful", 0.6)
    assert "likes cricket" in [f["fact"] for f in client.get(f"/people/{raj}/about").json()]
    # next time she sees it all, and isn't asked to rethink the stance yet
    ai.persona = persona_answer("Still empty, champ.")
    say(client, ai, "list?", person="Raj")
    prompt = ai.persona_prompts[-1]
    assert "How you've decided to be with them: Playful with Raj, keep it light." in prompt
    assert "How they talk: short, jokey" in prompt and "likes cricket" in prompt
    assert 'They: "kya hai list mein, boss?" / You: "Empty list, Raj!' in prompt
    assert "Your mood: cheerful" in prompt
    assert '"stance": null' not in prompt and "- stance: null." in prompt


@pytest.mark.parametrize("hers, why", [
    ("Done! Added some milk.", "dropped a number"),
    ("Done, added 2 L of something.", "dropped the product"),
    ("Okay, I'll add 2 L of Milk.", "no longer asks"),
    ("Want 2 L of Milk? " + "really " * 60, "too long"),
])
def test_her_reply_is_dropped_when_it_loses_what_matters(client, ai, hers, why):
    ai.persona = persona_answer(hers)
    body = say(client, ai, "get milk", act("add_stock", "milk", amount=2, unit="l"))
    assert body["reply"] == "Add 2 L of Milk (new product)? Say yes or no.", why


def test_a_question_said_her_way_still_asks(client, ai):
    ai.persona = persona_answer("Ooh, 2 L of Milk (new product) coming up? Yes or no, my friend?")
    body = say(client, ai, "get milk", act("add_stock", "milk", amount=2, unit="l"))
    assert body["pending"] and body["reply"].startswith("Ooh, 2 L of Milk")
    ai.persona = persona_answer("Done: Added 2 L of Milk (new product). Enjoy!")
    yes = client.post("/voice/text", json={"text": "yes"}).json()
    assert yes["reply"] == "Done: Added 2 L of Milk (new product). Enjoy!"


def test_a_failing_or_slow_model_gives_the_plain_reply(client, ai, monkeypatch):
    ai.persona = ProviderError("down")
    assert say(client, ai, "list?")["reply"] == "The shopping list is empty."
    ai.persona = "not json"
    assert say(client, ai, "list?")["reply"] == "The shopping list is empty."
    monkeypatch.setenv("SARA_PERSONALITY_TIMEOUT", "0.05")
    from app.config import get_settings
    get_settings.cache_clear()
    slow = ai.generate

    def sleepy(prompt, images, schema):
        if "voice and personality" in prompt:
            time.sleep(0.3)
        return slow(prompt, images, schema)
    monkeypatch.setattr(ai, "generate", sleepy)
    ai.persona = persona_answer("Too late!")
    assert say(client, ai, "list?")["reply"] == "The shopping list is empty."


def test_switched_off_gives_plain_replies(client, ai, monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("SARA_PERSONALITY", "false")
    get_settings.cache_clear()
    assert say(client, ai, "list?")["reply"] == "The shopping list is empty."
    assert ai.persona_prompts == []


def test_a_hindi_reply_comes_with_its_spoken_words(client, ai):
    from app.main import app
    from app.ai.registry import get_registry
    from helpers import FakeSpeech
    registry = app.dependency_overrides[get_registry]()
    voices = list(registry.config.voices)  # a copy: the list is shared with other tests
    voices[0] = voices[0].model_copy(update={"languages": ["hi"]})
    registry.config.voices = voices
    ai.persona = persona_answer("List khaali hai, yaar.", spoken="लिस्ट खाली है, यार।")
    ai.command = {"actions": [act("ask_list")], "language": "hi"}
    body = client.post("/voice/text", json={"text": "list mein kya hai"}).json()
    assert body["reply"] == "List khaali hai, yaar."
    assert "in Hindi (in Devanagari script)" in ai.persona_prompts[-1]
    client.get(body["speech_url"])
    assert FakeSpeech.said[-1][1] == "लिस्ट खाली है, यार।"
    assert ai.said_in_prompts == []  # no separate translation


def test_rudeness_annoys_her_and_it_fades(client, ai):
    from app.db.models import Bond
    from app.db.session import get_engine
    from sqlmodel import Session, select
    raj = person(client, "Raj")
    ai.persona = persona_answer("Wow. Rude. The list is empty, figure out the rest yourself.",
                                read=["insulting"], annoyed=25, warmth=-30, mood="annoyed", strength=0.8)
    say(client, ai, "you useless machine, what's on the list", person="Raj")
    b = bond(client, raj)
    assert b["annoyed"] == 10 and b["warmth"] == -10  # one exchange moves each number at most 10
    # a big change: she rethinks how she is with him next time
    ai.persona = persona_answer("Empty.")
    say(client, ai, "list", person="Raj")
    assert "how you want to be with this person from now on" in ai.persona_prompts[-1]
    assert "Your mood: very annoyed" in ai.persona_prompts[-1]
    # six hours later half of it is gone
    with Session(get_engine()) as session:
        row = session.exec(select(Bond).where(Bond.person_id == raj)).one()
        row.annoyed_at = row.annoyed_at - timedelta(hours=6)
        session.add(row)
        session.commit()
    assert bond(client, raj)["annoyed"] == 5


def test_stance_is_rethought_soon_then_every_ten_talks_and_absence_is_noticed():
    from app.db.models import Bond, utcnow
    from app.persona import bond as bonds
    b = Bond(person_id=1)
    assert bonds.wants_stance(b)
    asked = []
    for talk in range(1, 33):
        bonds.change(b, {"warmth": 1})
        if bonds.wants_stance(b):
            asked.append(talk)
            bonds.set_stance(b, f"Note {talk}.")
    assert asked == [1, 3, 6, 12, 22, 32]  # the first talk, sooner early on, then every ten
    b.last_talk_at = utcnow() - timedelta(days=4)
    assert bonds.away_days(b) == 4
    b.last_talk_at = utcnow() - timedelta(days=1)
    assert bonds.away_days(b) is None
    # numbers stay within -100..100
    for _ in range(30):
        bonds.change(b, {"warmth": 50})
    assert b.warmth == 100


def test_small_talk_is_answered_as_herself(client, ai):
    ai.persona = persona_answer("Black holes eating and getting bigger? Same as me with your compliments.", play=4)
    ai.command = {"actions": [act("talk", note="chat")], "language": "en"}
    body = client.post("/voice/text", json={"text": "did you know black holes grow when they eat?"}).json()
    assert body["reply"].startswith("Black holes eating")
    prompt = ai.persona_prompts[-1]
    assert "they are just talking to you" in prompt and "At most about 60 words" in prompt
    # nothing to keep, but still not too long: then the fallback line, never "can't do that yet"
    ai.persona = persona_answer("word " * 75)
    body = client.post("/voice/text", json={"text": "tell me a story"}).json()
    assert body["reply"] == "My brain's lagging a bit, say that again?"


def test_flirting_she_plays_along_more_the_closer_you_are():
    from app.db.models import Bond
    from app.persona import bond as bonds
    stranger, close, annoyed = Bond(), Bond(warmth=90, flirt=80), Bond(warmth=90, flirt=80, annoyed=90)
    assert bonds.flirt_chance(stranger) == pytest.approx(0.15)
    assert bonds.flirt_chance(close, "happy") > 0.75
    assert bonds.flirt_chance(annoyed, "annoyed") < 0.3
    rng = random.Random(7)
    along = sum(bonds.plays_along(close, "happy", rng) for _ in range(200))
    rng = random.Random(7)
    assert sum(bonds.plays_along(stranger, "content", rng) for _ in range(200)) < along / 3


def test_the_dice_reach_the_prompt(client, ai, monkeypatch):
    from app.persona import bond as bonds
    monkeypatch.setattr(bonds, "plays_along", lambda *a, **k: True)
    say(client, ai, "hey cutie, what's on the list")
    assert "If they flirt, this time play along" in ai.persona_prompts[-1]
    monkeypatch.setattr(bonds, "plays_along", lambda *a, **k: False)
    say(client, ai, "hey cutie, what's on the list")
    assert "If they flirt, this time dodge it playfully" in ai.persona_prompts[-1]


def test_her_mood_fades_back_to_content(client):
    from app.db.models import utcnow
    from app.db.session import get_engine
    from app.persona import bond as bonds
    from sqlmodel import Session
    with Session(get_engine()) as session:
        bonds.set_mood(session, "hurt", 0.8)
        assert bonds.mood_of(session) == ("hurt", 0.8)
        assert bonds.mood_of(session, utcnow() + timedelta(hours=1))[0] == "hurt"
        assert bonds.mood_of(session, utcnow() + timedelta(hours=3)) == ("content", 0.0)


def test_tone_of_voice_reaches_her(client, ai):
    raj = person(client, "Raj")
    ai.heard = {"text": "what's on the list", "english": "what's on the list", "language": "en", "tone": "tired"}
    ai.command = {"actions": [act("ask_list")], "language": "en"}
    response = client.post("/voice", content=wav(1), headers={"Content-Type": "audio/wav", "X-Sara-Person": "Raj"})
    assert response.status_code == 200, response.text
    assert '(their voice sounded tired)' in ai.persona_prompts[-1]
    assert bond(client, raj)["talks"] == 1


def test_screen_buttons_are_answered_her_way_too(client, ai):
    ai.persona = persona_answer("2 L of Milk (new product)? Yes or no?")
    body = say(client, ai, "get milk", act("add_stock", "milk", amount=2, unit="l"))
    ai.persona = persona_answer("Done! Added 2 L of Milk (new product).")
    done = client.post(f"/voice/{body['command_id']}/confirm").json()
    assert done["reply"] == "Done! Added 2 L of Milk (new product)."
    assert ai.persona_prompts[-1].count("(tapped yes on the screen)") == 1


def test_her_bond_goes_with_the_person_and_cant_be_reset(client, ai):
    raj = person(client, "Raj")
    ai.persona = persona_answer(warmth=5)
    say(client, ai, "list?", person="Raj")
    assert bond(client, raj)["warmth"] == 5
    assert client.delete(f"/people/{raj}/bond").status_code == 405  # only how she's treated changes it
    assert bond(client, raj)["talks"] == 1
    assert client.delete(f"/people/{raj}").status_code == 200
    from app.db.models import Bond
    from app.db.session import get_engine
    from sqlmodel import Session, select
    with Session(get_engine()) as session:
        assert session.exec(select(Bond).where(Bond.person_id == raj)).all() == []


def test_the_prompt_stays_small(client, ai):
    for i in range(5):
        person(client, f"P{i}")
    raj = person(client, "Raj")
    for i in range(8):
        client.post(f"/people/{raj}/about", json={"topic": "other", "fact": f"fact number {i} about a hobby"})
    ai.persona = persona_answer("Here you go, Raj: the list is empty. " + "Truly. " * 5)
    for _ in range(4):
        say(client, ai, "what's on the list, and tell me something nice " * 3, person="Raj")
    assert len(ai.persona_prompts[-1]) < 6500, len(ai.persona_prompts[-1])


def test_a_small_number_may_be_said_as_a_word():
    from app.persona.voice import keeps_facts
    assert keeps_facts("Add Milk (2 l)? Say yes or no.", "Two litres of milk, yes or no?", ["Milk"], True) is None
    assert keeps_facts("Add Milk (2 l)? Say yes or no.", "Some milk, yes or no?", ["Milk"], True) == "dropped 2"


def test_she_holds_a_grudge_against_someone_rude():
    from app.db.models import Bond
    from app.persona import bond as bonds
    assert bonds.heat(Bond()) == ""
    assert "still annoyed" in bonds.heat(Bond(annoyed=20))
    assert "fed up" in bonds.heat(Bond(annoyed=45)) and "fed up" in bonds.heat(Bond(warmth=-50))


def test_she_answers_in_the_language_spoken_just_now(client, ai):
    """English gets English even after Hinglish talk; Hindi or Hinglish gets Hinglish."""
    ai.command = {"actions": [act("ask_list")], "language": "hi-en"}
    client.post("/voice/text", json={"text": "list mein kya hai"})
    assert "in Hinglish (Hindi in Latin letters), because they spoke Hindi or Hinglish just now" in \
        ai.persona_prompts[-1]
    say(client, ai, "what's on the list?")
    assert "in English, because they spoke English just now (whatever was spoken earlier)" in ai.persona_prompts[-1]
    ai.command = {"actions": [act("ask_list")]}  # not known
    client.post("/voice/text", json={"text": "list"})
    assert "your way, in English or Hinglish." in ai.persona_prompts[-1]


def test_she_brings_up_what_she_knows_only_now_and_then(client, ai, monkeypatch):
    """She sees a fact only when they touch its topic or ask about themselves, else rarely, and
    not again soon after (no poker in every reply)."""
    from app.persona import voice
    raj = person(client, "Raj")
    client.post(f"/people/{raj}/about", json={"fact": "likes playing poker", "topic": "hobby"})
    client.post(f"/people/{raj}/about", json={"fact": "works as a nurse", "topic": "work"})
    monkeypatch.setattr(voice, "FACT_CHANCE", 0)
    say(client, ai, "list?", person="Raj")
    prompt = ai.persona_prompts[-1]
    assert "What you know about them: nothing to bring up this time\n" in prompt and "poker" not in prompt
    say(client, ai, "poker tonight, what's on the list?", person="Raj")
    assert "likes playing poker (they brought this up: use it if it helps)" in ai.persona_prompts[-1]
    assert "nurse" not in ai.persona_prompts[-1]
    say(client, ai, "what do you know about me?", person="Raj")
    assert "works as a nurse; likes playing poker (they asked about themselves" in ai.persona_prompts[-1]
    # the rare turn she may: one thing...
    monkeypatch.setattr(voice, "FACT_CHANCE", 1)
    monkeypatch.setattr(voice.random, "choice", lambda facts: facts[-1])
    ai.persona = persona_answer("Empty list, Raj. Poker night instead?")
    say(client, ai, "list?", person="Raj")
    assert "What you know about them: likes playing poker (you may bring this up once" in ai.persona_prompts[-1]
    # ...but not what she has just talked about: the other one, and poker named to be left alone
    ai.persona = persona_answer("Still empty.")
    say(client, ai, "list?", person="Raj")
    assert "What you know about them: works as a nurse (you may" in ai.persona_prompts[-1]
    monkeypatch.setattr(voice, "FACT_CHANCE", 0)
    say(client, ai, "list?", person="Raj")
    prompt = ai.persona_prompts[-1]
    assert ("nothing to bring up this time. You've talked about this lately, so leave it and anything to do "
            "with it alone (no jokes about it either) unless they bring it up: likes playing poker") in prompt
    # talk about poker is left out of the earlier talk she sees, his own too; the rest stays
    assert "Poker night instead?" not in prompt and "poker tonight" not in prompt
    assert 'You: "Still empty."' in prompt
    # and the same thing in other words isn't kept twice
    ai.persona = persona_answer("Still empty.", remember="plays poker on Fridays")
    say(client, ai, "list?", person="Raj")
    assert sorted(f["fact"] for f in client.get(f"/people/{raj}/about").json()) == \
        ["likes playing poker", "works as a nurse"]
