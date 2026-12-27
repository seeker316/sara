"""The list of AI models SARA can use, loaded from models.yaml. Adding a model is a config change."""

from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import BaseModel, Field, model_validator

from app.ai.base import MissingKeyError, Provider, ProviderError, Usage
from app.ai.providers.anthropic import AnthropicProvider
from app.ai.providers.gemini import GeminiProvider
from app.ai.providers.openai_compat import OpenAICompatProvider, OpenAIProvider
from app.ai.providers.whisper import WhisperProvider
from app.config import get_secret, get_settings
from app.speech.base import SpeechEngine, VoiceSpec
from app.speech.engines import ENGINES

PROVIDERS: dict[str, type[Provider]] = {
    "gemini": GeminiProvider,
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
    "openai_compat": OpenAICompatProvider,
    "openai_transcribe": WhisperProvider,  # speech to text only
}


class ModelSpec(BaseModel):
    id: str = Field(description="Short name used in SARA, e.g. gemini-flash")
    provider: str
    model: str = Field(description="The provider's model name")
    api_key_env: Optional[str] = None
    base_url: Optional[str] = None
    description: Optional[str] = None
    input_price_per_mtok: Optional[float] = None  # USD per million input tokens
    output_price_per_mtok: Optional[float] = None
    options: dict[str, Any] = Field(default_factory=dict)

    def cost(self, usage: Usage) -> Optional[float]:
        if self.input_price_per_mtok is None or self.output_price_per_mtok is None:
            return None
        return (usage.input_tokens * self.input_price_per_mtok
                + usage.output_tokens * self.output_price_per_mtok) / 1_000_000


# Used when models.yaml lists no voices (e.g. one written before SARA could speak).
DEFAULT_VOICES = [VoiceSpec(id="sara", engine="piper", voice="en_US-lessac-medium", language="en",
                            description="English, female, local (Piper)")]


class ModelsConfig(BaseModel):
    default: str
    models: list[ModelSpec]
    default_voice: Optional[str] = None
    voices: list[VoiceSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> "ModelsConfig":
        ids = [m.id for m in self.models]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"Duplicate model ids: {sorted(duplicates)}")
        if self.default not in ids:
            raise ValueError(f"Default model '{self.default}' is not in the list")
        unknown = {m.provider for m in self.models} - set(PROVIDERS)
        if unknown:
            raise ValueError(f"Unknown providers {sorted(unknown)}; known: {sorted(PROVIDERS)}")
        voice_ids = [v.id for v in self.voices]
        duplicates = {i for i in voice_ids if voice_ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"Duplicate voice ids: {sorted(duplicates)}")
        unknown = {v.engine for v in self.voices} - set(ENGINES)
        if unknown:
            raise ValueError(f"Unknown speech engines {sorted(unknown)}; known: {sorted(ENGINES)}")
        if self.default_voice and self.default_voice not in (voice_ids or [v.id for v in DEFAULT_VOICES]):
            raise ValueError(f"Default voice '{self.default_voice}' is not in the list")
        return self


class UnknownModelError(KeyError):
    pass


class UnknownVoiceError(KeyError):
    pass


class ModelRegistry:
    def __init__(
        self,
        config: ModelsConfig,
        secrets: Callable[[str], Optional[str]] = get_secret,
        providers: Optional[dict[str, type[Provider]]] = None,
    ):
        self.config = config
        self._secrets = secrets
        self._providers = providers or PROVIDERS
        self._engines: dict[str, type[SpeechEngine]] = dict(ENGINES)

    @classmethod
    def from_file(cls, path: Path, **kwargs: Any) -> "ModelRegistry":
        data = yaml.safe_load(Path(path).read_text()) or {}
        return cls(ModelsConfig.model_validate(data), **kwargs)

    @property
    def default_id(self) -> str:
        return self.config.default

    def specs(self) -> list[ModelSpec]:
        return list(self.config.models)

    def spec(self, model_id: Optional[str] = None) -> ModelSpec:
        wanted = model_id or self.config.default
        for spec in self.config.models:
            if spec.id == wanted:
                return spec
        raise UnknownModelError(f"No model '{wanted}' in models.yaml")

    def key_status(self, spec: ModelSpec) -> Optional[bool]:
        """True/False if a key is (not) configured; None if the provider may authenticate another way."""
        if not spec.api_key_env:
            return None
        if self._secrets(spec.api_key_env):
            return True
        return None if not self._providers[spec.provider].requires_key else False

    def can_listen(self, model_id: str) -> bool:
        """Whether the model can turn a recording into text."""
        return bool(getattr(self._providers.get(self.spec(model_id).provider), "accepts_audio", False))

    def provider(self, model_id: Optional[str] = None, http_client: Any = None) -> Provider:
        spec = self.spec(model_id)
        provider_cls = self._providers.get(spec.provider)
        if provider_cls is None:
            raise ProviderError(f"Unknown provider '{spec.provider}'")
        api_key = self._secrets(spec.api_key_env) if spec.api_key_env else None
        if spec.api_key_env and not api_key and provider_cls.requires_key:
            raise MissingKeyError(f"Model '{spec.id}' needs {spec.api_key_env}; add it to the .env file")
        return provider_cls(spec, api_key, http_client)


    # ---- voices (text to speech) ----

    def voice_specs(self) -> list[VoiceSpec]:
        return list(self.config.voices or DEFAULT_VOICES)

    @property
    def default_voice_id(self) -> str:
        return self.config.default_voice or self.voice_specs()[0].id

    def voice_spec(self, voice_id: Optional[str] = None) -> VoiceSpec:
        wanted = voice_id or self.default_voice_id
        for spec in self.voice_specs():
            if spec.id == wanted:
                return spec
        raise UnknownVoiceError(f"No voice '{wanted}' in models.yaml")

    def speech_engine(self, voice_id: Optional[str] = None, http_client: Any = None) -> SpeechEngine:
        spec = self.voice_spec(voice_id)
        engine_cls = self._engines.get(spec.engine)
        if engine_cls is None:
            raise ProviderError(f"Unknown speech engine '{spec.engine}'")
        api_key = self._secrets(spec.api_key_env) if spec.api_key_env else None
        return engine_cls(spec, api_key, get_settings().resolve_voices_dir(), http_client)


@lru_cache
def get_registry() -> ModelRegistry:
    return ModelRegistry.from_file(get_settings().resolve_models_file())
