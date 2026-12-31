"""Making speech: what to say -> a WAV, with a cache and speaking ahead.

- **Cache.** Each recording is kept under data/speech/, named by the voice and the words, so
  "Say yes or no." or "Cancelled, nothing changed." is made once. The oldest go when the
  folder is over SARA_SPEECH_CACHE_MB.
- **Ahead.** When a voice command is answered, its reply starts being spoken right away
  (SARA_SPEAK_AHEAD), so it's usually ready by the time the touch screen asks for it. Asking
  while it's still being made waits for that same job instead of starting another.
- **By key.** Each answer names its recording (`speech_url`: /speech/<key>); the words and
  voice are kept beside it, so it can be made again if it was dropped from the cache.
- **In the language spoken.** A Hindi voice gets the reply put in Hindi first (`target`, by
  the command model; app.speech.language). If that fails, the reply is said in English. When
  SARA's own words are in Hindi already (`said`, from app.persona), they are said as they are,
  and the English is kept for a voice that can't speak Hindi.
- **A fallback voice.** A cloud voice (Gemini) names a local one (`fallback`, Piper) that speaks
  when it can't: no internet, no quota, too slow, no key. That recording isn't kept, so the
  next time tries the cloud voice again; after a failure the fallback speaks straight away for
  REST_SECONDS, so a lost connection doesn't make every reply wait.
- One job queue for all of it, so the Jetson's CPU isn't overrun.
- If data/speech can't be written (a container whose data folder isn't writable), recordings
  go to a temporary folder instead, with a warning: speech keeps working, the cache just
  doesn't survive a restart.
"""

import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.ai.base import ProviderError
from app.ai.extract import ExtractionFailedError
from app.ai.registry import ModelRegistry
from app.config import get_settings
from app.speech.base import SpeechError, wav_seconds
from app.speech.language import english_voice, say_in
from app.speech.spoken import spoken

log = logging.getLogger("sara.speech")

MAX_CHARS = 1000
WAIT_SECONDS = 60
REST_SECONDS = 60  # after a cloud voice fails, its fallback speaks this long without trying it
MAX_REST_SECONDS = 24 * 3600  # or as long as the service says (a daily quota used up), at most this


def _duration(seconds: float) -> str:
    hours, minutes = int(seconds // 3600), int(seconds % 3600 // 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{max(minutes, 1)} min"


@dataclass
class Speech:
    wav: bytes
    voice_id: str
    seconds: Optional[float]
    cached: bool  # made earlier (or ahead), not for this request
    latency_ms: int


class Speaker:
    def __init__(self, workers: int = 1):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="speech")
        self._lock = threading.Lock()
        self._jobs: dict[str, Future] = {}
        self._folders: dict[Path, Path] = {}  # the configured folder -> the one used
        self._resting: dict[str, float] = {}  # voice id -> until when its fallback speaks instead
        self._spare: dict[str, tuple[bytes, float]] = {}  # key -> a fallback's recording, until when

    def _folder(self) -> Path:
        """Where recordings go: SARA's speech folder, or a temporary one if that can't be written."""
        wanted = get_settings().speech_cache_dir
        folder = self._folders.get(wanted)
        if folder is None:
            folder = wanted
            try:
                folder.mkdir(parents=True, exist_ok=True)
                if not os.access(folder, os.W_OK):
                    raise PermissionError(f"{folder} is not writable")
            except OSError as exc:
                folder = Path(tempfile.gettempdir()) / "sara-speech"
                folder.mkdir(parents=True, exist_ok=True)
                log.warning("can't keep recordings in %s (%s); using %s, which is cleared on restart",
                            wanted, exc, folder)
            self._folders[wanted] = folder
        return folder

    @staticmethod
    def _key(registry: ModelRegistry, voice_id: str, words: str, target: Optional[str] = None,
             said: Optional[str] = None) -> str:
        spec = registry.voice_spec(voice_id)
        parts = [spec.model_dump(mode="json"), words] + ([target] if target else []) + ([{"said": said}] if said else [])
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]

    def _file(self, key: str) -> Path:
        return self._folder() / f"{key}.wav"

    def _backup(self, registry: ModelRegistry, voice_id: str, target: Optional[str]) -> Optional[str]:
        """The voice that speaks when `voice_id` can't: one for the reply's language, else its fallback."""
        spec = registry.voice_spec(voice_id)
        if not spec.fallback:
            return None
        if target:
            for other in registry.voice_specs():
                if (other.id != voice_id and other.engine == registry.voice_spec(spec.fallback).engine
                        and (other.language or "").split("-")[0] == target
                        and registry.speech_engine(other.id).problem() is None):
                    return other.id
        return spec.fallback if registry.speech_engine(spec.fallback).problem() is None else None

    def _make(self, registry: ModelRegistry, voice_id: str, words: str, key: str,
              target: Optional[str] = None, model_id: Optional[str] = None, said: Optional[str] = None) -> bytes:
        started = time.perf_counter()
        english = words
        engine = registry.speech_engine(voice_id)
        problem = engine.problem()
        resting = self._resting.get(voice_id, 0) > time.monotonic()
        backup = self._backup(registry, voice_id, target) if problem or resting else None
        if problem and backup is None:
            raise SpeechError(problem)
        keep = True
        if target and said:
            words = said
        elif target:
            try:
                words = say_in(registry.provider(model_id), words, target)
            except (ProviderError, ExtractionFailedError, KeyError, ValueError) as exc:
                # say it in English this once (not kept, so the next ask tries the language again)
                log.warning("couldn't put the reply in %s (%s); saying it in English", target, exc)
                keep, target, words = False, None, english
                fallback = english_voice(registry)
                if fallback and not registry.voice_spec(voice_id).languages:
                    engine = registry.speech_engine(fallback)
        if backup is not None:
            wav = self._fall_back(registry, voice_id, backup, words, english, target, problem or "resting")
            keep = False
            self._spare[key] = (wav, time.monotonic() + REST_SECONDS)
        else:
            try:
                wav = engine.synthesize(words)
            except SpeechError as exc:
                backup = self._backup(registry, voice_id, target)
                if backup is None:
                    raise
                rest = min(max(REST_SECONDS, exc.retry_after or 0), MAX_REST_SECONDS)
                self._resting[voice_id] = time.monotonic() + rest
                why = str(exc) + (f"; trying it again in {_duration(rest)}" if rest > REST_SECONDS else "")
                wav = self._fall_back(registry, voice_id, backup, words, english, target, why)
                keep = False
                self._spare[key] = (wav, time.monotonic() + REST_SECONDS)
        spoke = f"{backup} for={voice_id}" if backup is not None else engine.spec.id  # who really spoke
        log.info("speech voice=%s chars=%d seconds=%.1f latency_ms=%d", spoke, len(words),
                 wav_seconds(wav) or 0, (time.perf_counter() - started) * 1000)
        if not keep:
            return wav
        path = self._file(key)
        temporary = path.with_suffix(".part")
        temporary.write_bytes(wav)
        temporary.replace(path)
        self._trim(path.parent)
        return wav

    def _fall_back(self, registry: ModelRegistry, voice_id: str, backup: str, words: str, english: str,
                   target: Optional[str], why: str) -> bytes:
        """`backup` says it instead (not kept): the words in the reply's language if it speaks that,
        else the English."""
        spec = registry.voice_spec(backup)
        same = target and (spec.language or "").split("-")[0] == target
        log.warning("voice %s can't speak (%s); %s speaks instead", voice_id, why[:300], backup)
        return registry.speech_engine(backup).synthesize(words if same or not target else english)

    def _trim(self, folder: Path) -> None:
        limit = get_settings().speech_cache_mb * 1024 * 1024
        files = sorted(folder.glob("*.wav"), key=lambda p: p.stat().st_mtime)
        total = sum(p.stat().st_size for p in files)
        while files and total > limit:
            oldest = files.pop(0)
            total -= oldest.stat().st_size
            oldest.unlink(missing_ok=True)
        week_ago = time.time() - 7 * 86400
        for note in folder.glob("*.json"):  # words of recordings never asked for
            if not note.with_suffix(".wav").exists() and note.stat().st_mtime < week_ago:
                note.unlink(missing_ok=True)

    def _job(self, registry: ModelRegistry, voice_id: str, words: str, target: Optional[str] = None,
             model_id: Optional[str] = None, said: Optional[str] = None) -> tuple[str, Optional[Future], bool]:
        """The cache key, the job making it (None when it's already in the cache), and whether
        that job was already under way."""
        key = self._key(registry, voice_id, words, target, said)
        with self._lock:
            if self._file(key).is_file() or self._spared(key) is not None:
                return key, None, False
            job = self._jobs.get(key)
            if job is not None:
                return key, job, True
            job = self._pool.submit(self._make, registry, voice_id, words, key, target, model_id, said)
            self._jobs[key] = job
            job.add_done_callback(lambda _f: self._forget(key))
            return key, job, False

    def wake(self, voice_id: str) -> None:
        """Try `voice_id` again on the next reply, even if it is resting (e.g. it was chosen again
        after billing was turned on)."""
        self._resting.pop(voice_id, None)

    def _spared(self, key: str) -> Optional[bytes]:
        """A fallback's recording made for this key just now (kept in memory only, so it is asked
        for once more, e.g. by the touch screen after speaking ahead, without making it again)."""
        spare = self._spare.get(key)
        if spare is None or spare[1] < time.monotonic():
            self._spare.pop(key, None)
            return None
        return spare[0]

    def _forget(self, key: str) -> None:
        with self._lock:
            self._jobs.pop(key, None)

    @staticmethod
    def _words(text: str) -> str:
        words = spoken(text)
        if not words:
            raise SpeechError("There's nothing to say")
        if len(words) > MAX_CHARS:
            raise SpeechError(f"That's too long to say (over {MAX_CHARS} characters)")
        return words

    def speak(self, registry: ModelRegistry, voice_id: str, text: str, target: Optional[str] = None,
              model_id: Optional[str] = None, said: Optional[str] = None) -> Speech:
        """`target`: put the (English) words in this language first, with `model_id`; or say
        `said`, the words already in that language."""
        started = time.perf_counter()
        words = self._words(text)
        said = self._said(said) if target else None
        key, job, ahead = self._job(registry, voice_id, words, target, model_id, said)
        spare = self._spared(key) if job is None else None
        if spare is not None:
            wav, cached = spare, True
        elif job is None:
            path = self._file(key)
            wav = path.read_bytes()
            os.utime(path)  # recently used: kept longest
            cached = True
        else:
            wav = job.result(timeout=WAIT_SECONDS)
            cached = ahead
        return Speech(wav=wav, voice_id=voice_id, seconds=wav_seconds(wav), cached=cached,
                      latency_ms=int((time.perf_counter() - started) * 1000))

    def prepare(self, registry: ModelRegistry, voice_id: str, text: str, ahead: bool = True,
                target: Optional[str] = None, model_id: Optional[str] = None,
                said: Optional[str] = None) -> Optional[str]:
        """A key for these words in this voice (for /speech/<key>), started now when `ahead`.
        `said`: the words already in `target`'s language. None when it can't be said; problems
        are logged, and reported when it's asked for."""
        try:
            words = self._words(text)
            said = self._said(said) if target else None
            key = self._key(registry, voice_id, words, target, said)
        except (SpeechError, KeyError) as exc:
            log.info("nothing to speak: %s", exc)
            return None
        note = self._file(key).with_suffix(".json")
        note.write_text(json.dumps({"voice": voice_id, "words": words, "target": target, "model": model_id,
                                     "said": said}, ensure_ascii=False))
        if ahead and (registry.speech_engine(voice_id).problem() is None or registry.voice_spec(voice_id).fallback):
            _key, job, _ahead = self._job(registry, voice_id, words, target, model_id, said)
            if job is not None:
                job.add_done_callback(lambda f: f.exception() and log.warning("speaking ahead failed: %s",
                                                                              f.exception()))
        return key

    def fetch(self, registry: ModelRegistry, key: str) -> Speech:
        """The recording named by prepare(); made now if it isn't ready. KeyError if unknown."""
        started = time.perf_counter()
        path = self._file(key)
        with self._lock:
            job = self._jobs.get(key)
        spare = self._spared(key) if job is None else None
        if spare is not None:
            wav, cached = spare, True
            voice_id = self._voice_of(key)
        elif job is None and path.is_file():
            os.utime(path)
            wav, cached = path.read_bytes(), True
            voice_id = self._voice_of(key)
        elif job is not None:
            wav, cached = job.result(timeout=WAIT_SECONDS), True
            voice_id = self._voice_of(key)
        else:
            note = path.with_suffix(".json")
            if not note.is_file():
                raise KeyError(key)
            meta = json.loads(note.read_text())
            return self.speak(registry, meta["voice"], meta["words"], meta.get("target"), meta.get("model"),
                              meta.get("said"))
        return Speech(wav=wav, voice_id=voice_id, seconds=wav_seconds(wav), cached=cached,
                      latency_ms=int((time.perf_counter() - started) * 1000))

    def _said(self, said: Optional[str]) -> Optional[str]:
        """Words already in the reply's language, ready to say (None when there are none)."""
        if not said:
            return None
        try:
            return self._words(said)
        except SpeechError:
            return None

    def _voice_of(self, key: str) -> str:
        note = self._file(key).with_suffix(".json")
        try:
            return json.loads(note.read_text())["voice"]
        except (OSError, ValueError, KeyError):
            return ""


_speaker: Optional[Speaker] = None


def get_speaker() -> Speaker:
    global _speaker
    if _speaker is None:
        _speaker = Speaker()
    return _speaker
