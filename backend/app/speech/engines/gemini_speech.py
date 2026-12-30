"""A voice from Google's Gemini speech models (e.g. gemini-3.8-flash-lite-tts), with the Gemini key.

`model` is the speech model and `voice` one of Gemini's voices (e.g. Kore). One voice speaks
English and Hindi, so set `languages: [hi]` and SARA keeps this voice (one personality) for
spoken Hindi too; the reply is put in Hindi first. Set `fallback` to a local voice (Piper) for
when there's no internet, the quota has run out, or it's too slow.

options (all optional):
- style: how to say it, put before the words ("Say warmly and naturally, like a friendly home
  assistant, with a light Indian English accent")
- style_hi: the same for Hindi words (Devanagari); else `style`
- timeout: seconds to wait for the audio (default 10), then the fallback speaks

Needs the internet; the Jetson sends only the words (no recordings).
"""

import io
import re
import wave
from typing import Any, Optional

from app.speech.base import SpeechEngine, SpeechError

DEFAULT_TIMEOUT = 10
DEFAULT_RATE = 24000  # Gemini's raw audio: 16-bit mono PCM at 24 kHz
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")


def _client(api_key: str, timeout: float) -> Any:
    from google import genai
    from google.genai import types
    # the speech models are only on the beta API
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version="v1beta",
                                                                        timeout=int(timeout * 1000)))


def _config(voice: str) -> Any:
    from google.genai import types
    return types.GenerateContentConfig(response_modalities=["AUDIO"], speech_config=types.SpeechConfig(
        voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice))))


def _as_wav(data: bytes, mime: Optional[str]) -> bytes:
    """WAV as it is; raw PCM ("audio/L16;codec=pcm;rate=24000") put in a WAV."""
    if data[:4] == b"RIFF":
        return data
    found = re.search(r"rate=(\d+)", mime or "")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(found.group(1)) if found else DEFAULT_RATE)
        w.writeframes(data)
    return buffer.getvalue()


class GeminiSpeechEngine(SpeechEngine):
    name = "gemini_speech"

    def problem(self) -> Optional[str]:
        if not self.spec.model or not self.spec.voice:
            return f"Voice '{self.spec.id}' needs a model and a voice name"
        if not self.api_key:
            return f"Voice '{self.spec.id}' needs {self.spec.api_key_env or 'GEMINI_API_KEY'}; add it to the .env file"
        return None

    def _words(self, text: str) -> str:
        options = self.spec.options
        style = options.get("style_hi") if _DEVANAGARI.search(text) and options.get("style_hi") else options.get("style")
        return f"{style.rstrip(': ')}: {text}" if style else text

    def synthesize(self, text: str) -> bytes:
        problem = self.problem()
        if problem:
            raise SpeechError(problem)
        timeout = float(self.spec.options.get("timeout", DEFAULT_TIMEOUT))
        try:
            client = self.http_client or _client(self.api_key, timeout)
            answer = client.models.generate_content(model=self.spec.model, contents=self._words(text),
                                                    config=_config(self.spec.voice))
        except Exception as exc:  # the SDK's API errors, timeouts, no network: all mean "can't speak now"
            raise SpeechError(f"Gemini couldn't speak for '{self.spec.id}': {str(exc)[:200]}") from exc
        for candidate in getattr(answer, "candidates", None) or []:
            for part in getattr(getattr(candidate, "content", None), "parts", None) or []:
                inline = getattr(part, "inline_data", None)
                if inline is not None and inline.data:
                    return _as_wav(inline.data, inline.mime_type)
        raise SpeechError(f"Gemini sent no audio for '{self.spec.id}'")
