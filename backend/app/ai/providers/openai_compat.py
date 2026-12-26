"""Any service with an OpenAI-style /chat/completions endpoint: OpenAI, OpenRouter, Ollama,
LM Studio, Groq and many more. Plain HTTP, because this endpoint is the shared standard.

models.yaml:
  provider: openai          # base_url defaults to https://api.openai.com/v1, key required
  provider: openai_compat   # set base_url, e.g. https://openrouter.ai/api/v1 or http://localhost:11434/v1
options:
  json_mode: schema | json_object | none   (default: schema for openai, json_object otherwise)
  temperature, max_tokens, max_completion_tokens, reasoning_effort: passed through if set
  headers: {extra: header}                  (e.g. OpenRouter's HTTP-Referer)
"""

import base64
import time
from typing import Any, Optional

import httpx

from app.ai.base import ImageInput, Provider, ProviderError, RawResponse, Usage

_PASSTHROUGH = ("temperature", "max_tokens", "max_completion_tokens", "reasoning_effort", "top_p")
_RETRY_STATUS = {429, 500, 502, 503, 504}


class OpenAICompatProvider(Provider):
    requires_key = False  # local servers such as Ollama need none
    default_base_url: Optional[str] = None
    default_json_mode = "json_object"

    def __init__(self, spec, api_key: Optional[str], http_client: Any = None):
        super().__init__(spec, api_key, http_client)
        base_url = spec.base_url or self.default_base_url
        if not base_url:
            raise ProviderError(f"Model '{spec.id}' needs a base_url in models.yaml")
        self.base_url = base_url.rstrip("/")
        self.http: httpx.Client = http_client or httpx.Client(timeout=300.0)

    def _body(self, prompt: str, images: list[ImageInput], schema: dict) -> dict:
        content: list[dict] = [{"type": "text", "text": prompt}]
        for img in images:
            encoded = base64.b64encode(img.data).decode("ascii")
            content.append({"type": "image_url", "image_url": {"url": f"data:{img.mime_type};base64,{encoded}"}})
        body: dict[str, Any] = {"model": self.spec.model, "messages": [{"role": "user", "content": content}]}

        mode = self.options.get("json_mode", self.default_json_mode)
        if mode == "schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "grocery_extraction", "schema": schema, "strict": True},
            }
        elif mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        for key in _PASSTHROUGH:
            if key in self.options:
                body[key] = self.options[key]
        return body

    def _post(self, body: dict) -> httpx.Response:
        headers = dict(self.options.get("headers", {}))
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        url = f"{self.base_url}/chat/completions"
        for attempt in range(3):
            try:
                response = self.http.post(url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise ProviderError(f"Could not reach {self.base_url}: {exc}") from exc
            else:
                if response.status_code not in _RETRY_STATUS or attempt == 2:
                    return response
            time.sleep(2 ** attempt)
        raise AssertionError("unreachable")

    def generate(self, prompt: str, images: list[ImageInput], schema: dict) -> RawResponse:
        response = self._post(self._body(prompt, images, schema))
        if response.status_code >= 400:
            raise ProviderError(f"{self.spec.provider} error {response.status_code}: {response.text[:500]}")
        try:
            data = response.json()
            choice = data["choices"][0]
        except (ValueError, KeyError, IndexError) as exc:
            raise ProviderError(f"Unexpected response from {self.base_url}: {response.text[:300]}") from exc

        text = (choice.get("message") or {}).get("content") or ""
        finish = choice.get("finish_reason")
        usage_data = data.get("usage") or {}
        usage = Usage(usage_data.get("prompt_tokens") or 0, usage_data.get("completion_tokens") or 0)
        return RawResponse(text=text, usage=usage, stop_reason=finish,
                           ok=finish in ("stop", None) and bool(text))


class OpenAIProvider(OpenAICompatProvider):
    requires_key = True
    default_base_url = "https://api.openai.com/v1"
    default_json_mode = "schema"
