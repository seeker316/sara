"""Speech to text over the OpenAI-style /audio/transcriptions endpoint: OpenAI (gpt-4o-mini-transcribe,
whisper-1), Groq (whisper-large-v3) or a Whisper server on your own machine. Plain HTTP.

models.yaml:
  - id: groq-whisper
    provider: openai_transcribe
    model: whisper-large-v3
    base_url: https://api.groq.com/openai/v1     # default: https://api.openai.com/v1
    api_key_env: GROQ_API_KEY                    # local servers need none
    options:
      language: hi                               # optional: the main language spoken

These models only transcribe: use them as SARA_SPEECH_MODEL, not for photos.
"""

import time
from typing import Any, Optional

import httpx

from app.ai.base import ImageInput, Provider, ProviderError, RawResponse, Usage

_RETRY_STATUS = {429, 500, 502, 503, 504}


class WhisperProvider(Provider):
    requires_key = False
    accepts_audio = True
    default_base_url = "https://api.openai.com/v1"

    def __init__(self, spec, api_key: Optional[str], http_client: Any = None):
        super().__init__(spec, api_key, http_client)
        self.base_url = (spec.base_url or self.default_base_url).rstrip("/")
        self.http: httpx.Client = http_client or httpx.Client(timeout=60.0)

    def generate(self, prompt: str, images: list[ImageInput], schema: dict) -> RawResponse:
        raise ProviderError(f"Model '{self.spec.id}' only turns speech into text; it can't read photos")

    def transcribe(self, audio: bytes, mime_type: str, prompt: Optional[str] = None) -> tuple[str, Usage]:
        """The words spoken in `audio`. `prompt` can list names it should spell right."""
        data: dict[str, Any] = {"model": self.spec.model, "response_format": "json"}
        if prompt:
            data["prompt"] = prompt[:800]
        if self.options.get("language"):
            data["language"] = self.options["language"]
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        extension = {"audio/wav": "wav", "audio/mpeg": "mp3", "audio/ogg": "ogg", "audio/flac": "flac",
                     "audio/webm": "webm"}.get(mime_type, "wav")
        url = f"{self.base_url}/audio/transcriptions"
        for attempt in range(3):
            try:
                response = self.http.post(url, data=data, headers=headers,
                                          files={"file": (f"speech.{extension}", audio, mime_type)})
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise ProviderError(f"Could not reach {self.base_url}: {exc}") from exc
            else:
                if response.status_code not in _RETRY_STATUS or attempt == 2:
                    break
            time.sleep(2 ** attempt)
        if response.status_code >= 400:
            raise ProviderError(f"{self.spec.provider} error {response.status_code}: {response.text[:500]}")
        try:
            body = response.json()
        except ValueError as exc:
            raise ProviderError(f"{self.spec.provider} sent something that isn't JSON") from exc
        usage = body.get("usage") or {}
        return str(body.get("text") or "").strip(), Usage(int(usage.get("input_tokens") or 0),
                                                         int(usage.get("output_tokens") or 0))
