"""Raw AI extraction, for trying and comparing models from the browser (/docs). Nothing is saved."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlmodel import Session, select

from app.ai.base import MissingKeyError, ProviderError
from app.ai.extract import ExtractionFailedError, ModelCall, extract_groceries
from app.ai.images import ImageError, prepare_image
from app.ai.registry import ModelRegistry, UnknownModelError, get_registry
from app.ai.schema import ExtractionResult
from app.config import get_settings
from app.db.models import AiUsage, Draft, utcnow
from app.db.session import get_session
from app.ingest.documents import is_pdf

router = APIRouter(tags=["ai"])


def read_uploads(files: list[UploadFile]) -> list[bytes]:
    """Read uploaded photos, refusing any larger than the configured limit."""
    settings = get_settings()
    limit = settings.ai_max_upload_mb * 1024 * 1024
    photos = []
    for upload in files:
        data = upload.file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, f"'{upload.filename}' is larger than {settings.ai_max_upload_mb} MB")
        photos.append(data)
    return photos


def split_bills(photos: list[bytes], bills: list[bytes]) -> tuple[list[bytes], list[bytes], list[str]]:
    """PDFs are always bills, even when sent as photos. Returns photos, bills and a note if any moved."""
    pdfs = [data for data in photos if is_pdf(data)]
    if not pdfs:
        return photos, bills, []
    return ([data for data in photos if not is_pdf(data)], pdfs + bills,
            [f"{len(pdfs)} PDF file(s) sent as photos were read as bills"])


@contextmanager
def http_errors() -> Iterator[None]:
    """Turn image and AI-model errors into HTTP answers."""
    try:
        yield
    except ImageError as exc:
        raise HTTPException(422, str(exc)) from exc
    except UnknownModelError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc
    except MissingKeyError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (ExtractionFailedError, ProviderError) as exc:
        raise HTTPException(502, str(exc)) from exc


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
    """Send photos to an AI model only (no barcode step) and get the recognized items back.
    For real intake use /intake/analyze."""
    max_side = get_settings().ai_image_max_side
    photos = read_uploads(files)
    with http_errors():
        images = [prepare_image(data, max_side=max_side) for data in photos]
        response = extract_groceries(registry.provider(model), images, hints)
    return ExtractResponse(result=response.result, call=CallInfo.from_call(response.call))


class UsageLine(BaseModel):
    purpose: str  # command, speech, photos, traits, reviews
    model_id: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Optional[float]  # None when models.yaml gives no prices for the model


class UsageRead(BaseModel):
    days: int
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Optional[float]
    per_day_input_tokens: int
    lines: list[UsageLine]


@router.get("/ai/usage", response_model=UsageRead, tags=["ai"])
def ai_usage(days: int = Query(7, ge=1, le=365), session: Session = Depends(get_session)):
    """How much the AI was used in the last `days` days: calls and tokens per purpose and model,
    and the cost where models.yaml gives prices."""
    since = utcnow() - timedelta(days=days)
    totals: dict[tuple[str, str], list] = {}

    def add(purpose: str, model_id: Optional[str], tokens_in: Optional[int], tokens_out: Optional[int],
            cost: Optional[float]) -> None:
        line = totals.setdefault((purpose, model_id or "unknown"), [0, 0, 0, 0.0, True])
        line[0] += 1
        line[1] += tokens_in or 0
        line[2] += tokens_out or 0
        if cost is None:
            line[4] = False
        else:
            line[3] += cost

    for row in session.exec(select(AiUsage).where(AiUsage.created_at >= since)).all():
        add(row.purpose, row.model_id, row.input_tokens, row.output_tokens, row.cost_usd)
    for draft in session.exec(select(Draft).where(Draft.created_at >= since, Draft.ai_used == True)).all():  # noqa: E712
        add("photos", draft.model_id, draft.ai_input_tokens, draft.ai_output_tokens, draft.ai_cost_usd)
    lines = [UsageLine(purpose=p, model_id=m, calls=c, input_tokens=i, output_tokens=o,
                       cost_usd=round(cost, 4) if priced else None)
             for (p, m), (c, i, o, cost, priced) in sorted(totals.items(), key=lambda kv: -kv[1][1])]
    tokens_in = sum(line.input_tokens for line in lines)
    priced = all(line.cost_usd is not None for line in lines)
    return UsageRead(days=days, calls=sum(line.calls for line in lines), input_tokens=tokens_in,
                     output_tokens=sum(line.output_tokens for line in lines),
                     cost_usd=round(sum(line.cost_usd for line in lines), 4) if priced and lines else None,
                     per_day_input_tokens=tokens_in // days, lines=lines)
