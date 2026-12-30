"""Speech to text for voice commands.

The recording is checked here first: it must be audio, not too long, and not silent. Silence is
answered without asking any model (models tend to invent words for silence).

Any model that hears audio can do the transcription:
- a model from models.yaml that takes audio (Gemini): it also gives an English version of what
  was said and the language, and writes Hindi and other languages in the Latin alphabet, so the
  HMI's fonts can show it;
- a Whisper-style transcription model (provider openai_transcribe): text only, in the script the
  model picks.
Product and brand names from the catalog are passed as hints, so "Aashirvaad" is spelt right.
Recordings are not stored.
"""

import json
import logging
import sys
import time
import wave
from array import array
from dataclasses import dataclass
from io import BytesIO
from typing import Optional

from pydantic import BaseModel

from app.ai.base import ImageInput, Provider, ProviderError
from app.ai.extract import ModelCall, prompt_template, run_structured

log = logging.getLogger("sara.speech")

SILENCE_PEAK = 600  # 16-bit samples: a recording whose loudest moment stays below this is silence
MIN_SECONDS = 0.3


class AudioError(ValueError):
    """Not a usable recording (shown to the user as a 422)."""


@dataclass
class AudioInfo:
    mime_type: str
    seconds: Optional[float] = None  # known for WAV
    sample_rate: Optional[int] = None
    silent: bool = False


def sniff_audio(data: bytes) -> Optional[str]:
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "audio/mpeg"
    if data[:4] == b"OggS":
        return "audio/ogg"
    if data[:4] == b"fLaC":
        return "audio/flac"
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "audio/webm"
    return None


def _peak(frames: bytes, sample_width: int) -> Optional[int]:
    if sample_width != 2:
        return None
    samples = array("h")
    samples.frombytes(frames[: len(frames) - len(frames) % 2])
    if samples.itemsize != 2:
        return None
    if sys.byteorder == "big":
        samples.byteswap()
    return max((abs(s) for s in samples), default=0)


def inspect_audio(data: bytes, max_seconds: float = 30) -> AudioInfo:
    """Check a recording. WAV files are measured and checked for silence; other formats pass as they are."""
    if not data:
        raise AudioError("The recording is empty")
    mime_type = sniff_audio(data)
    if mime_type is None:
        raise AudioError("Not an audio recording (send WAV; MP3, OGG and FLAC work too)")
    if mime_type != "audio/wav":
        return AudioInfo(mime_type=mime_type)
    try:
        with wave.open(BytesIO(data)) as recording:
            rate, width = recording.getframerate(), recording.getsampwidth()
            frames = recording.readframes(recording.getnframes())
            seconds = recording.getnframes() / rate if rate else 0
    except (wave.Error, EOFError):
        return AudioInfo(mime_type=mime_type)  # a WAV variant Python can't open; the model may still read it
    if seconds > max_seconds:
        raise AudioError(f"The recording is {seconds:.0f} s long; at most {max_seconds:.0f} s, please")
    peak = _peak(frames, width)
    silent = seconds < MIN_SECONDS or (peak is not None and peak < SILENCE_PEAK)
    return AudioInfo(mime_type=mime_type, seconds=round(seconds, 2), sample_rate=rate, silent=silent)


TONES = ("calm", "happy", "excited", "tired", "stressed", "sad", "angry", "playful", "flirty", "unclear")


class Heard(BaseModel):
    text: str = ""
    english: str = ""
    language: Optional[str] = None
    tone: Optional[str] = None  # how their voice sounded (one of TONES)


HEARD_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}, "english": {"type": "string"},
                   "language": {"type": ["string", "null"]}, "tone": {"type": "string", "enum": list(TONES)}},
    "required": ["text", "english", "language", "tone"],
    "additionalProperties": False,
}


@dataclass
class Transcript:
    text: str
    english: str
    language: Optional[str]
    audio: AudioInfo
    call: Optional[ModelCall]  # None when no model was asked (silence)
    tone: Optional[str] = None  # how their voice sounded; None when not known


def build_speech_prompt(vocabulary: list[str]) -> str:
    words = f"\nNames that may be said (spell them like this): {', '.join(vocabulary)}\n" if vocabulary else ""
    return prompt_template("speech.md").format(vocabulary=words, schema=json.dumps(HEARD_SCHEMA, separators=(",", ":")))


def _whisper(provider, audio: bytes, info: AudioInfo, vocabulary: list[str]) -> tuple[Heard, ModelCall]:
    spec = provider.spec
    call = ModelCall(model_id=spec.id, provider=spec.provider, model=spec.model, attempts=1)
    started = time.monotonic()
    text, usage = provider.transcribe(audio, info.mime_type, ", ".join(vocabulary) or None)
    call.latency_ms, call.usage, call.raw_text = int((time.monotonic() - started) * 1000), usage, text
    call.cost_usd = spec.cost(usage)
    return Heard(text=text, english="", language=provider.options.get("language")), call


def transcribe(provider: Provider, audio: bytes, vocabulary: Optional[list[str]] = None,
               max_seconds: float = 30) -> Transcript:
    """What was said in a recording. Raises AudioError for bad recordings and the AI layer's errors."""
    info = inspect_audio(audio, max_seconds)
    if info.silent:
        return Transcript(text="", english="", language=None, audio=info, call=None)
    vocabulary = vocabulary or []
    if hasattr(provider, "transcribe"):
        heard, call = _whisper(provider, audio, info, vocabulary)
    elif provider.accepts_audio:
        heard, call = run_structured(provider, [ImageInput(data=audio, mime_type=info.mime_type)],
                                     build_speech_prompt(vocabulary), HEARD_SCHEMA, Heard)
    else:
        raise ProviderError(f"Model '{provider.spec.id}' can't hear audio: set SARA_SPEECH_MODEL to a Gemini "
                            "model or a transcription model in models.yaml")
    text = " ".join(heard.text.split())
    english = " ".join(heard.english.split()) or text
    log.info("speech model=%s seconds=%s chars=%d latency_ms=%d", call.model_id, info.seconds, len(text),
             call.latency_ms)
    tone = heard.tone if text and heard.tone in TONES and heard.tone != "unclear" else None
    return Transcript(text=text, english=english if text else "", language=heard.language if text else None,
                      audio=info, call=call, tone=tone)

