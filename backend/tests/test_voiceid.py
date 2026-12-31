"""Knowing who is talking from their voice (app.voiceid), with a stand-in speaker model: each test
recording is a fixed voiceprint. Sure → the voice wins over the picker; unsure and it matters →
SARA asks who it was, then does it as them; prints are learnt, capped, and go with the person."""

from datetime import timedelta

import numpy as np
import pytest
from helpers import FakeSource, ScriptedProvider, act, full, use_fakes, wav
from sqlmodel import Session, select

from test_lookup import FakeWeb  # noqa: F401 (the web fixture uses it)
from test_lookup import web  # noqa: F401
from test_reminders import clock  # noqa: F401

DIM = 16


def _unit(vector) -> np.ndarray:
    vector = np.asarray(vector, dtype=np.float32)
    return vector / np.linalg.norm(vector)


def _axis(i: int) -> np.ndarray:
    v = np.zeros(DIM, dtype=np.float32)
    v[i] = 1
    return v


VOICES = {"Raj": _axis(0), "Priya": _axis(1), "Amit": _axis(2)}


class Voices:
    """The stand-in speaker model: recordings made here have the voiceprint they were made with."""

    def __init__(self):
        self.prints: dict[bytes, np.ndarray] = {}
        self.count = 0
        self.rng = np.random.default_rng(7)

    def record(self, vector, seconds: float = 2.0) -> bytes:
        self.count += 1
        audio = wav(seconds, frequency=200 + self.count)  # a different recording each time
        self.prints[audio] = _unit(vector)
        return audio

    def of(self, name: str) -> bytes:
        """A recording in someone's voice (a little different each time)."""
        return self.record(VOICES[name] + 0.15 * self.rng.standard_normal(DIM))

    def between(self, *names: str) -> bytes:
        """A recording that sounds like them all about equally (a cold, a far mic), the first a
        touch more."""
        return self.record(sum((1 - 0.1 * i) * VOICES[n] for i, n in enumerate(names)))

    def a_bit_like(self, name: str) -> bytes:
        """It sounds somewhat like them, but not enough to be sure."""
        return self.record(0.42 * VOICES[name] + 0.9 * _axis(9))

    def stranger(self) -> bytes:
        return self.record(_axis(12))

    def embed(self, audio: bytes):
        return self.prints.get(audio)


@pytest.fixture
def voices(monkeypatch):
    from app.voiceid import engine
    model = Voices()
    monkeypatch.setattr(engine, "model_name", lambda: "fake.onnx")
    monkeypatch.setattr(engine, "embed", model.embed)
    return model


@pytest.fixture
def ai(client):
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def person(client, name: str) -> dict:
    return client.post("/people", json={"name": full(name)}).json()


def enrol(client, voices: Voices, *names: str) -> dict[str, dict]:
    """Each of them reads three sentences for "learn my voice"."""
    found = {}
    for name in names:
        found[name] = person(client, name)
        for _ in range(3):
            learnt = client.post(f"/people/{found[name]['id']}/voice", content=voices.of(name),
                                 headers={"Content-Type": "audio/wav"})
            assert learnt.status_code == 200 and learnt.json()["kept"], learnt.text
    return found


def say(client, ai, audio: bytes, heard: str, *actions, picker=None) -> dict:
    ai.heard = {"text": heard, "english": heard, "language": "en"}
    ai.command = {"actions": list(actions), "language": "en"}
    headers = {"Content-Type": "audio/wav"} | ({"X-Sara-Person": picker} if picker else {})
    response = client.post("/voice", content=audio, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def db() -> Session:
    from app.db.session import get_engine
    return Session(get_engine())


def prints_of(person_id=None, former_id=None, source=None) -> int:
    from app.db.models import Voiceprint
    with db() as session:
        query = select(Voiceprint).where(Voiceprint.person_id == person_id) if former_id is None else \
            select(Voiceprint).where(Voiceprint.former_id == former_id)
        rows = session.exec(query).all()
    return len([r for r in rows if source is None or r.source == source])


REMIND = act("remind", "call mom", person="me", when="18:00")


# ---------- without a speaker model ----------

def test_without_a_speaker_model_everything_is_as_before(client, ai):
    raj = person(client, "Raj")
    voice = client.get(f"/people/{raj['id']}/voice").json()
    assert voice["enabled"] is False and voice["prints"] == 0 and len(voice["sentences"]) == 5
    assert client.post(f"/people/{raj['id']}/voice", content=wav(2)).status_code == 409
    body = say(client, ai, wav(2), "add milk", act("list_add", "milk"), picker="Raj")
    assert body["speaker"] == {"id": raj["id"], "name": "Raj Sharma", "first_name": "Raj", "how": "picker",
                               "sure": None}
    assert say(client, ai, wav(2), "add milk", act("list_add", "milk"))["speaker"] is None


# ---------- learn my voice ----------

def test_learn_my_voice(client, ai, voices):
    found = enrol(client, voices, "Raj", "Priya")
    raj = found["Raj"]["id"]
    voice = client.get(f"/people/{raj}/voice").json()
    assert (voice["enabled"], voice["prints"], voice["enough"]) == (True, 3, True)
    assert len(client.get(f"/people/{raj}/voice-samples").json()) == 3  # kept on the box, like chat answers
    other = client.post(f"/people/{raj}/voice", content=voices.of("Priya")).json()
    assert other["kept"] is False and other["sounds_like"] == "Priya" and other["prints"] == 3
    short = client.post(f"/people/{raj}/voice", content=wav(0.5)).json()  # the model makes no print of it
    assert short["kept"] is False and short["sounds_like"] is None
    assert client.post(f"/people/{raj}/voice", content=b"not audio").status_code == 422


# ---------- who it is ----------

def test_a_voice_she_is_sure_of_wins_over_the_picker(client, ai, voices, monkeypatch):
    found = enrol(client, voices, "Raj", "Priya")
    body = say(client, ai, voices.of("Raj"), "remind me to call mom at 6", REMIND, picker="Priya")
    assert body["speaker"]["first_name"] == "Raj" and body["speaker"]["how"] == "voice"
    assert body["speaker"]["sure"] > 0.7
    assert body["reply"] == "Remind you to call mom at 6 pm today? Say yes or no."
    say(client, ai, voices.of("Raj"), "yes")
    assert client.get("/reminders").json()[0]["person"] == "Raj"
    assert prints_of(found["Raj"]["id"], source="command") == 1  # only the "yes": the picker disagreed before


def test_learning_only_when_sure_and_the_picker_agrees(client, ai, voices):
    found = enrol(client, voices, "Raj", "Priya")
    raj, priya = found["Raj"]["id"], found["Priya"]["id"]
    say(client, ai, voices.of("Raj"), "add milk", act("list_add", "milk"), picker="Priya")  # disagrees: not learnt
    assert prints_of(raj, source="command") == 0
    say(client, ai, voices.of("Raj"), "add bread", act("list_add", "bread"), picker="Raj")
    say(client, ai, voices.of("Raj"), "add eggs", act("list_add", "eggs"))  # no picker
    assert prints_of(raj, source="command") == 2
    say(client, ai, voices.between("Raj", "Priya"), "add jam", act("list_add", "jam"), picker="Priya")
    assert prints_of(priya, source="command") == 0  # unsure: the picker decides, nothing learnt


def test_unsure_the_picker_decides(client, ai, voices):
    enrol(client, voices, "Raj", "Priya")
    body = say(client, ai, voices.between("Raj", "Priya"), "remind me to call mom", REMIND, picker="Priya")
    assert body["speaker"]["first_name"] == "Priya" and body["speaker"]["how"] == "picker"
    assert body["reply"] == "Remind you to call mom at 6 pm today? Say yes or no."


def test_unsure_and_it_matters_she_asks_then_does_it_as_them(client, ai, voices):
    found = enrol(client, voices, "Raj", "Priya")
    body = say(client, ai, voices.between("Raj", "Priya"), "remind me to call mom at 6", REMIND)
    assert body["reply"] == "Sorry, I couldn't quite tell who that was. Raj or Priya?"
    assert (body["yes_means"], body["no_means"], body["listening"]) == ("Raj", "Priya", True)
    assert body["speaker"] is None and client.get("/reminders").json() == []
    body = say(client, ai, voices.between("Raj", "Priya"), "Priya")  # still unsure of the voice: the name says
    assert body["reply"] == "Remind you to call mom at 6 pm today? Say yes or no."
    assert body["speaker"]["first_name"] == "Priya" and body["speaker"]["how"] == "asked"
    say(client, ai, voices.of("Priya"), "yes")
    assert client.get("/reminders").json()[0]["person"] == "Priya"
    assert prints_of(found["Priya"]["id"], source="asked") == 2  # the asked-about recording and the answer


def test_the_names_are_the_buttons(client, ai, voices):
    enrol(client, voices, "Raj", "Priya")
    asked = say(client, ai, voices.between("Raj", "Priya"), "remind me to call mom", REMIND)
    tapped = client.post(f"/voice/{asked['command_id']}/cancel").json()  # the second button: Priya
    assert tapped["reply"] == "Remind you to call mom at 6 pm today? Say yes or no."
    say(client, ai, voices.of("Priya"), "yes")
    assert client.get("/reminders").json()[0]["person"] == "Priya"


def test_a_typed_name_answers_too(client, ai, voices):
    enrol(client, voices, "Raj", "Priya")
    say(client, ai, voices.between("Raj", "Priya"), "remind me to call mom", REMIND)
    typed = client.post("/voice/text", json={"text": "it's Raj"}).json()
    assert typed["reply"] == "Remind you to call mom at 6 pm today? Say yes or no."
    assert typed["speaker"]["how"] == "asked"


def test_she_doesnt_ask_when_it_doesnt_matter(client, ai, voices):
    enrol(client, voices, "Raj", "Priya")
    body = say(client, ai, voices.between("Raj", "Priya"), "add milk", act("list_add", "milk"))
    assert body["reply"] == "Add Milk to the shopping list? Say yes or no." and body["speaker"] is None


def test_only_what_needs_them_waits(client, ai, voices, monkeypatch):
    monkeypatch.setenv("SARA_VOICE_CONFIRM", "false")
    from app.config import get_settings
    get_settings.cache_clear()
    enrol(client, voices, "Raj", "Priya")
    body = say(client, ai, voices.between("Raj", "Priya"), "add milk and remind me to call mom",
               act("list_add", "milk"), REMIND)
    assert body["reply"] == "Added Milk to the shopping list. Sorry, I couldn't quite tell who that was. Raj or Priya?"
    body = say(client, ai, voices.of("Raj"), "Raj")
    assert body["reply"] == "I'll remind you to call mom at 6 pm today."
    assert [e["name"] for e in client.get("/shopping").json()] == ["Milk"]  # once


def test_was_that_you(client, ai, voices):
    enrol(client, voices, "Raj", "Priya")
    asked = say(client, ai, voices.a_bit_like("Raj"), "remind me to call mom", REMIND)
    assert asked["reply"] == "Sorry, I couldn't quite tell who that was. Was that you, Raj?"
    body = say(client, ai, voices.a_bit_like("Raj"), "haan")
    assert body["reply"].startswith("Remind you to call mom") and body["speaker"]["first_name"] == "Raj"


def test_no_it_wasnt_me(client, ai, voices):
    enrol(client, voices, "Raj", "Priya")
    say(client, ai, voices.a_bit_like("Raj"), "remind me to call mom", REMIND)
    assert say(client, ai, voices.stranger(), "no")["reply"] == "Sorry, who is it then? Say your name."
    body = say(client, ai, voices.stranger(), "Priya")
    assert body["reply"].startswith("Remind you to call mom") and body["speaker"]["first_name"] == "Priya"


def test_something_else_drops_the_question(client, ai, voices):
    enrol(client, voices, "Raj", "Priya")
    say(client, ai, voices.between("Raj", "Priya"), "remind me to call mom", REMIND)
    body = say(client, ai, voices.stranger(), "add bread", act("list_add", "bread"))
    assert body["reply"] == "Add Bread to the shopping list? Say yes or no."
    from app.voiceid import who
    with db() as session:
        assert who.waiting(session) is None  # dropped: a later "Raj" is no answer to it


def test_a_stranger_is_nobody(client, ai, voices):
    enrol(client, voices, "Raj", "Priya")
    body = say(client, ai, voices.stranger(), "remind me to call mom", REMIND)
    assert body["reply"].startswith("Who should I remind to call mom?") and body["speaker"] is None


def test_good_morning_when_unsure_asks_first(client, ai, voices, clock, web):
    enrol(client, voices, "Raj", "Priya")
    body = say(client, ai, voices.between("Raj", "Priya"), "good morning", act("talk", note="greeting"))
    assert body["reply"] == "Sorry, I couldn't quite tell who that was. Raj or Priya?"
    body = say(client, ai, voices.of("Raj"), "Raj")
    assert body["reply"].startswith("Good morning, Raj. Bengaluru now 24°C")
    assert body["details"].startswith("Weather:")


def test_tastes_from_an_unsure_voice_are_asked_about(client, ai, voices):
    enrol(client, voices, "Raj", "Priya")
    body = say(client, ai, voices.between("Raj", "Priya"), "I love Amul butter",
               act("like", "butter", brand="Amul", person="me", liking=1))
    assert body["reply"].endswith("Raj or Priya?")


# ---------- the prints ----------

def test_learnt_prints_are_capped(client, voices):
    from app.voiceid import prints
    from app.voiceid.prints import LEARNED_MAX
    raj = person(client, "Raj")["id"]
    with db() as session:
        prints.add(session, _axis(0), "learn", raj)
        for _ in range(LEARNED_MAX + 5):
            prints.add(session, _axis(0), "command", raj)
        session.commit()
    assert prints_of(raj, source="command") == LEARNED_MAX and prints_of(raj, source="learn") == 1


def test_prints_go_with_the_person(client, ai, voices):
    from app.reset.clear import restore_defaults
    found = enrol(client, voices, "Raj", "Priya")
    raj, priya = found["Raj"]["id"], found["Priya"]["id"]
    assert client.delete(f"/people/{raj}/voice-samples").json()["removed"] == 3
    assert prints_of(raj) == 0  # the prints made from them too
    client.post(f"/people/{priya}/about", json={"fact": "plays chess", "topic": "hobby"})
    assert client.delete(f"/people/{priya}").json()["remembered"]
    with db() as session:
        from app.db.models import FormerPerson
        former = session.exec(select(FormerPerson)).one().id
        assert prints_of(former_id=former) == 3  # remembered with her
        restore_defaults(session)
        assert prints_of(former_id=former) == 0


def test_a_returning_person_must_sound_like_them(client, ai, voices):
    from app.voiceid import prints
    priya = enrol(client, voices, "Priya")["Priya"]["id"]
    client.post(f"/people/{priya}/about", json={"fact": "plays chess", "topic": "hobby"})
    client.delete(f"/people/{priya}")
    back = person(client, "Priya")["id"]
    with db() as session:
        for _ in range(2):
            prints.add(session, voices.embed(voices.of("Amit")), "command", back)
        session.commit()
    client.post(f"/people/{back}/chat")
    answer = client.post(f"/people/{back}/chat/answer", json={"text": "yes, that's me"}).json()
    assert answer["reply"] == "Hmm, you don't sound like the Priya I knew. Nice to meet you, Priya!"
    assert client.get(f"/people/{back}/about").json() == []  # nothing of hers came back


def test_a_returning_person_who_sounds_like_them_is_welcomed(client, ai, voices):
    from app.voiceid import prints
    priya = enrol(client, voices, "Priya")["Priya"]["id"]
    client.post(f"/people/{priya}/about", json={"fact": "plays chess", "topic": "hobby"})
    client.delete(f"/people/{priya}")
    back = person(client, "Priya")["id"]
    with db() as session:
        for _ in range(2):
            prints.add(session, voices.embed(voices.of("Priya")), "command", back)
        session.commit()
    client.post(f"/people/{back}/chat")
    answer = client.post(f"/people/{back}/chat/answer", json={"text": "yes, that's me"}).json()
    assert answer["reply"].startswith("I knew it! Welcome back, Priya.")
    assert prints_of(back) == 5  # hers came back


def test_kept_recordings_get_prints_at_startup(client, voices):
    from app.config import get_settings
    from app.db.models import VoiceSample
    from app.voiceid import prints
    raj = person(client, "Raj")["id"]
    folder = get_settings().data_dir / "voice-samples" / str(raj)
    folder.mkdir(parents=True)
    with db() as session:
        for i in range(2):
            (folder / f"{i}.wav").write_bytes(voices.of("Raj"))
            session.add(VoiceSample(person_id=raj, path=f"voice-samples/{raj}/{i}.wav", seconds=2))
        session.commit()
        assert prints.enrol_samples(session) == 2
        assert prints.enrol_samples(session) == 0  # once
    assert prints_of(raj, source="sample") == 2


def test_an_unanswered_question_leaves_no_print_behind(client, ai, voices):
    from app.db.models import Voiceprint, utcnow
    from app.voiceid import prints
    enrol(client, voices, "Raj", "Priya")
    say(client, ai, voices.between("Raj", "Priya"), "remind me to call mom", REMIND)
    with db() as session:
        [waiting] = session.exec(select(Voiceprint).where(Voiceprint.person_id.is_(None))).all()
        waiting.created_at = utcnow() - timedelta(days=2)
        session.add(waiting)
        session.commit()
        prints.drop_unclaimed(session)
        session.commit()
        assert session.exec(select(Voiceprint).where(Voiceprint.person_id.is_(None))).all() == []


# ---------- the parts ----------

def test_deciding_sure_unsure_or_unknown(client, voices):
    from app.voiceid import match, prints
    raj, priya = person(client, "Raj")["id"], person(client, "Priya")["id"]
    with db() as session:
        for who, name in ((raj, "Raj"), (priya, "Priya")):
            for _ in range(3):
                prints.add(session, voices.embed(voices.of(name)), "learn", who)
        session.commit()
        sure = match.identify(session, voices.embed(voices.of("Raj")))
        assert sure.confident and sure.person_id == raj and sure.candidates == []
        both = match.identify(session, voices.embed(voices.between("Raj", "Priya")))
        assert not both.confident and set(both.candidates) == {raj, priya}
        one = match.identify(session, voices.embed(voices.a_bit_like("Priya")))
        assert not one.confident and one.candidates == [priya]
        nobody = match.identify(session, voices.embed(voices.stranger()))
        assert not nobody.confident and nobody.candidates == []


def test_the_engine_reads_and_resamples_recordings():
    from app.voiceid import engine
    rate, samples = engine.decode(wav(2.0, rate=8000))
    assert rate == 8000 and len(samples) == 16000 and samples.max() <= 1
    up_rate, up = engine._to_model_rate(rate, samples)
    assert up_rate == 16000 and len(up) == 32000
    down_rate, down = engine._to_model_rate(*engine.decode(wav(1.0, rate=48000)))
    assert down_rate == 16000 and len(down) == 16000
    assert engine.decode(b"not a wav") is None
    assert engine._to_model_rate(44100, samples)[0] == 44100  # left to sherpa-onnx


def test_the_real_model_makes_prints_when_present(monkeypatch):
    """Only on a box with a speaker model (the PC test set): skipped otherwise."""
    import os
    from pathlib import Path
    model = os.environ.get("SARA_TEST_VOICEID_MODEL")
    if not model or not Path(model).is_file():
        pytest.skip("no speaker model to test with")
    from app.voiceid import engine
    monkeypatch.setattr(engine, "model_file", lambda: Path(model))
    a, b = engine.embed(wav(2.0, frequency=180)), engine.embed(wav(2.0, frequency=180))
    assert a is not None and abs(float(np.linalg.norm(a)) - 1) < 1e-4 and float(a @ b) > 0.99
