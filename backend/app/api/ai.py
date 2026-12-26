"""Try AI extraction from the browser (/docs). Nothing is saved yet; drafts arrive in step 3."""

from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel

from app.ai.base import MissingKeyError, ProviderError
from app.ai.extract import ExtractionFailedError, ModelCall, extract_groceries
from app.ai.images import ImageError, prepare_image
from app.ai.registry import ModelRegistry, UnknownModelError, get_registry
from app.ai.schema import ExtractionResult
from app.config import get_settings

router = APIRouter(tags=["ai"])


class ModelInfo(BaseModel):
    id: str
    provider: str
    model: str
    description: Optional[str]
    default: bool
    key_configured: Optional[bool]  # None = provider may authenticate another way
    input_price_per_mtok: Optional[float]
    output_price_per_mtok: Optional[float]


class CallInfo(BaseModel):
    model_id: str
    provider: str
    model: str
    latency_ms: int
    attempts: int
    input_tokens: int
    output_tokens: int
    cost_usd: Optional[float]
    errors: list[str]

    @classmethod
    def from_call(cls, call: ModelCall) -> "CallInfo":
        return cls(
            model_id=call.model_id, provider=call.provider, model=call.model,
            latency_ms=call.latency_ms, attempts=call.attempts,
            input_tokens=call.usage.input_tokens, output_tokens=call.usage.output_tokens,
            cost_usd=call.cost_usd, errors=call.errors,
        )


class ExtractResponse(BaseModel):
    result: ExtractionResult
    call: CallInfo


@router.get("/models", response_model=list[ModelInfo])
def list_models(registry: ModelRegistry = Depends(get_registry)):
    """The AI models configured in models.yaml."""
    return [
        ModelInfo(
            id=s.id, provider=s.provider, model=s.model, description=s.description,
            default=s.id == registry.default_id, key_configured=registry.key_status(s),
            input_price_per_mtok=s.input_price_per_mtok, output_price_per_mtok=s.output_price_per_mtok,
        )
        for s in registry.specs()
    ]


@router.post("/ai/extract", response_model=ExtractResponse)
def extract(
    files: list[UploadFile] = File(..., description="One or more photos of groceries or a bill"),
    hints: Optional[str] = Form(None, description="Optional, e.g. 'Blinkit order, 2 people'"),
    model: Optional[str] = Query(None, description="Model id from /models; empty = default"),
    registry: ModelRegistry = Depends(get_registry),
):
    """Send photos to an AI model and get the recognized items back (not saved)."""
    settings = get_settings()
    limit = settings.ai_max_upload_mb * 1024 * 1024
    images = []
    for upload in files:
        data = upload.file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, f"'{upload.filename}' is larger than {settings.ai_max_upload_mb} MB")
        try:
            images.append(prepare_image(data, max_side=settings.ai_image_max_side))
        except ImageError as exc:
            raise HTTPException(422, f"'{upload.filename}': {exc}") from exc

    try:
        provider = registry.provider(model)
        response = extract_groceries(provider, images, hints)
    except UnknownModelError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except MissingKeyError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ExtractionFailedError as exc:
        raise HTTPException(502, str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(502, str(exc)) from exc
    return ExtractResponse(result=response.result, call=CallInfo.from_call(response.call))
