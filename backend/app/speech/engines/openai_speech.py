"""A voice from a service that offers POST /audio/speech the way OpenAI does: OpenAI itself, or
a compatible server (set base_url), including one running at home.

`model` and `voice` are the service's names. options (optional): speed, instructions (how to
speak, for models that take them, e.g. "warm, Indian English").
"""

import httpx

from app.speech.base import SpeechEngine, SpeechError

DEFAULT_BASE_URL = "https://api.openai.com/v1"
TIMEOUT = 30


class OpenAISpeechEngine(SpeechEngine):
    name = "openai_speech"

    def problem(self):
        if not self.spec.model or not self.spec.voice:
            return f"Voice '{self.spec.id}' needs a model and a voice name"
        return super().problem()

    def synthesize(self, text: str) -> bytes:
        problem = self.problem()
        if problem:
            raise SpeechError(problem)
        body = {"model": self.spec.model, "voice": self.spec.voice, "input": text, "response_format": "wav"}
        body.update({k: v for k, v in self.spec.options.items() if k in ("speed", "instructions")})
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        url = (self.spec.base_url or DEFAULT_BASE_URL).rstrip("/") + "/audio/speech"
        client = self.http_client or httpx.Client(timeout=TIMEOUT)
        try:
            response = client.post(url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise SpeechError(f"Can't reach the speech service for '{self.spec.id}': {exc}") from exc
        finally:
            if self.http_client is None:
                client.close()
        if response.status_code != 200:
            raise SpeechError(f"The speech service answered {response.status_code} for '{self.spec.id}': "
                              f"{response.text[:200]}")
        if not response.content.startswith(b"RIFF"):
            raise SpeechError(f"The speech service didn't send WAV audio for '{self.spec.id}'")
        return response.content
