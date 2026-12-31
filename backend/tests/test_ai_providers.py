"""Each adapter builds the right request and reads the right response fields (no network, no keys)."""

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx
import httpx2
import pytest
from google.genai import errors as genai_errors
from google.genai import types as genai_types

from app.ai.base import ImageInput, MissingKeyError, ProviderError
from app.ai.providers.anthropic import FALLBACK_BETA, AnthropicProvider
from app.ai.providers.gemini import GeminiProvider
from app.ai.providers.openai_compat import OpenAICompatProvider, OpenAIProvider
from app.ai.registry import ModelRegistry, ModelSpec, ModelsConfig, UnknownModelError
from app.ai.schema import EXTRACTION_JSON_SCHEMA

IMG = ImageInput(b"\xff\xd8fake-jpeg", "image/jpeg")
B64 = base64.b64encode(IMG.data).decode()
ANSWER = '{"image_kind": "single_item", "items": [], "notes": null}'


def spec(provider, **kw):
    return ModelSpec(id=f"{provider}-test", provider=provider, model=kw.pop("model", "m-1"), **kw)


# ---------- OpenAI-compatible ----------

def _openai_reply(text=ANSWER, finish="stop"):
    return {"choices": [{"message": {"content": text}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 80}}


def test_openai_request_and_response():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=_openai_reply())

    provider = OpenAIProvider(spec("openai"), "sk-test", httpx.Client(transport=httpx.MockTransport(handler)))
    raw = provider.generate("prompt", [IMG], EXTRACTION_JSON_SCHEMA)

    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    content = seen["body"]["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "prompt"}
    assert content[1]["image_url"]["url"] == f"data:image/jpeg;base64,{B64}"
    assert seen["body"]["response_format"]["type"] == "json_schema"
    assert seen["body"]["response_format"]["json_schema"]["strict"] is True
    assert raw.ok and raw.text == ANSWER and raw.usage.input_tokens == 1200 and raw.usage.output_tokens == 80


def test_openai_compat_json_object_mode_without_key():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=_openai_reply())

    s = spec("openai_compat", base_url="http://localhost:11434/v1/", options={"temperature": 0})
    provider = OpenAICompatProvider(s, None, httpx.Client(transport=httpx.MockTransport(handler)))
    provider.generate("p", [IMG], EXTRACTION_JSON_SCHEMA)
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert seen["body"]["temperature"] == 0
    assert seen["auth"] is None


def test_openai_compat_truncated_answer_is_not_ok():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=_openai_reply(finish="length"))))
    raw = OpenAICompatProvider(spec("openai_compat", base_url="http://x/v1"), None, client).generate("p", [IMG], {})
    assert raw.ok is False


def test_openai_compat_http_error(monkeypatch):
    monkeypatch.setattr("app.ai.providers.openai_compat.time.sleep", lambda s: None)
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401, text="bad key")))
    with pytest.raises(ProviderError, match="401"):
        OpenAIProvider(spec("openai"), "k", client).generate("p", [IMG], {})


def test_openai_compat_needs_base_url():
    with pytest.raises(ProviderError, match="base_url"):
        OpenAICompatProvider(spec("openai_compat"), None)


# ---------- Anthropic ----------

def _claude_reply(text=ANSWER, stop="end_turn"):
    return {
        "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
        "content": [{"type": "text", "text": text}], "stop_reason": stop, "stop_sequence": None,
        "usage": {"input_tokens": 1500, "output_tokens": 300},
    }


def _claude_client(reply, seen):
    def handler(request: httpx2.Request):
        seen["path"] = request.url.path
        seen["beta"] = request.headers.get("anthropic-beta")
        seen["body"] = json.loads(request.content)
        return httpx2.Response(200, json=reply)

    return anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))


def test_anthropic_request_with_schema_effort_and_fallbacks():
    seen = {}
    s = spec("anthropic", model="claude-opus-5-6", options={"effort": "medium", "fallbacks": "default"})
    raw = AnthropicProvider(s, "sk-ant-test", _claude_client(_claude_reply(), seen)).generate(
        "prompt", [IMG], EXTRACTION_JSON_SCHEMA)

    body = seen["body"]
    assert seen["path"] == "/v1/messages"
    assert FALLBACK_BETA in (seen["beta"] or "")
    assert body["fallbacks"] == "default"
    assert body["model"] == "claude-opus-5-6" and body["max_tokens"] == 16000
    image, text = body["messages"][0]["content"]
    assert image == {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": B64}}
    assert text == {"type": "text", "text": "prompt"}
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": EXTRACTION_JSON_SCHEMA},
                                     "effort": "medium"}
    assert "thinking" not in body and "temperature" not in body
    assert raw.ok and raw.text == ANSWER and raw.usage.input_tokens == 1500 and raw.usage.output_tokens == 300


def test_anthropic_without_fallbacks_uses_plain_endpoint():
    seen = {}
    s = spec("anthropic", model="claude-haiku-5-5", options={"effort": "low"})
    AnthropicProvider(s, "k", _claude_client(_claude_reply(), seen)).generate("p", [IMG], EXTRACTION_JSON_SCHEMA)
    assert "fallbacks" not in seen["body"] and not seen["beta"]


def test_anthropic_schema_failure_is_not_ok():
    seen = {}
    raw = AnthropicProvider(spec("anthropic"), "k", _claude_client(_claude_reply("", "schema_enforcement_failed"), seen)) \
        .generate("p", [IMG], {})
    assert raw.ok is False and raw.stop_reason == "schema_enforcement_failed"


def test_anthropic_refusal_raises():
    seen = {}
    with pytest.raises(ProviderError, match="declined"):
        AnthropicProvider(spec("anthropic"), "k", _claude_client(_claude_reply("", "refusal"), seen)) \
            .generate("p", [IMG], {})


def test_anthropic_without_any_credentials_is_missing_key():
    provider = AnthropicProvider(spec("anthropic", api_key_env="ANTHROPIC_API_KEY"), "k",
                                 _claude_client(_claude_reply(), {}))

    def no_credentials(**kwargs):  # what the SDK raises when it finds no key, token or profile
        raise TypeError('"Could not resolve authentication method. Expected one of api_key, ..."')

    provider.client = SimpleNamespace(messages=SimpleNamespace(create=no_credentials))
    with pytest.raises(MissingKeyError, match="ANTHROPIC_API_KEY"):
        provider.generate("p", [IMG], {})


# ---------- Gemini ----------

class _FakeGenai:
    """Returns `response` every time, or works through a list of responses / exceptions."""

    def __init__(self, response):
        self.calls = []
        self.models = SimpleNamespace(generate_content=self._generate)
        self._script = list(response) if isinstance(response, list) else None
        self._response = response

    def _generate(self, **kwargs):
        self.calls.append(kwargs)
        result = self._script.pop(0) if self._script is not None else self._response
        if isinstance(result, Exception):
            raise result
        return result


def _gemini_error(code):
    return genai_errors.APIError(code, {"error": {"code": code, "message": "busy", "status": "X"}})


def _gemini_response(text=ANSWER, finish="STOP"):
    return SimpleNamespace(
        text=text,
        candidates=[SimpleNamespace(finish_reason=SimpleNamespace(value=finish))],
        usage_metadata=SimpleNamespace(prompt_token_count=900, candidates_token_count=120, thoughts_token_count=400),
    )


def test_gemini_request_and_response():
    fake = _FakeGenai(_gemini_response())
    raw = GeminiProvider(spec("gemini", model="gemini-x"), "key", fake).generate("prompt", [IMG], EXTRACTION_JSON_SCHEMA)

    call = fake.calls[0]
    assert call["model"] == "gemini-x"
    image_part, prompt = call["contents"]
    assert isinstance(image_part, genai_types.Part) and image_part.inline_data.data == IMG.data
    assert prompt == "prompt"
    config = call["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == EXTRACTION_JSON_SCHEMA
    assert config.temperature == 0
    assert raw.ok and raw.usage.input_tokens == 900
    assert raw.usage.output_tokens == 520  # thinking tokens are billed as output


def test_gemini_unstructured_option_and_bad_finish():
    fake = _FakeGenai(_gemini_response(finish="MAX_TOKENS"))
    raw = GeminiProvider(spec("gemini", options={"structured": False}), "key", fake).generate("p", [IMG], {})
    assert fake.calls[0]["config"].response_json_schema is None
    assert raw.ok is False


def _no_sleep_gemini(fake, options=None):
    provider = GeminiProvider(spec("gemini", options=options or {}), "key", fake)
    provider.waits = []
    provider.sleep = provider.waits.append
    return provider


def test_gemini_retries_busy_errors_then_succeeds():
    fake = _FakeGenai([_gemini_error(503), _gemini_error(429), _gemini_response()])
    provider = _no_sleep_gemini(fake)
    raw = provider.generate("p", [IMG], {})
    assert raw.ok and len(fake.calls) == 3
    assert provider.waits == [2, 4]


def test_gemini_gives_up_after_retries():
    fake = _FakeGenai([_gemini_error(503)] * 3)
    provider = _no_sleep_gemini(fake, {"retries": 2})
    with pytest.raises(ProviderError, match="503"):
        provider.generate("p", [IMG], {})
    assert len(fake.calls) == 3


def test_gemini_does_not_retry_client_errors():
    fake = _FakeGenai([_gemini_error(400), _gemini_response()])
    provider = _no_sleep_gemini(fake)
    with pytest.raises(ProviderError, match="400"):
        provider.generate("p", [IMG], {})
    assert len(fake.calls) == 1 and provider.waits == []


def test_gemini_waits_at_most_its_timeout_once():
    import httpx
    fake = _FakeGenai([httpx.ReadTimeout("no answer"), _gemini_response()])
    provider = _no_sleep_gemini(fake)
    with pytest.raises(ProviderError, match="no answer"):
        provider.generate("p", [IMG], {})
    assert len(fake.calls) == 1  # not tried again: that could hold a thread for minutes
    fake = _FakeGenai([httpx.ConnectError("down"), _gemini_response()])
    assert _no_sleep_gemini(fake).generate("p", [IMG], {}).ok  # other network errors are retried


def test_gemini_client_has_a_timeout():
    from app.ai.providers import gemini
    seen = {}
    real = gemini.genai.Client
    try:
        gemini.genai.Client = lambda **kwargs: seen.update(kwargs)
        GeminiProvider(spec("gemini"), "key")
        assert seen["http_options"].timeout == 120_000  # milliseconds
        GeminiProvider(spec("gemini", options={"timeout": 30}), "key")
        assert seen["http_options"].timeout == 30_000
    finally:
        gemini.genai.Client = real


# ---------- Registry ----------

def _registry(secrets=None):
    config = ModelsConfig(default="gem", models=[
        spec("gemini", api_key_env="GEMINI_API_KEY").model_copy(update={"id": "gem"}),
        spec("anthropic", api_key_env="ANTHROPIC_API_KEY").model_copy(update={"id": "claude"}),
        spec("openai_compat", base_url="http://localhost:11434/v1").model_copy(update={"id": "local"}),
    ])
    return ModelRegistry(config, secrets=lambda name: (secrets or {}).get(name))


def test_example_models_file_is_valid():
    path = Path(__file__).resolve().parents[2] / "models.example.yaml"
    registry = ModelRegistry.from_file(path, secrets=lambda name: None)
    assert registry.spec().id == registry.default_id
    assert {s.provider for s in registry.specs()} <= {"gemini", "anthropic", "openai", "openai_compat"}


def test_registry_default_and_lookup():
    registry = _registry({"GEMINI_API_KEY": "g"})
    assert registry.spec().id == "gem"
    assert isinstance(registry.provider("gem", http_client=_FakeGenai(None)), GeminiProvider)
    with pytest.raises(UnknownModelError):
        registry.spec("nope")


def test_registry_key_handling():
    registry = _registry({})
    with pytest.raises(MissingKeyError, match="GEMINI_API_KEY"):
        registry.provider("gem")
    assert registry.key_status(registry.spec("gem")) is False
    assert registry.key_status(registry.spec("claude")) is None  # SDK may find other credentials
    assert registry.key_status(registry.spec("local")) is None  # no key needed


def test_registry_rejects_bad_config():
    with pytest.raises(ValueError, match="Default model"):
        ModelsConfig(default="missing", models=[spec("gemini")])
    with pytest.raises(ValueError, match="Unknown providers"):
        ModelsConfig(default="x-test", models=[spec("x")])
    with pytest.raises(ValueError, match="Duplicate"):
        ModelsConfig(default="gemini-test", models=[spec("gemini"), spec("gemini")])


def test_gemini_answers_with_a_web_search():
    answer = _gemini_response('{"found": true}')
    answer.candidates[0].grounding_metadata = SimpleNamespace(grounding_chunks=[
        SimpleNamespace(web=SimpleNamespace(uri="https://example.in/p", title="Example")),
        SimpleNamespace(web=None)])
    fake = _FakeGenai(answer)
    raw, pages = GeminiProvider(spec("gemini"), "key", fake).generate_with_search("p", {"type": "object"})
    config = fake.calls[0]["config"]
    assert config.tools[0].google_search is not None and config.response_json_schema == {"type": "object"}
    assert raw.ok and pages == [{"title": "Example", "url": "https://example.in/p"}]


def test_gemini_search_without_schema_when_refused():
    fake = _FakeGenai([_gemini_error(400), _gemini_response('{"found": false}')])
    raw, pages = _no_sleep_gemini(fake).generate_with_search("p", {"type": "object"})
    assert fake.calls[1]["config"].response_json_schema is None
    assert "JSON Schema" in fake.calls[1]["contents"][0]
    assert raw.ok and pages == []


# ---------- Used-up quotas: rest, and fall back ----------

DAILY = ("You exceeded your current quota.\n* Quota exceeded for metric: generativelanguage.googleapis.com/"
         "generate_content_free_tier_requests, limit: 20, model: gemini-3.5-flash-lite, description: Generate "
         "content requests per day limit exceeded on Free Tier.\nPlease retry in 5h12m3.5s.")


def _quota_error(message=DAILY):
    return genai_errors.APIError(429, {"error": {"code": 429, "message": message, "status": "RESOURCE_EXHAUSTED"}})


def test_gemini_does_not_wait_out_a_used_up_quota():
    from app.ai.base import QuotaError
    fake = _FakeGenai([_quota_error(), _gemini_response()])
    provider = _no_sleep_gemini(fake)
    with pytest.raises(QuotaError, match="used up; it can be tried again in 5h12m") as failed:
        provider.generate("p", [IMG], {})
    assert len(fake.calls) == 1 and provider.waits == []  # no retries, no waiting
    assert failed.value.retry_after == 5 * 3600 + 12 * 60 + 3.5
    # a short per-minute wait is still retried
    fake = _FakeGenai([_quota_error("Too many requests. Please retry in 3s."), _gemini_response()])
    provider = _no_sleep_gemini(fake)
    assert provider.generate("p", [IMG], {}).ok and provider.waits == [2]


class _Scripted:
    """A provider that answers or runs out of quota on demand, counting calls."""
    used_up: set = set()
    calls: list = []

    def __init__(self, spec, api_key, http_client=None):
        self.spec, self.api_key, self.options = spec, api_key, dict(spec.options)
        self.accepts_audio, self.searches_web = True, False

    def generate(self, prompt, images, schema):
        from app.ai.base import QuotaError, RawResponse, Usage
        _Scripted.calls.append(self.spec.id)
        if self.spec.id in _Scripted.used_up:
            raise QuotaError(f"{self.spec.id} used up", retry_after=7200)
        return RawResponse(text='{"answer": "' + self.spec.id + '"}', usage=Usage(10, 2), stop_reason="stop", ok=True)


def test_a_model_whose_quota_is_used_up_hands_over_to_its_fallback():
    from pydantic import BaseModel
    from app.ai import rest
    from app.ai.base import QuotaError
    from app.ai.extract import run_structured

    class Answer(BaseModel):
        answer: str

    import app.ai.registry as registry_module
    registry_module.PROVIDERS["fake"] = _Scripted
    try:
        config = ModelsConfig(default="lite", models=[
            ModelSpec(id="lite", provider="fake", model="l", fallback="flash"),
            ModelSpec(id="flash", provider="fake", model="f", fallback="lite"),
            ModelSpec(id="solo", provider="fake", model="s"),
        ])
        registry = ModelRegistry(config, secrets=lambda name: None)
        _Scripted.used_up, _Scripted.calls = {"lite"}, []
        answer, call = run_structured(registry.provider("lite"), [], "p", {"type": "object"}, Answer)
        assert answer.answer == "flash" and call.model_id == "flash" and _Scripted.calls == ["lite", "flash"]
        assert 7100 < rest.resting("lite") <= 7200
        # while it rests, it isn't even tried
        _Scripted.calls = []
        run_structured(registry.provider("lite"), [], "p", {"type": "object"}, Answer)
        assert _Scripted.calls == ["flash"]
        # both used up: fails at once, saying when
        _Scripted.used_up = {"lite", "flash"}
        with pytest.raises(QuotaError, match="No model can answer now"):
            registry.provider("lite").generate("p", [], {})
        # a model without a fallback that rests fails without a call
        rest.rest("solo", 60)
        _Scripted.calls = []
        with pytest.raises(QuotaError, match="'solo' rests"):
            registry.provider("solo").generate("p", [], {})
        assert _Scripted.calls == []
        # its rest over (or woken), it's tried again
        rest.wake("lite")
        _Scripted.used_up = set()
        assert registry.provider("lite").generate("p", [], {}).text == '{"answer": "lite"}'
    finally:
        registry_module.PROVIDERS.pop("fake", None)


def test_a_fallback_must_be_in_the_list():
    with pytest.raises(ValueError, match="Fallback models not in the list"):
        ModelsConfig(default="a", models=[ModelSpec(id="a", provider="gemini", model="m", fallback="nope")])
