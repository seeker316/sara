"""Turn grocery photos and bills into validated, structured answers, with any configured model."""

import json
import logging
import re
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional, TypeVar

from pydantic import BaseModel, ValidationError

from app.ai.base import ImageInput, Provider, Usage
from app.ai.schema import BILL_JSON_SCHEMA, CATEGORIES, EXTRACTION_JSON_SCHEMA, BillResult, ExtractionResult

T = TypeVar("T", bound=BaseModel)
MAX_TEXT_CHARS = 15000  # PDF text sent with a bill; invoices are far shorter

log = logging.getLogger("sara.ai")

MAX_ATTEMPTS = 2  # one retry when the answer isn't valid JSON for our schema
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class InvalidOutputError(ValueError):
    pass


class ExtractionFailedError(RuntimeError):
    def __init__(self, message: str, call: "ModelCall"):
        super().__init__(message)
        self.call = call


@dataclass
class ModelCall:
    """What one extraction cost, for logs and model comparison."""

    model_id: str
    provider: str
    model: str
    latency_ms: int = 0
    attempts: int = 0
    usage: Usage = field(default_factory=Usage)
    cost_usd: Optional[float] = None
    stop_reasons: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    raw_text: str = ""


@dataclass
class ExtractionResponse:
    result: ExtractionResult
    call: ModelCall


@dataclass
class BillResponse:
    result: BillResult
    call: ModelCall


@lru_cache
def _template(name: str) -> str:
    return (Path(__file__).parent / "prompts" / name).read_text()


def _prompt_template() -> str:
    return _template("grocery_extraction.md")


def prompt_template(name: str) -> str:
    """A prompt file from app/ai/prompts."""
    return _template(name)


def build_prompt(hints: Optional[str] = None, facts: Optional[str] = None) -> str:
    """`hints` come from the user; `facts` are things SARA already knows (e.g. scanned barcodes)."""
    hint_text = f"\nExtra information from the user: {hints.strip()}\n" if hints and hints.strip() else ""
    fact_text = f"\n{facts.strip()}\n" if facts and facts.strip() else ""
    return _prompt_template().format(
        categories=", ".join(CATEGORIES),
        facts=fact_text,
        hints=hint_text,
        schema=json.dumps(EXTRACTION_JSON_SCHEMA, separators=(",", ":")),
    )


def build_bill_prompt(hints: Optional[str] = None, text: Optional[str] = None) -> str:
    """`text` is the bill's own text (from a PDF), exact where the image may be hard to read."""
    hint_text = f"\nExtra information from the user: {hints.strip()}\n" if hints and hints.strip() else ""
    pdf_text = ""
    if text and text.strip():
        pdf_text = ("\nText taken from the PDF itself (exact: use it for names and numbers, and the images "
                    "for layout):\n<<<\n" + text.strip()[:MAX_TEXT_CHARS] + "\n>>>\n")
    return _template("bill_extraction.md").format(
        categories=", ".join(CATEGORIES),
        text=pdf_text,
        hints=hint_text,
        schema=json.dumps(BILL_JSON_SCHEMA, separators=(",", ":")),
    )


def parse_result(text: str, model: type[T] = ExtractionResult) -> T:
    """Read the model's JSON answer, tolerating code fences or text around the JSON."""
    cleaned = _FENCE_RE.sub("", text.strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise InvalidOutputError("The answer contains no JSON object")
    try:
        data = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError as exc:
        raise InvalidOutputError(f"Invalid JSON: {exc}") from exc
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise InvalidOutputError(f"JSON doesn't match the schema: {exc.errors()[:3]}") from exc


def extract_groceries(provider: Provider, images: list[ImageInput], hints: Optional[str] = None,
                      facts: Optional[str] = None) -> ExtractionResponse:
    result, call = run_structured(provider, images, build_prompt(hints, facts), EXTRACTION_JSON_SCHEMA,
                                  ExtractionResult)
    log.info("extraction model=%s items=%d attempts=%d latency_ms=%d tokens_in=%d tokens_out=%d",
             call.model_id, len(result.items), call.attempts, call.latency_ms,
             call.usage.input_tokens, call.usage.output_tokens)
    return ExtractionResponse(result=result, call=call)


def extract_bill(provider: Provider, images: list[ImageInput], hints: Optional[str] = None,
                 text: Optional[str] = None) -> BillResponse:
    """Read one bill (its photos, screenshots or rendered PDF pages, in order)."""
    result, call = run_structured(provider, images, build_bill_prompt(hints, text), BILL_JSON_SCHEMA, BillResult)
    log.info("bill model=%s lines=%d attempts=%d latency_ms=%d tokens_in=%d tokens_out=%d",
             call.model_id, len(result.lines), call.attempts, call.latency_ms,
             call.usage.input_tokens, call.usage.output_tokens)
    return BillResponse(result=result, call=call)


def run_structured(provider: Provider, images: list[ImageInput], prompt: str, schema: dict,
                   model: type[T]) -> tuple[T, ModelCall]:
    """Ask the model, validate the answer, and retry once if it isn't valid."""
    spec = provider.spec
    call = ModelCall(model_id=spec.id, provider=spec.provider, model=spec.model)
    started = time.monotonic()

    for attempt in range(1, MAX_ATTEMPTS + 1):
        call.attempts = attempt
        attempt_prompt = prompt
        if call.errors:
            attempt_prompt += (f"\nYour previous answer was rejected ({call.errors[-1][:300]}). "
                               "Reply again with valid JSON only.")
        raw = provider.generate(attempt_prompt, images, schema)
        if provider.spec is not spec:  # a fallback answered (app.ai.registry.FallbackProvider)
            spec = provider.spec
            call.model_id, call.provider, call.model = spec.id, spec.provider, spec.model
        call.usage = call.usage + raw.usage
        call.raw_text = raw.text
        call.stop_reasons.append(str(raw.stop_reason))
        if not raw.ok:
            call.errors.append(f"unusable answer (stop reason: {raw.stop_reason})")
            continue
        try:
            result = parse_result(raw.text, model)
        except InvalidOutputError as exc:
            call.errors.append(str(exc))
            continue
        break
    else:
        call.latency_ms = int((time.monotonic() - started) * 1000)
        call.cost_usd = spec.cost(call.usage)
        log.warning("extraction failed model=%s errors=%s", spec.id, call.errors)
        raise ExtractionFailedError(f"Model '{spec.id}' gave no usable answer: {call.errors[-1]}", call)

    call.latency_ms = int((time.monotonic() - started) * 1000)
    call.cost_usd = spec.cost(call.usage)
    return result, call
