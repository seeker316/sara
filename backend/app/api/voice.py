"""Voice from the HMI or a phone: a recorded command in, what was said out.

The HMI sends the raw recording as the request body (Content-Type: audio/wav, 16-bit mono,
16 kHz, or 8 kHz from a Bluetooth speaker) and shows `text`, then `reply`. `reply` stays empty
until SARA acts on voice commands (a later step).
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlmodel import Session, col, select

from app.ai.registry import ModelRegistry, get_registry
from app.api.ai import http_errors
from app.config import get_settings
from app.db.models import Product, Store
from app.db.session import get_session
from app.speech.transcribe import AudioError, transcribe

router = APIRouter(tags=["voice"])

MAX_BYTES = 10 * 1024 * 1024  # 15 s of 16 kHz WAV is about 0.5 MB
VOCABULARY_SIZE = 80


class VoiceResponse(BaseModel):
    text: str  # what was said, word for word; empty when nothing was understood
    reply: str  # what SARA shows back; empty until voice commands are handled
    english: str  # the same in plain English (empty for transcription-only models)
    language: Optional[str]  # e.g. "en", "hi", "hi-en"
    seconds: Optional[float]  # length of the recording, for WAV
    model_id: Optional[str]  # None when no model was needed (silence)
    latency_ms: Optional[int]


def vocabulary(session: Session, limit: int = VOCABULARY_SIZE) -> list[str]:
    """Names worth spelling right: newest products and brands first, then stores."""
    words: list[str] = []
    for name, brand in session.exec(select(Product.name, Product.brand).order_by(col(Product.id).desc())).all():
        for word in (brand, name):
            if word and word not in words:
                words.append(word)
    for name in session.exec(select(Store.name)).all():
        if name not in words:
            words.append(name)
    return words[:limit]


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BYTES:
            raise HTTPException(413, "The recording is too large")
    return bytes(body)


_AUDIO_BODY = {"requestBody": {"required": True, "content": {
    "audio/wav": {"schema": {"type": "string", "format": "binary"}}}}}


@router.post("/voice", response_model=VoiceResponse, openapi_extra=_AUDIO_BODY)
async def voice(
    request: Request,
    model: Optional[str] = Query(None, description="Model id from /models; empty = SARA_SPEECH_MODEL or the default"),
    session: Session = Depends(get_session),
    registry: ModelRegistry = Depends(get_registry),
):
    """Turn one recorded command (the raw WAV as the body) into text."""
    settings = get_settings()
    audio = await _read_body(request)
    words = vocabulary(session)
    model_id = model or settings.speech_model

    def run():
        return transcribe(registry.provider(model_id), audio, words, settings.voice_max_seconds)

    try:
        with http_errors():
            heard = await run_in_threadpool(run)
    except AudioError as exc:
        raise HTTPException(422, str(exc)) from exc
    return VoiceResponse(
        text=heard.text, reply="", english=heard.english, language=heard.language, seconds=heard.audio.seconds,
        model_id=heard.call.model_id if heard.call else None,
        latency_ms=heard.call.latency_ms if heard.call else None,
    )
