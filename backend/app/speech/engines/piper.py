"""Piper: a local voice that runs on the CPU (the Jetson manages about 3x faster than real time).

`voice` is a Piper voice name; its files (<voice>.onnx and <voice>.onnx.json) are in the voices
folder. Download one with:

    python -m piper_tts.download_voices --download-dir <voices folder> en_US-lessac-medium

options (all optional): length_scale (above 1 is slower), speaker_id (voices with several
speakers), volume, noise_scale, noise_w_scale, sentence_silence (seconds between sentences).

One voice is kept in memory at a time (a medium voice takes about 250 MB on the Jetson);
switching voices loads the new one in its place.
"""

import io
import threading
import wave
from pathlib import Path
from typing import Any, Optional

from app.speech.base import SpeechEngine, SpeechError

_OPTIONS = {"length_scale", "speaker_id", "volume", "noise_scale", "noise_w_scale", "sentence_silence"}

_lock = threading.Lock()  # one synthesis at a time, so the Jetson's CPU and memory aren't overrun
_loaded: Optional[tuple[Path, Any]] = None


def _unload() -> None:
    global _loaded
    _loaded = None


class PiperEngine(SpeechEngine):
    name = "piper"

    @property
    def path(self) -> Path:
        return self.voices_dir / f"{self.spec.voice}.onnx"

    def problem(self) -> Optional[str]:
        if not self.spec.voice:
            return f"Voice '{self.spec.id}' needs a Piper voice name"
        try:
            import piper_tts  # noqa: F401
        except ImportError:
            return "piper-tts is not installed"
        if not self.path.is_file() or not self.path.with_suffix(".onnx.json").is_file():
            return (f"Piper voice file {self.path.name} is missing in {self.voices_dir}; download it with: "
                    f"python -m piper_tts.download_voices --download-dir {self.voices_dir} {self.spec.voice}")
        unknown = set(self.spec.options) - _OPTIONS
        if unknown:
            return f"Unknown Piper options {sorted(unknown)}; known: {sorted(_OPTIONS)}"
        return None

    def _voice(self) -> Any:
        global _loaded
        if _loaded is None or _loaded[0] != self.path:
            from piper_tts import PiperVoice
            _loaded = None  # let the old voice go before loading the new one
            _loaded = (self.path, PiperVoice.load(self.path))
        return _loaded[1]

    def synthesize(self, text: str) -> bytes:
        problem = self.problem()
        if problem:
            raise SpeechError(problem)
        from piper_tts import SynthesisConfig
        config = SynthesisConfig(**self.spec.options)
        buffer = io.BytesIO()
        with _lock:
            try:
                voice = self._voice()
                with wave.open(buffer, "wb") as wav:
                    voice.synthesize_wav(text, wav, syn_config=config)
            except Exception as exc:  # onnxruntime and espeak errors have no common type
                raise SpeechError(f"Piper couldn't speak with '{self.spec.id}': {exc}") from exc
        return buffer.getvalue()
