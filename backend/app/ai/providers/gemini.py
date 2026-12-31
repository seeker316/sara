"""Google Gemini, through the official google-genai SDK.

models.yaml options:
  structured: true      # enforce the JSON Schema (response_json_schema); false = JSON mode only
  temperature: 0
  max_output_tokens: 8192
  retries: 3            # extra attempts on 429 / 5xx / network errors (waits 2, 4, 8 s)
"""

import json
import logging
import time
from typing import Any, Optional

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.ai.base import ImageInput, Provider, ProviderError, QuotaError, RawResponse, Usage
from app.ai.rest import duration, retry_after

log = logging.getLogger("sara.ai.gemini")

_OK_FINISH = {"STOP", "FINISH_REASON_UNSPECIFIED", None}
_RETRY_CODES = {429, 500, 502, 503, 504}


SHORT_WAIT = 10  # a 429 asking to wait longer than this isn't retried here


def _quota_left(exc: Exception) -> Optional[float]:
    """Seconds until the quota is back, for a 429 that won't clear within SHORT_WAIT (a daily
    limit, or a per-minute one with a long wait); None for anything else."""
    if getattr(exc, "code", None) != 429:
        return None
    message = str(exc)
    wait = retry_after(message)
    if wait is None and "per day" in message.lower():
        wait = 3600.0  # a daily limit without a time: look again in an hour
    return wait if wait is not None and wait > SHORT_WAIT else None


DEFAULT_TIMEOUT = 120  # seconds; the others' HTTP clients have one too


class GeminiProvider(Provider):
    accepts_audio = True  # Gemini hears WAV, MP3, AAC, OGG and FLAC
    searches_web = True  # grounding with Google Search
    sleep = staticmethod(time.sleep)  # replaced in tests

    def __init__(self, spec, api_key: Optional[str], http_client: Any = None):
        super().__init__(spec, api_key, http_client)
        seconds = float(self.options.get("timeout", DEFAULT_TIMEOUT))  # a call that never answers
        self.client = http_client or genai.Client(api_key=api_key,
                                                  http_options=types.HttpOptions(timeout=int(seconds * 1000)))

    def _call(self, contents: list[Any], config: dict[str, Any]) -> Any:
        retries = int(self.options.get("retries", 3))
        for attempt in range(retries + 1):
            last = attempt == retries
            try:
                return self.client.models.generate_content(
                    model=self.spec.model,
                    contents=contents,
                    config=types.GenerateContentConfig(**config),
                )
            except genai_errors.APIError as exc:
                quota = _quota_left(exc)
                if quota is not None:  # used up for a while: retrying now only wastes time
                    raise QuotaError(f"Gemini's quota for '{self.spec.id}' is used up; it can be tried again "
                                     f"in {duration(quota)}", retry_after=quota) from exc
                if exc.code not in _RETRY_CODES or last:
                    raise ProviderError(f"Gemini error {exc.code}: {exc.message}") from exc
                reason = f"error {exc.code}"  # 429 = too many requests (free tier: per-minute limits)
            except Exception as exc:  # network problems surface as httpx errors
                if last or "Timeout" in type(exc).__name__:  # no answer in DEFAULT_TIMEOUT: don't wait again
                    raise ProviderError(f"Gemini request failed: {exc}") from exc
                reason = type(exc).__name__
            log.warning("gemini %s: %s, retrying in %d s", self.spec.model, reason, 2 ** (attempt + 1))
            self.sleep(2 ** (attempt + 1))
        raise AssertionError("unreachable")

    def generate(self, prompt: str, images: list[ImageInput], schema: dict) -> RawResponse:
        config: dict[str, Any] = {
            "response_mime_type": "application/json",
            "temperature": self.options.get("temperature", 0),
        }
        if self.options.get("structured", True):
            config["response_json_schema"] = schema
        if "max_output_tokens" in self.options:
            config["max_output_tokens"] = self.options["max_output_tokens"]

        contents: list[Any] = [types.Part.from_bytes(data=img.data, mime_type=img.mime_type) for img in images]
        contents.append(prompt)
        return self._raw(self._call(contents, config))

    def generate_with_search(self, prompt: str, schema: dict) -> tuple[RawResponse, list[dict]]:
        config: dict[str, Any] = {"temperature": self.options.get("temperature", 0),
                                  "tools": [types.Tool(google_search=types.GoogleSearch())]}
        if "max_output_tokens" in self.options:
            config["max_output_tokens"] = self.options["max_output_tokens"]
        try:  # newer models take a schema together with search
            response = self._call([prompt], {**config, "response_mime_type": "application/json",
                                             "response_json_schema": schema})
        except ProviderError as exc:
            if "400" not in str(exc):
                raise
            log.info("gemini %s: no schema with search, asking for JSON in the prompt", self.spec.model)
            response = self._call([prompt + "\nReply with JSON only, following this JSON Schema: "
                                   + json.dumps(schema)], config)
        pages: list[dict] = []
        candidate = response.candidates[0] if response.candidates else None
        meta = getattr(candidate, "grounding_metadata", None)
        for chunk in getattr(meta, "grounding_chunks", None) or []:
            web = getattr(chunk, "web", None)
            if web is not None and getattr(web, "uri", None):
                pages.append({"title": getattr(web, "title", None) or "", "url": web.uri})
        return self._raw(response), pages

    @staticmethod
    def _raw(response: Any) -> RawResponse:
        finish = None
        if response.candidates:
            reason = response.candidates[0].finish_reason
            finish = getattr(reason, "value", reason)
        usage = Usage()
        meta = response.usage_metadata
        if meta is not None:
            usage = Usage(
                input_tokens=meta.prompt_token_count or 0,
                output_tokens=(meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0),
            )
        text = response.text or ""
        return RawResponse(text=text, usage=usage, stop_reason=finish,
                           ok=finish in _OK_FINISH and bool(text))
