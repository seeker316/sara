"""The speaker model: a recording in, a voiceprint (a unit-length float32 vector) out."""

import logging
import threading
import wave
from concurrent.futures import Future, ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Optional

import numpy as np

from app.config import get_settings

log = logging.getLogger("sara.voiceid")

RATE = 16000  # what the model was trained on
MIN_SECONDS = 1.5  # shorter says too little about a voice
QUIET_PEAK = 0.01  # a recording this quiet is silence

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voiceid")
_lock = threading.Lock()
_loaded: dict[Path, object] = {}


def model_file() -> Optional[Path]:
    return get_settings().resolve_voiceid_model()


def model_name() -> Optional[str]:
    """The model's file name, kept with each print: prints of another model aren't compared."""
    path = model_file()
    return path.name if path else None


def enabled() -> bool:
    return model_name() is not None


def decode(audio: bytes) -> Optional[tuple[int, np.ndarray]]:
    """A WAV (16-bit, mono or stereo) as its rate and float samples; None for anything else."""
    try:
        with wave.open(BytesIO(audio)) as recording:
            rate, width, channels = recording.getframerate(), recording.getsampwidth(), recording.getnchannels()
            frames = recording.readframes(recording.getnframes())
    except (wave.Error, EOFError):
        return None
    if width != 2 or not rate or not frames:
        return None
    samples = np.frombuffer(frames[: len(frames) - len(frames) % (2 * channels)], dtype="<i2").astype(np.float32)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return rate, samples / 32768.0


def _lowpass(cutoff: float, taps: int = 129) -> np.ndarray:
    """A windowed-sinc low-pass filter; `cutoff` as a fraction of the Nyquist frequency."""
    n = np.arange(taps) - (taps - 1) / 2
    return (cutoff * np.sinc(cutoff * n) * np.kaiser(taps, 8.0)).astype(np.float32)


def _to_model_rate(rate: int, samples: np.ndarray) -> tuple[int, np.ndarray]:
    """8 kHz up and 32 or 48 kHz down to 16 kHz (filtered: the model hears the difference);
    any other rate is left to sherpa-onnx's own resampler."""
    if rate == RATE:
        return rate, samples
    if RATE % rate == 0:  # up: put zeros between, then filter out the mirror image
        factor = RATE // rate
        stuffed = np.zeros(len(samples) * factor, dtype=np.float32)
        stuffed[::factor] = samples
        return RATE, np.convolve(stuffed, _lowpass(1 / factor) * factor, mode="same").astype(np.float32)
    if rate % RATE == 0:  # down: filter, then keep every n-th sample
        factor = rate // RATE
        return RATE, np.convolve(samples, _lowpass(1 / factor), mode="same")[::factor].astype(np.float32)
    return rate, samples


def _extractor(path: Path):
    with _lock:
        if path not in _loaded:
            import sherpa_onnx  # only when voices are recognised
            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(path), num_threads=2)
            _loaded[path] = sherpa_onnx.SpeakerEmbeddingExtractor(config)
            log.info("voiceid: loaded %s", path.name)
        return _loaded[path]


def embed(audio: bytes) -> Optional[np.ndarray]:
    """The voiceprint of a recording, or None (no model, not a WAV, too short or silent)."""
    path = model_file()
    decoded = decode(audio) if path else None
    if decoded is None:
        return None
    rate, samples = decoded
    if len(samples) < MIN_SECONDS * rate or float(np.max(np.abs(samples))) < QUIET_PEAK:
        return None
    extractor = _extractor(path)
    stream = extractor.create_stream()
    stream.accept_waveform(*_to_model_rate(rate, samples))
    stream.input_finished()
    if not extractor.is_ready(stream):
        return None
    vector = np.asarray(extractor.compute(stream), dtype=np.float32)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm else None


def _safe_embed(audio: bytes) -> Optional[np.ndarray]:
    try:
        return embed(audio)
    except Exception as exc:  # recognising a voice must never cost the reply
        log.warning("voiceid: couldn't make a voiceprint: %s", exc)
        return None


def listen(audio: bytes) -> Optional[Future]:
    """Start making the recording's voiceprint (while it is being transcribed); None when off."""
    if not enabled() or not audio:
        return None
    return _pool.submit(_safe_embed, audio)
