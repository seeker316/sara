"""The interface every AI provider adapter implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from app.ai.registry import ModelSpec


class ProviderError(RuntimeError):
    """The provider could not be reached or rejected the request."""


class MissingKeyError(ProviderError):
    """The model needs an API key that isn't configured."""


@dataclass
class ImageInput:
    data: bytes
    mime_type: str


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0  # includes any thinking/reasoning tokens the provider bills

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.input_tokens + other.input_tokens, self.output_tokens + other.output_tokens)


@dataclass
class RawResponse:
    text: str
    usage: Usage = field(default_factory=Usage)
    # Provider-specific reason the output ended; `ok` says whether the text is usable.
    stop_reason: Optional[str] = None
    ok: bool = True


class Provider(ABC):
    """Sends one prompt with images to one model and returns the raw text answer."""

    #: whether `api_key_env` must be set (some providers have other ways to authenticate)
    requires_key: bool = True
    #: whether `generate` takes audio (ImageInput with an audio/* mime type) as well as images
    accepts_audio: bool = False

    def __init__(self, spec: ModelSpec, api_key: Optional[str], http_client: Any = None):
        self.spec = spec
        self.api_key = api_key
        self.options: dict[str, Any] = dict(spec.options)

    @abstractmethod
    def generate(self, prompt: str, images: list[ImageInput], schema: dict) -> RawResponse:
        """Call the model. `schema` is the JSON Schema the answer must follow."""
