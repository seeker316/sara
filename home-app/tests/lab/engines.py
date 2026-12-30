"""Voices to compare in the lab, written as adapters for the backend (backend/app/speech/engines), so
the one you pick can be copied there and added to ENGINES. Each turns text into WAV bytes."""
import base64
import io
import wave

import httpx

from app.speech.base import SpeechEngine, SpeechError
from app.speech.engines import ENGINES


class CloudEngine(SpeechEngine):
    def send(self, url, headers, body):
        if self.problem():
            raise SpeechError(self.problem())
        client = self.http_client or httpx.Client(timeout=60)
        try:
            answer = client.post(url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise SpeechError(f"Can't reach the service for '{self.spec.id}': {exc}") from exc
        finally:
            if self.http_client is None:
                client.close()
        if answer.status_code != 200:
            raise SpeechError(f"The service answered {answer.status_code} for '{self.spec.id}': {answer.text[:300]}")
        return answer.json()

    def wav(self, data):
        try:
            sound = base64.b64decode(data)
        except (TypeError, ValueError):
            sound = b""
        if not sound.startswith(b"RIFF"):
            raise SpeechError(f"The service didn't send WAV audio for '{self.spec.id}'")
        return sound


class GeminiSpeechEngine(CloudEngine):
    """options: style, in plain words ("warm, slow"). Tags like <laugh> or <short pause> go in the text."""
    name = "gemini_speech"

    def synthesize(self, text):
        content = {"type": "text", "text": text}
        if self.spec.options.get("style"):
            content["annotations"] = [{"type": "speech_metadata", "style": self.spec.options["style"]}]
        answer = self.send("https://generativelanguage.googleapis.com/v1beta/interactions",
                           {"x-goog-api-key": self.api_key or ""},
                           {"model": self.spec.model, "input": [{"type": "user_input", "content": [content]}],
                            "response_format": {"type": "audio"},
                            "generation_config": {"speech_config": [{"voice": self.spec.voice}]}})
        sounds = [part.get("data") for step in answer.get("steps", []) if step.get("type") == "model_output"
                  for part in step.get("content", []) if part.get("type") == "audio"]
        return self.wav(sounds[-1] if sounds else None)


class SarvamEngine(CloudEngine):
    """options: pace, temperature (v3), pitch and loudness (v4 Flash)."""
    name = "sarvam"

    def synthesize(self, text):
        body = {"text": text, "target_language_code": f"{self.spec.language or 'hi'}-IN", "model": self.spec.model,
                "speaker": self.spec.voice, "speech_sample_rate": 24000, **self.spec.options}
        answer = self.send("https://api.sarvam.ai/text-to-speech", {"api-subscription-key": self.api_key or ""}, body)
        return self.wav((answer.get("audios") or [None])[0])


_kokoro = {}


class KokoroEngine(SpeechEngine):
    """Runs on this computer. options: speed."""
    name = "kokoro"

    def files(self):
        return self.voices_dir / (self.spec.model or "kokoro-v1.0.int8.onnx"), self.voices_dir / "voices-v1.0.bin"

    def problem(self):
        try:
            import kokoro_onnx  # noqa: F401
        except ImportError:
            return "Kokoro is not downloaded yet"
        return None if all(f.is_file() for f in self.files()) else "Kokoro is not downloaded yet"

    def synthesize(self, text):
        if self.problem():
            raise SpeechError(self.problem())
        import numpy
        from kokoro_onnx import Kokoro
        paths = self.files()
        try:
            if paths not in _kokoro:
                _kokoro[paths] = Kokoro(*map(str, paths))
            samples, rate = _kokoro[paths].create(text, voice=self.spec.voice, speed=float(self.spec.options.get("speed", 1)),
                                                  lang="hi" if self.spec.language == "hi" else "en-us")
        except Exception as exc:  # onnxruntime and espeak errors have no common type
            raise SpeechError(f"Kokoro couldn't speak with '{self.spec.id}': {exc}") from exc
        out = io.BytesIO()
        with wave.open(out, "wb") as sound:
            sound.setnchannels(1), sound.setsampwidth(2), sound.setframerate(rate)
            sound.writeframes((numpy.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
        return out.getvalue()


ENGINES.update(gemini_speech=GeminiSpeechEngine, sarvam=SarvamEngine, kokoro=KokoroEngine)


def slider(name, low, high, start):
    return {"name": name, "min": low, "max": high, "value": start}


def controls(spec):
    """What can be changed for a voice, and how far."""
    if spec.engine == "gemini_speech":
        return [{"name": "style", "value": spec.options.get("style", "")}]
    found = {"piper": [slider("length_scale", 0.6, 1.8, 1), slider("noise_scale", 0, 1.2, 0.667), slider("noise_w_scale", 0, 1.2, 0.8)],
             "kokoro": [slider("speed", 0.6, 1.6, 1)],
             "sarvam": [slider("pace", 0.5, 2, 1)] + ([slider("temperature", 0.01, 1, 0.6)] if spec.model == "bulbul:v3" else
                                                      [slider("pitch", -0.5, 0.5, 0), slider("loudness", 0.1, 2.5, 1)])}
    return [{**c, "value": spec.options.get(c["name"], c["value"])} for c in found.get(spec.engine, [])]


# What speaking costs, as published in December 2026: (per hour of speech, $) or (per 1,000 characters, Rs)
PRICES = {"gemini-3.8-flash-lite-tts": ("hour", 1.08), "gemini-3.8-flash-tts": ("hour", 1.62),
          "bulbul:v4-flash": ("chars", 2.0), "bulbul:v3": ("chars", 3.0)}


def cost(spec, text, seconds):
    kind, price = PRICES.get(spec.model, (None, 0))
    if kind == "hour":
        return f"${price * (seconds or 0) / 3600:.5f} (free tier: $0)"
    return f"₹{price * len(text) / 1000:.2f}" if kind else "free, on this computer"
