"""The Gemini voice: what it sends and gets back, one voice for English and Hindi, and Piper
speaking when it can't (no key, no internet, too slow), without keeping that recording."""

import io
import time
import wave
from types import SimpleNamespace

import pytest
from helpers import FAKE_VOICES, FakeSource, FakeSpeech, ScriptedProvider, act, use_fakes

from app.speech.base import SpeechEngine, SpeechError, VoiceSpec
from app.speech.engines.gemini_speech import GeminiSpeechEngine

PCM = b"\x01\x00" * 24000  # one second at 24 kHz


def answer(data=PCM, mime="audio/L16;codec=pcm;rate=24000"):
    part = SimpleNamespace(inline_data=SimpleNamespace(data=data, mime_type=mime))
    return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=[part]))])


class FakeGemini:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []
        self.models = self

    def generate_content(self, model, contents, config):
        self.calls.append((model, contents, config.speech_config.voice_config.prebuilt_voice_config.voice_name))
        if self.error:
            raise self.error
        return self.result


def engine(client=None, key="k", **options):
    spec = VoiceSpec(id="g", engine="gemini_speech", model="gemini-3.8-flash-lite-tts", voice="Kore",
                     api_key_env="GEMINI_API_KEY", options=options)
    return GeminiSpeechEngine(spec, key, None, client)


def test_gemini_engine():
    client = FakeGemini(answer())
    wav = engine(client, style="Say warmly", style_hi="Say warmly in Hindi").synthesize("Add 2 litres of milk?")
    with wave.open(io.BytesIO(wav)) as w:
        assert (w.getframerate(), w.getnframes(), w.getsampwidth()) == (24000, 24000, 2)
    assert client.calls == [("gemini-3.8-flash-lite-tts", "Say warmly: Add 2 litres of milk?", "Kore")]
    engine(client, style="Say warmly", style_hi="Say warmly in Hindi").synthesize("दूध खत्म हो गया।")
    assert client.calls[-1][1] == "Say warmly in Hindi: दूध खत्म हो गया।"
    engine(client).synthesize("plain")
    assert client.calls[-1][1] == "plain"

    riff = io.BytesIO()
    with wave.open(riff, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000), w.writeframes(PCM)
    assert engine(FakeGemini(answer(riff.getvalue(), "audio/wav"))).synthesize("x") == riff.getvalue()

    with pytest.raises(SpeechError, match="no audio"):
        engine(FakeGemini(SimpleNamespace(candidates=[SimpleNamespace(content=None)]))).synthesize("x")
    with pytest.raises(SpeechError, match="couldn't speak") as failed:
        engine(FakeGemini(error=RuntimeError("Connection refused"))).synthesize("x")
    assert failed.value.retry_after is None
    # a used-up quota says which limit, and when to try again
    daily = RuntimeError("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current "
                         "quota.\\n* Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_"
                         "free_tier_requests, limit: 10, model: gemini-3.8-flash-tts, description: Generate content "
                         "requests per day limit exceeded on Free Tier. See https://ai.google.dev.\\nPlease retry "
                         "in 14h29m51.5s.', 'status': 'RESOURCE_EXHAUSTED'}}")
    with pytest.raises(SpeechError) as failed:
        engine(FakeGemini(error=daily)).synthesize("x")
    assert str(failed.value) == ("Gemini's quota is used up for 'g' (Generate content requests per day limit "
                                 "exceeded on Free Tier, limit 10 for gemini-3.8-flash-tts)")
    assert failed.value.retry_after == 14 * 3600 + 29 * 60 + 51.5
    with pytest.raises(SpeechError, match="quota is used up") as failed:
        engine(FakeGemini(error=RuntimeError("429 RESOURCE_EXHAUSTED {'retryDelay': '41s'}"))).synthesize("x")
    assert failed.value.retry_after == 41
    assert "GEMINI_API_KEY" in engine(key=None).problem()
    assert engine().problem() is None


class Cloud(SpeechEngine):
    """A cloud voice that works or fails on demand."""

    name = "cloud"
    failing = False
    retry_after = None
    said: list = []

    def synthesize(self, text):
        Cloud.said.append(text)
        if Cloud.failing:
            raise SpeechError("no internet", retry_after=Cloud.retry_after)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as w:
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000), w.writeframes(b"\x00\x00" * 2400)
        return buffer.getvalue()


@pytest.fixture
def cloud(client):
    from app.main import app
    from app.speech.speaker import get_speaker
    provider = ScriptedProvider([])
    registry = use_fakes(app, provider, [FakeSource()])
    registry.config.voices = FAKE_VOICES + [VoiceSpec(id="cloud", engine="cloud", language="en", languages=["hi"],
                                                      fallback="sara")]
    registry._engines["cloud"] = Cloud
    Cloud.failing, Cloud.retry_after, Cloud.said = False, None, []
    get_speaker()._resting.clear()
    get_speaker()._spare.clear()
    assert client.put("/settings", json={"voice": "cloud"}).status_code == 200
    yield provider
    get_speaker()._resting.clear()
    get_speaker()._spare.clear()
    app.dependency_overrides.clear()


def reply(client, provider, text="what's on the list", language="en", kind="ask_list"):
    provider.command = {"actions": [act(kind)], "language": language}
    body = client.post("/voice/text", json={"text": text}).json()
    return client.get(body["speech_url"])


def test_cloud_voice_speaks_both_languages(client, cloud):
    assert reply(client, cloud).headers["x-sara-voice"] == "cloud"
    assert Cloud.said == ["The shopping list is empty."] and FakeSpeech.said == []
    # spoken Hindi: the same voice, the reply put in Hindi first
    cloud.said_in = {"spoken": "शॉपिंग लिस्ट खाली है।"}
    audio = reply(client, cloud, "list mein kya hai", language="hi")
    assert audio.status_code == 200 and audio.headers["x-sara-voice"] == "cloud"
    assert Cloud.said[-1] == "शॉपिंग लिस्ट खाली है।" and FakeSpeech.said == []


def test_piper_speaks_when_the_cloud_voice_cant(client, cloud):
    from app.speech import speaker
    Cloud.failing = True
    audio = reply(client, cloud)
    assert audio.status_code == 200
    assert Cloud.said == ["The shopping list is empty."] and FakeSpeech.said == [("sara", "The shopping list is empty.")]
    # the screen's request got the one made ahead; nothing was kept on disk
    from app.config import get_settings
    assert not list(get_settings().speech_cache_dir.glob("*.wav"))
    # resting: other words are said by the fallback straight away, without trying the cloud voice
    reply(client, cloud, "what expires?", kind="ask_expiring")
    assert len(Cloud.said) == 1 and len(FakeSpeech.said) == 2 and FakeSpeech.said[-1][0] == "sara"
    # spoken Hindi while it can't: the Hindi fallback says the Hindi words
    cloud.said_in = {"spoken": "शॉपिंग लिस्ट खाली है।"}
    reply(client, cloud, "list mein kya hai", language="hi")
    assert FakeSpeech.said[-1] == ("sara-hindi", "शॉपिंग लिस्ट खाली है।")
    # after the rest (and the spare is gone) it tries the cloud voice again, and keeps what it made
    Cloud.failing = False
    speaker.get_speaker()._resting["cloud"] = time.monotonic() - 1
    speaker.get_speaker()._spare.clear()
    reply(client, cloud)
    assert len(Cloud.said) == 2
    reply(client, cloud)
    assert len(Cloud.said) == 2  # from the cache now


def test_cloud_voice_without_a_key_falls_back(client, cloud):
    from app.main import app
    from app.ai.registry import get_registry
    registry = app.dependency_overrides[get_registry]()
    registry.config.voices[-1] = VoiceSpec(id="cloud", engine="gemini_speech", model="m", voice="Kore",
                                           api_key_env="GEMINI_API_KEY", language="en", fallback="sara")
    audio = reply(client, cloud)
    assert audio.status_code == 200 and FakeSpeech.said == [("sara", "The shopping list is empty.")]
    voices = {v["id"]: v for v in client.get("/voices").json()}
    assert not voices["cloud"]["ready"] and "GEMINI_API_KEY" in voices["cloud"]["problem"]


def test_a_used_up_quota_rests_the_voice_until_it_resets(client, cloud, caplog):
    from app.speech.speaker import get_speaker
    Cloud.failing, Cloud.retry_after = True, 5 * 3600
    with caplog.at_level("INFO", logger="sara.speech"):
        reply(client, cloud)
    rest = get_speaker()._resting["cloud"] - time.monotonic()
    assert 5 * 3600 - 60 < rest <= 5 * 3600
    assert "trying it again in 5h00m" in caplog.text
    assert "speech voice=sara for=cloud" in caplog.text  # the log names who really spoke
    # choosing the voice again (e.g. after turning on billing) tries it at once
    Cloud.failing = False
    assert client.put("/settings", json={"voice": "cloud"}).status_code == 200
    assert "cloud" not in get_speaker()._resting
    reply(client, cloud, "what expires?", kind="ask_expiring")
    assert len(Cloud.said) == 2


def test_her_hindi_words_go_to_the_hindi_voice_when_the_cloud_cant(client, cloud, monkeypatch):
    """Her reply already in Hindi (app.persona) while the cloud voice can't speak: the local Hindi
    voice says those words; the English voice never reads Hindi."""
    from helpers import persona_answer
    from app.config import get_settings
    monkeypatch.setenv("SARA_PERSONALITY", "true")
    get_settings.cache_clear()
    Cloud.failing = True
    cloud.persona = persona_answer("List khaali hai, yaar.", spoken="लिस्ट खाली है, यार।")
    audio = reply(client, cloud, "list mein kya hai", language="hi")
    assert audio.status_code == 200
    assert Cloud.said == ["लिस्ट खाली है, यार।"] and FakeSpeech.said == [("sara-hindi", "लिस्ट खाली है, यार।")]
    assert cloud.said_in_prompts == []  # said as she wrote it, not put in Hindi again
    # no local Hindi voice ready: the English voice says the English, not the Hindi words
    from app.main import app
    from app.ai.registry import get_registry
    registry = app.dependency_overrides[get_registry]()
    registry.config.voices[1] = VoiceSpec(id="sara-hindi", engine="fake", language="hi",
                                          options={"problem": "voice file missing"})
    cloud.persona = persona_answer("Kuch khatam nahi ho raha.", spoken="कुछ खत्म नहीं हो रहा।")
    reply(client, cloud, "kya khatam ho raha hai", language="hi", kind="ask_low")
    assert FakeSpeech.said[-1][0] == "sara" and "खत्म" not in FakeSpeech.said[-1][1]
