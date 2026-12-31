"""SARA speaking: replies as audio, voices, the cache, switching voices and models (by API and
by voice)."""

import io
import os
import time
import wave
from pathlib import Path

import pytest
from helpers import FakeSource, FakeSpeech, ScriptedProvider, act, use_fakes

from app.ai.registry import ModelSpec
from app.speech.spoken import spoken

VOICES = Path(__file__).resolve().parents[1] / "data" / "voices"


@pytest.fixture
def fake_ai():
    from app.main import app
    provider = ScriptedProvider([])
    registry = use_fakes(app, provider, [FakeSource()], models=[
        ModelSpec(id="other", provider="fake", model="other-1", description="another model")])
    provider.registry = registry
    yield provider
    app.dependency_overrides.clear()


def wait_for(condition, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_spoken_words():
    assert spoken("Add 2 L of Milk? Say yes or no.") == "Add 2 litres of Milk? Say yes or no."
    assert spoken("Used 500 ml; 1 L left, 1 pcs, 12 pcs") == "Used 500 millilitres; 1 litre left, 1 piece, 12 pieces"
    assert spoken("2.5 kg and 200 g") == "2.5 kilos and 200 grams"
    assert spoken("Milk: cheapest at Blinkit, ₹56/L; ₹1,250 and ₹1") == \
        "Milk: cheapest at Blinkit, 56 rupees per litre; 1250 rupees and 1 rupee"
    assert spoken("A 2 good thing, gl") == "A 2 good thing, gl"


def test_reply_comes_with_its_speech(client, fake_ai):
    fake_ai.command = {"actions": [act("ask_list")]}
    body = client.post("/voice/text", json={"text": "what's on the list"}).json()
    assert body["reply"] == "The shopping list is empty." and body["speech_url"].startswith("/speech/")
    assert wait_for(lambda: FakeSpeech.said)  # started with the reply, before it was asked for
    assert FakeSpeech.said == [("sara", "The shopping list is empty.")]
    audio = client.get(body["speech_url"])
    assert audio.status_code == 200 and audio.headers["content-type"] == "audio/wav"
    assert audio.headers["x-sara-voice"] == "sara" and audio.headers["x-sara-cached"] == "true"
    with wave.open(io.BytesIO(audio.content)) as w:
        assert w.getnframes() == 8000
    # the same words again come from the cache
    body = client.post("/voice/text", json={"text": "what's on the list"}).json()
    assert client.get(body["speech_url"]).status_code == 200 and len(FakeSpeech.said) == 1

    # units are read out in full; the screen keeps the short form
    fake_ai.command = {"actions": [act("add_stock", "milk", amount=2, unit="l")]}
    body = client.post("/voice/text", json={"text": "do litre doodh"}).json()
    assert body["reply"] == "Add 2 L of Milk (new product)? Say yes or no."
    client.get(body["speech_url"])
    assert FakeSpeech.said[-1] == ("sara", "Add 2 litres of Milk (new product)? Say yes or no.")
    # a spoken "no" gets its own words spoken, not the question again
    body = client.post("/voice/text", json={"text": "nahi"}).json()
    client.get(body["speech_url"])
    assert FakeSpeech.said[-1] == ("sara", "Cancelled, nothing changed.")

    assert client.get("/speech/" + "0" * 32).status_code == 404
    assert client.get("/speech/not-a-key").status_code == 404


def test_recording_made_again_when_dropped(client, fake_ai, monkeypatch):
    monkeypatch.setenv("SARA_SPEAK_AHEAD", "false")
    from app.config import get_settings
    get_settings.cache_clear()
    fake_ai.command = {"actions": [act("ask_expiring")]}
    body = client.post("/voice/text", json={"text": "kya expire hoga"}).json()
    assert FakeSpeech.said == []  # not ahead: only when asked
    assert client.get(body["speech_url"]).headers["x-sara-cached"] == "false"
    for wav in (get_settings().speech_cache_dir).glob("*.wav"):
        os.remove(wav)
    assert client.get(body["speech_url"]).status_code == 200 and len(FakeSpeech.said) == 2


def test_speech_folder_not_writable(client, fake_ai):
    """A container whose data folder can't be written: replies and speech still work, from a
    temporary folder."""
    from app.config import get_settings
    get_settings().speech_cache_dir.parent.mkdir(parents=True, exist_ok=True)
    get_settings().speech_cache_dir.write_text("not a folder")  # so it can't be made
    fake_ai.command = {"actions": [act("ask_list")]}
    body = client.post("/voice/text", json={"text": "list"})
    assert body.status_code == 200 and body.json()["speech_url"]
    assert client.get(body.json()["speech_url"]).status_code == 200
    assert client.post("/speak", json={"text": "hello"}).status_code == 200


def test_hindi_spoken_gets_a_hindi_reply(client, fake_ai):
    """Spoken Hindi: the screen shows the reply in English, the Hindi voice says it in Hindi."""
    from helpers import wav
    fake_ai.heard = {"text": "list mein kya hai", "english": "what is on the list", "language": "hi-en"}
    fake_ai.command = {"actions": [act("ask_list")]}
    fake_ai.said_in = {"spoken": "शॉपिंग लिस्ट खाली है।"}
    body = client.post("/voice", content=wav(), headers={"Content-Type": "audio/wav"}).json()
    assert body["reply"] == "The shopping list is empty." and body["language"] == "hi-en"
    audio = client.get(body["speech_url"])
    assert audio.status_code == 200 and audio.headers["x-sara-voice"] == "sara-hindi"
    assert FakeSpeech.said == [("sara-hindi", "शॉपिंग लिस्ट खाली है।")]
    asked = fake_ai.said_in_prompts[-1]
    assert "Hindi" in asked and "Devanagari" in asked and '"The shopping list is empty."' in asked

    # typed: the command model says what language it is; the yes/no answers follow it
    fake_ai.command = {"actions": [act("add_stock", "milk", amount=2, unit="l")], "language": "hi"}
    fake_ai.said_in = {"spoken": "2 लीटर दूध जोड़ूँ? हाँ या ना बोलिए।"}
    body = client.post("/voice/text", json={"text": "do litre doodh aaya"}).json()
    assert body["language"] == "hi" and body["pending"]
    client.get(body["speech_url"])
    assert FakeSpeech.said[-1] == ("sara-hindi", "2 लीटर दूध जोड़ूँ? हाँ या ना बोलिए।")
    fake_ai.said_in = {"spoken": "2 लीटर दूध जोड़ दिया।"}
    done = client.post(f"/voice/{body['command_id']}/confirm").json()
    client.get(done["speech_url"])
    assert FakeSpeech.said[-1] == ("sara-hindi", "2 लीटर दूध जोड़ दिया।")

    # English stays English, without asking the model
    asked_before = len(fake_ai.said_in_prompts)
    fake_ai.command = {"actions": [act("ask_expiring")], "language": "en"}
    body = client.post("/voice/text", json={"text": "what expires soon"}).json()
    client.get(body["speech_url"])
    assert FakeSpeech.said[-1][0] == "sara"
    assert len(fake_ai.said_in_prompts) == asked_before


def test_hindi_reply_falls_back_to_english(client, fake_ai):
    fake_ai.command = {"actions": [act("ask_list")], "language": "hi"}
    fake_ai.said_in = "not json"  # the model can't put it in Hindi
    body = client.post("/voice/text", json={"text": "list batao"}).json()
    assert client.get(body["speech_url"]).status_code == 200
    assert FakeSpeech.said[-1] == ("sara", "The shopping list is empty.")
    fake_ai.said_in = {"spoken": "शॉपिंग लिस्ट खाली है।"}  # not kept, so the next ask tries again
    client.get(body["speech_url"])
    assert FakeSpeech.said[-1] == ("sara-hindi", "शॉपिंग लिस्ट खाली है।")


def test_speak_and_voices(client, fake_ai):
    audio = client.post("/speak", json={"text": "Hello, I am SARA. ₹56/kg", "voice": "sara-hindi"})
    assert audio.status_code == 200 and audio.headers["x-sara-voice"] == "sara-hindi"
    assert FakeSpeech.said == [("sara-hindi", "Hello, I am SARA. 56 rupees per kilo")]
    assert client.post("/speak", json={"text": "hi", "voice": "nope"}).status_code == 404
    broken = client.post("/speak", json={"text": "hi", "voice": "broken"})
    assert broken.status_code == 503 and broken.json()["detail"] == "voice file missing"
    assert client.post("/speak", json={"text": "x" * 1001}).status_code == 422

    voices = {v["id"]: v for v in client.get("/voices").json()}
    assert voices["sara"]["default"] and voices["sara"]["in_use"] and voices["sara"]["ready"]
    assert not voices["broken"]["ready"] and voices["broken"]["problem"] == "voice file missing"


def test_switch_voice_and_models_by_api(client, fake_ai):
    settings = client.get("/settings").json()
    assert settings["voice"] == {"value": "sara", "source": "default", "options": ["sara", "sara-hindi", "broken"]}
    assert settings["command_model"]["value"] == "fake" and settings["command_model"]["options"] == ["fake", "other"]

    changed = client.put("/settings", json={"voice": "sara-hindi", "photo_model": "other"}).json()
    assert changed["voice"]["value"] == "sara-hindi" and changed["voice"]["source"] == "set"
    assert changed["photo_model"]["value"] == "other" and changed["command_model"]["source"] == "default"
    assert [v["id"] for v in client.get("/voices").json() if v["in_use"]] == ["sara-hindi"]
    fake_ai.command = {"actions": [act("ask_list")]}
    body = client.post("/voice/text", json={"text": "list"}).json()
    client.get(body["speech_url"])
    assert FakeSpeech.said[-1][0] == "sara-hindi"

    bad = client.put("/settings", json={"voice": "sara", "command_model": "nope"})
    assert bad.status_code == 422 and "nope" in bad.json()["detail"]
    assert client.get("/settings").json()["voice"]["value"] == "sara-hindi"  # nothing changed
    assert client.put("/settings", json={"voice": None}).json()["voice"]["source"] == "default"


def test_switch_by_voice(client, fake_ai):
    fake_ai.prompts.clear()
    fake_ai.command = {"actions": [act("set_voice", name="sara-hindi")]}
    body = client.post("/voice/text", json={"text": "switch to the Hindi voice"}).json()
    assert body["reply"] == "Switch to the sara-hindi voice? Say yes or no."
    assert "- sara-hindi: Hindi" in fake_ai.prompts[0] and "- sara: English (speaking now)" in fake_ai.prompts[0]
    assert "- fake: " in fake_ai.prompts[0] and "(used for commands, listening, photos)" in fake_ai.prompts[0]
    done = client.post("/voice/text", json={"text": "haan"}).json()
    assert done["reply"] == "Switched to the sara-hindi voice."
    client.get(done["speech_url"])
    # said in the new voice, and so in Hindi
    assert FakeSpeech.said[-1] == ("sara-hindi", "हिंदी में जवाब")
    assert '"Switched to the sara-hindi voice."' in fake_ai.said_in_prompts[-1]

    fake_ai.command = {"actions": [act("set_model", name="other", use_for="photos")]}
    client.post("/voice/text", json={"text": "use the other model for photos"})
    assert client.post("/voice/text", json={"text": "yes"}).json()["reply"] == "Now using other for photos."
    assert client.get("/settings").json()["photo_model"]["value"] == "other"

    fake_ai.command = {"actions": [act("set_voice", name="broken")]}
    assert client.post("/voice/text", json={"text": "x"}).json()["reply"] == "The broken voice isn't ready yet."
    fake_ai.command = {"actions": [act("set_voice", name="robot")]}
    assert client.post("/voice/text", json={"text": "x"}).json()["reply"] == \
        "I don't have a voice called robot. I have sara, sara-hindi and broken."
    fake_ai.command = {"actions": [act("set_voice", name="sara-hindi")]}
    assert client.post("/voice/text", json={"text": "x"}).json()["reply"] == "I'm already using the sara-hindi voice."

    # undo puts each back
    fake_ai.command = {"actions": [act("undo")]}
    assert client.post("/voice/text", json={"text": "undo"}).json()["reply"] == "Undone: Now using other for photos."
    assert client.get("/settings").json()["photo_model"]["source"] == "default"
    client.post("/voice/text", json={"text": "undo"})
    assert client.get("/settings").json()["voice"]["value"] == "sara"


@pytest.mark.skipif(not (VOICES / "en_US-lessac-medium.onnx").is_file(), reason="Piper voice not downloaded")
def test_piper_speaks(client, monkeypatch):
    """The real local voice (needs data/voices/en_US-lessac-medium.onnx)."""
    from app.ai.registry import get_registry
    from app.config import get_settings
    monkeypatch.setenv("SARA_VOICES_DIR", str(VOICES))
    get_settings.cache_clear()
    get_registry.cache_clear()
    audio = client.post("/speak", json={"text": "Add 2 L of Milk? Say yes or no.", "voice": "sara"})
    assert audio.status_code == 200, audio.text
    assert 1.5 < float(audio.headers["x-sara-seconds"]) < 5
    with wave.open(io.BytesIO(audio.content)) as w:
        assert w.getframerate() == 22050 and w.getnchannels() == 1
    get_registry.cache_clear()


def test_the_menu_has_one_voice_per_kind(client, fake_ai):
    """Voices with `menu: false` (the Hindi one) aren't offered: SARA picks them herself when that
    language is spoken. One chosen earlier stands for its menu voice."""
    from app.speech.base import VoiceSpec
    from helpers import FAKE_VOICES
    fake_ai.registry.config.voices = [FAKE_VOICES[0], FAKE_VOICES[1].model_copy(update={"menu": False}),
                                      VoiceSpec(id="cloud", engine="cloud", language="en", languages=["hi"]),
                                      VoiceSpec(id="cloud-big", engine="cloud", language="en", menu=False)]
    fake_ai.registry._engines["cloud"] = fake_ai.registry._engines["fake"]
    assert [v["id"] for v in client.get("/voices").json()] == ["sara", "cloud"]
    assert len(client.get("/voices?all=true").json()) == 4
    assert client.get("/settings").json()["voice"]["options"] == ["sara", "cloud"]

    # chosen before the menu: sara-hindi stands for sara, so English is answered in English
    assert client.put("/settings", json={"voice": "sara-hindi"}).status_code == 200
    assert [v["id"] for v in client.get("/voices").json() if v["in_use"]] == ["sara"]
    fake_ai.command = {"actions": [act("ask_list")], "language": "en"}
    client.get(client.post("/voice/text", json={"text": "list"}).json()["speech_url"])
    assert FakeSpeech.said[-1] == ("sara", "The shopping list is empty.")
    # and spoken Hindi still gets the Hindi voice
    fake_ai.command = {"actions": [act("ask_list")], "language": "hi"}
    fake_ai.said_in = {"spoken": "शॉपिंग लिस्ट खाली है।"}
    client.get(client.post("/voice/text", json={"text": "list batao"}).json()["speech_url"])
    assert FakeSpeech.said[-1] == ("sara-hindi", "शॉपिंग लिस्ट खाली है।")
    # cloud-big stands for cloud
    client.put("/settings", json={"voice": "cloud-big"})
    assert [v["id"] for v in client.get("/voices").json() if v["in_use"]] == ["cloud"]

    # by voice: only the menu is offered; asking for the Hindi one explains why it isn't needed
    client.put("/settings", json={"voice": None})
    fake_ai.prompts.clear()
    fake_ai.command = {"actions": [act("set_voice", name="sara-hindi")], "language": "en"}
    body = client.post("/voice/text", json={"text": "switch to the Hindi voice"}).json()
    assert body["reply"].startswith("No need: I answer in the language you speak")
    assert "- sara-hindi" not in fake_ai.prompts[0] and "- cloud: " in fake_ai.prompts[0]
    fake_ai.command = {"actions": [act("set_voice", name="robot")]}
    assert client.post("/voice/text", json={"text": "x"}).json()["reply"] == \
        "I don't have a voice called robot. I have sara and cloud."
