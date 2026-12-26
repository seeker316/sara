"""Anthropic Claude, through the official anthropic SDK.

Credentials: api_key_env (e.g. ANTHROPIC_API_KEY) if set, otherwise whatever the SDK finds
itself (ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN in the environment, or an `ant auth login` profile).

models.yaml options:
  structured: true      # output_config.format with the JSON Schema
  effort: medium        # low | medium | high | xhigh | max (only on models that support it)
  fallbacks: default    # server-side refusal fallback (Claude API only; not for Haiku)
  max_tokens: 16000
"""

import base64
from typing import Any, Optional

import anthropic

from app.ai.base import ImageInput, MissingKeyError, Provider, ProviderError, RawResponse, Usage

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider(Provider):
    requires_key = False  # the SDK can also use an `ant auth login` profile

    def __init__(self, spec, api_key: Optional[str], http_client: Any = None):
        super().__init__(spec, api_key, http_client)
        kwargs: dict[str, Any] = {"timeout": 300.0}
        if api_key:
            kwargs["api_key"] = api_key
        if spec.base_url:
            kwargs["base_url"] = spec.base_url
        if http_client is not None:
            kwargs["http_client"] = http_client
        self.client = anthropic.Anthropic(**kwargs)

    def generate(self, prompt: str, images: list[ImageInput], schema: dict) -> RawResponse:
        content: list[dict] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": img.mime_type,
                    "data": base64.standard_b64encode(img.data).decode("ascii"),
                },
            }
            for img in images
        ]
        content.append({"type": "text", "text": prompt})

        output_config: dict[str, Any] = {}
        if self.options.get("structured", True):
            output_config["format"] = {"type": "json_schema", "schema": schema}
        if "effort" in self.options:
            output_config["effort"] = self.options["effort"]

        params: dict[str, Any] = {
            "model": self.spec.model,
            "max_tokens": self.options.get("max_tokens", 16000),
            "messages": [{"role": "user", "content": content}],
        }
        if output_config:
            params["output_config"] = output_config

        try:
            fallbacks = self.options.get("fallbacks")
            if fallbacks:
                response = self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks=fallbacks, **params)
            else:
                response = self.client.messages.create(**params)
        except anthropic.AuthenticationError as exc:
            raise ProviderError(f"Claude rejected the credentials: {exc.message}") from exc
        except anthropic.RateLimitError as exc:
            raise ProviderError(f"Claude rate limit reached (after retries): {exc.message}") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"Claude error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError(f"Could not reach Claude: {exc}") from exc
        except TypeError as exc:
            # The SDK raises TypeError before sending when it finds no credentials at all.
            if "authentication" not in str(exc).lower():
                raise
            raise MissingKeyError(
                f"No Claude credentials: set {self.spec.api_key_env or 'ANTHROPIC_API_KEY'} in .env "
                "or run `ant auth login`"
            ) from exc

        usage = Usage(response.usage.input_tokens or 0, response.usage.output_tokens or 0)
        if response.stop_reason == "refusal":
            raise ProviderError("Claude declined this request (refusal)")
        # Any stop other than end_turn (max_tokens, schema_enforcement_failed) means discard the output.
        text = next((block.text for block in reversed(response.content) if block.type == "text"), "")
        return RawResponse(text=text, usage=usage, stop_reason=response.stop_reason,
                           ok=response.stop_reason == "end_turn" and bool(text))
