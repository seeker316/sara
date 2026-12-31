"""What every speech engine (text to speech) has in common.

A voice is an entry in models.yaml, next to the AI models:

    voices:
      - id: sara                      # the name used in SARA (?voice=sara, "switch to ...")
        engine: piper                 # which adapter makes the sound (app/speech/engines)
        voice: en_US-lessac-medium    # the engine's own voice name
        language: en
        description: English, female, local
        options: {length_scale: 1.0}  # engine settings
        languages: [hi]               # other languages it speaks itself (one voice for both)
        fallback: sara                # the voice that speaks when this one can't (cloud voices)

Adding a voice is a config change; adding an engine is one adapter in app/speech/engines.
"""

import io
import wave
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field


class SpeechError(RuntimeError):
    """The voice can't speak right now (missing file or key, engine failed). `retry_after`: seconds
    until it's worth trying again, when the service said (e.g. a daily quota used up)."""

    def __init__(self, message: str, retry_after: Optional[float] = None):
        super().__init__(message)
        self.retry_after = retry_after


class VoiceSpec(BaseModel):
    id: str = Field(description="Short name used in SARA, e.g. sara or sara-hindi")
    engine: str
    voice: Optional[str] = Field(default=None, description="The engine's voice name")
    model: Optional[str] = Field(default=None, description="The engine's model name, for cloud engines")
    language: Optional[str] = None  # e.g. en, hi
    languages: list[str] = Field(default_factory=list, description="Other languages it speaks itself, e.g. [hi]")
    fallback: Optional[str] = Field(default=None, description="The voice used when this one can't speak "
                                                              "(no internet, no quota, too slow)")
    description: Optional[str] = None
    menu: bool = Field(default=True, description="Shown in the voice menu; false for a voice SARA uses on her "
                                                 "own (the Hindi one, for spoken Hindi) or keeps for tests")
    api_key_env: Optional[str] = None
    base_url: Optional[str] = None
    options: dict[str, Any] = Field(default_factory=dict)


class SpeechEngine(ABC):
    """Turns text into a WAV recording with one voice."""

    name: str = ""

    def __init__(self, spec: VoiceSpec, api_key: Optional[str], voices_dir: Path, http_client: Any = None):
        self.spec = spec
        self.api_key = api_key
        self.voices_dir = voices_dir
        self.http_client = http_client

    def problem(self) -> Optional[str]:
        """Why this voice can't speak (a missing file or key), or None when it can."""
        if self.spec.api_key_env and not self.api_key:
            return f"Voice '{self.spec.id}' needs {self.spec.api_key_env}; add it to the .env file"
        return None

    @abstractmethod
    def synthesize(self, text: str) -> bytes:
        """The text spoken, as WAV bytes."""


def wav_seconds(data: bytes) -> Optional[float]:
    try:
        with wave.open(io.BytesIO(data)) as w:
            return w.getnframes() / float(w.getframerate())
    except (wave.Error, EOFError, ZeroDivisionError):
        return None
