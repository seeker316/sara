"""Voice: recordings from the HMI turned into text and acted on."""

import json

import httpx
import pytest
from helpers import FakeSource, ScriptedProvider, act, use_fakes, wav

from app.ai.base import ProviderError
from app.ai.providers.whisper import WhisperProvider
from app.ai.registry import ModelSpec
from app.speech.transcribe import AudioError, inspect_audio, sniff_audio, transcribe


@pytest.fixture
def fake_ai():
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def _say(client, audio, **params):
    return client.post("/voice", content=audio, headers={"Content-Type": "audio/wav"}, params=params)


# ---------- the recording ----------

def test_inspect_audio_measures_wav_and_spots_silence():
    speech = inspect_audio(wav(2.5))
    assert speech.mime_type == "audio/wav" and speech.seconds == 2.5 and speech.sample_rate == 16000
    assert not speech.silent
    assert inspect_audio(wav(1, rate=8000)).sample_rate == 8000  # Bluetooth speaker
    assert inspect_audio(wav(2, loud=False)).silent
    assert inspect_audio(wav(0.1)).silent  # a tap, not a command
    with pytest.raises(AudioError, match="at most 30 s"):
        inspect_audio(wav(31))
    with pytest.raises(AudioError, match="empty"):
        inspect_audio(b"")
    with pytest.raises(AudioError, match="Not an audio recording"):
        inspect_audio(b"\x89PNG\r\n\x1a\n...")
    assert sniff_audio(b"OggS....") == "audio/ogg" and sniff_audio(b"ID3....") == "audio/mpeg"
    odd = inspect_audio(b"RIFF\x00\x00\x00\x00WAVEjunk")  # Python can't open it: the model gets to try
    assert odd.mime_type == "audio/wav" and odd.seconds is None and not odd.silent


# ---------- the endpoint ----------

def test_voice_hears_and_acts(client, fake_ai, toothpaste):
    fake_ai.heard = {"text": "do  litre doodh add karo", "english": "add 2 litres of milk", "language": "hi-en"}
    fake_ai.command = {"actions": [act("add_stock", "milk", amount=2, unit="l", category="dairy")]}
    response = _say(client, wav(2))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text"] == "do litre doodh add karo"
    assert body["reply"] == "Add 2 L of Milk (new product)? Say yes or no." and body["pending"]
    assert body["english"] == "add 2 litres of milk" and body["language"] == "hi-en"
    assert body["seconds"] == 2 and body["model_id"] == "fake" and body["latency_ms"] is not None
    assert body["actions"][0]["kind"] == "add_stock" and body["actions"][0]["changed"] and body["command_id"]
    assert client.get("/inventory").json() == []  # waits for yes
    heard_prompt, command_prompt = fake_ai.prompts
    assert "ears of SARA" in heard_prompt and "Colgate" in heard_prompt and "Blinkit" in heard_prompt
    assert fake_ai.media == [["audio/wav"], []]  # the recording went to the speech model; the command is text
    assert "do litre doodh add karo" in command_prompt and "add 2 litres of milk" in command_prompt
    assert f"{toothpaste['id']}: Colgate Toothpaste, g, pack of 150 g" in command_prompt

    fake_ai.heard = {"text": "haan", "english": "yes", "language": "hi"}
    yes = _say(client, wav(1)).json()
    assert yes["text"] == "haan" and yes["reply"] == "Added 2 L of Milk (new product)." and not yes["pending"]
    assert yes["command_id"] == body["command_id"] and len(fake_ai.prompts) == 3  # no command model for yes
    milk = [line for line in client.get("/inventory").json() if line["name"] == "Milk"]
    assert milk and milk[0]["base_unit"] == "ml" and milk[0]["remaining"] == 2000


def test_voice_can_only_transcribe(client, fake_ai):
    fake_ai.heard = {"text": "add milk", "english": "add milk", "language": "en"}
    body = _say(client, wav(1), act="false").json()
    assert body["text"] == "add milk" and body["reply"] == "" and body["actions"] == []
    assert len(fake_ai.prompts) == 1  # no command model


def test_command_model_failing_keeps_the_text(client, fake_ai):
    fake_ai.heard = {"text": "add milk", "english": "add milk", "language": "en"}
    fake_ai.command = "not json"
    response = _say(client, wav(1))
    assert response.status_code == 200
    body = response.json()
    assert body["text"] == "add milk" and "couldn't work out" in body["reply"] and body["actions"] == []


def test_silence_needs_no_model(client, fake_ai):
    body = _say(client, wav(3, loud=False)).json()
    assert body["text"] == "" and body["model_id"] is None and fake_ai.prompts == []


def test_nothing_understood_gives_empty_text(client, fake_ai):
    fake_ai.heard = {"text": "  ", "english": "something", "language": "en"}
    body = _say(client, wav(1)).json()
    assert body["text"] == "" and body["english"] == "" and body["language"] is None


def test_bad_recordings_and_models(client, fake_ai):
    assert _say(client, b"").status_code == 422
    not_audio = _say(client, b"hello there")
    assert not_audio.status_code == 422 and "Not an audio recording" in not_audio.json()["detail"]
    assert _say(client, wav(40)).status_code == 422
    assert _say(client, wav(1), model="nope").status_code == 404


def test_voice_needs_the_token(client, fake_ai, monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("SARA_API_TOKEN", "kitchen-secret")
    get_settings.cache_clear()
    assert _say(client, wav(1)).status_code == 401
    fake_ai.heard = {"text": "what is in stock", "english": "what is in stock", "language": "en"}
    ok = client.post("/voice", content=wav(1), headers={"Content-Type": "audio/wav", "X-Sara-Token": "kitchen-secret"})
    assert ok.status_code == 200 and ok.json()["text"] == "what is in stock"


# ---------- providers ----------

def test_models_that_cant_hear_are_refused():
    class Deaf(ScriptedProvider):
        accepts_audio = False
    with pytest.raises(ProviderError, match="can't hear audio"):
        transcribe(Deaf([]), wav(1))


def test_whisper_style_transcription():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"] = str(request.url), request.headers.get("authorization")
        seen["body"] = request.content
        return httpx.Response(200, json={"text": " Add two litres of milk. ", "usage": {"input_tokens": 50}})

    spec = ModelSpec(id="groq-whisper", provider="openai_transcribe", model="whisper-large-v3",
                     base_url="https://api.groq.com/openai/v1", options={"language": "hi"})
    provider = WhisperProvider(spec, "secret", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    heard = transcribe(provider, wav(1), vocabulary=["Aashirvaad", "Amul"])
    assert heard.text == "Add two litres of milk." and heard.english == heard.text and heard.language == "hi"
    assert heard.call.model_id == "groq-whisper" and heard.call.usage.input_tokens == 50
    assert seen["url"] == "https://api.groq.com/openai/v1/audio/transcriptions" and seen["auth"] == "Bearer secret"
    assert b"whisper-large-v3" in seen["body"] and b"Aashirvaad, Amul" in seen["body"] and b"speech.wav" in seen["body"]
    with pytest.raises(ProviderError, match="only turns speech into text"):
        provider.generate("x", [], {})

    failing = WhisperProvider(spec, None, http_client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(400, text=json.dumps({"error": "bad audio"})))))
    with pytest.raises(ProviderError, match="error 400"):
        transcribe(failing, wav(1))
