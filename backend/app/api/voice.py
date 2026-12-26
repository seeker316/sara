"""Voice from the HMI or a phone: a recorded command in; what was said and what SARA did out.

The HMI sends the raw recording as the request body (Content-Type: audio/wav, 16-bit mono,
16 kHz, or 8 kHz from a Bluetooth speaker) and shows `text`, then `reply`. What was said is
turned into actions (app.commands) and carried out: stock, the shopping list, questions, undo.
"""

import json
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app.ai.base import ProviderError
from app.ai.extract import ExtractionFailedError
from app.ai.registry import ModelRegistry, get_registry
from app.api.ai import http_errors
from app.commands.act import Outcome, carry_out, undo_last
from app.commands.understand import understand
from app.config import get_settings
from app.db.models import Product, Store, VoiceCommand
from app.db.session import get_session
from app.speech.transcribe import AudioError, transcribe

log = logging.getLogger("sara.voice")

router = APIRouter(prefix="/voice", tags=["voice"])

MAX_BYTES = 10 * 1024 * 1024  # 15 s of 16 kHz WAV is about 0.5 MB
VOCABULARY_SIZE = 80


class ActionInfo(BaseModel):
    kind: str  # add_stock, use, left, finished, list_add, list_remove, ask_*, undo, unclear
    message: str
    changed: bool  # whether stock or the shopping list changed
    product_id: Optional[int]
    product: Optional[str]


class VoiceResponse(BaseModel):
    text: str  # what was said, word for word; empty when nothing was understood
    reply: str  # what SARA did or answers, to show under the text
    english: str  # the same in plain English (empty for transcription-only models)
    language: Optional[str]  # e.g. "en", "hi", "hi-en"
    seconds: Optional[float]  # length of the recording, for WAV
    model_id: Optional[str]  # the speech model; None when no model was needed (silence)
    latency_ms: Optional[int]  # speech and command together
    actions: list[ActionInfo] = []
    command_id: Optional[int] = None  # this command in GET /voice/history


class TextCommand(BaseModel):
    text: str = Field(min_length=1, max_length=500, description="A typed command, e.g. 'add 2 litres of milk'")


class UndoResponse(BaseModel):
    reply: str


class CommandRead(BaseModel):
    id: int
    source: str
    text: str
    english: Optional[str]
    reply: str
    changed: bool
    actions: list[dict]
    model_id: Optional[str]
    created_at: datetime
    undone_at: Optional[datetime]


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


def act_on(session: Session, registry: ModelRegistry, text: str, english: Optional[str],
           source: str) -> tuple[Optional[Outcome], int]:
    """Understand and carry out a command. A failing model doesn't lose what was heard: the
    reply says so instead. Returns the outcome and the command model's latency."""
    try:
        actions, call = understand(registry.provider(get_settings().command_model), session, text, english)
    except (ProviderError, ExtractionFailedError) as exc:
        log.warning("command not understood: %s", exc)
        return None, 0
    outcome = carry_out(session, text, english, actions, source=source, model_id=call.model_id,
                        latency_ms=call.latency_ms)
    log.info("command model=%s actions=%s latency_ms=%d changed=%s", call.model_id,
             [a.kind.value for a in actions], call.latency_ms, outcome.command.changed)
    return outcome, call.latency_ms


def _actions(outcome: Optional[Outcome]) -> list[ActionInfo]:
    if outcome is None:
        return []
    return [ActionInfo(kind=d.kind, message=d.message, changed=d.changed, product_id=d.product_id,
                       product=d.product) for d in outcome.done]


NOT_UNDERSTOOD = "I heard you, but couldn't work out what to do. Please try again."

_AUDIO_BODY = {"requestBody": {"required": True, "content": {
    "audio/wav": {"schema": {"type": "string", "format": "binary"}}}}}


@router.post("", response_model=VoiceResponse, openapi_extra=_AUDIO_BODY)
async def voice(
    request: Request,
    model: Optional[str] = Query(None, description="Speech model id from /models; empty = SARA_SPEECH_MODEL or the default"),
    act: bool = Query(True, description="false = only transcribe, change nothing"),
    session: Session = Depends(get_session),
    registry: ModelRegistry = Depends(get_registry),
):
    """Turn one recorded command (the raw WAV as the body) into text, then do what it asks."""
    settings = get_settings()
    audio = await _read_body(request)
    words = vocabulary(session)

    def run():
        heard = transcribe(registry.provider(model or settings.speech_model), audio, words,
                           settings.voice_max_seconds)
        if not heard.text or not act:
            return heard, None, 0
        outcome, latency = act_on(session, registry, heard.text, heard.english, "voice")
        return heard, outcome, latency

    try:
        with http_errors():
            heard, outcome, command_ms = await run_in_threadpool(run)
    except AudioError as exc:
        raise HTTPException(422, str(exc)) from exc
    reply = "" if not heard.text or not act else (outcome.reply if outcome else NOT_UNDERSTOOD)
    speech_ms = heard.call.latency_ms if heard.call else None
    return VoiceResponse(
        text=heard.text, reply=reply, english=heard.english, language=heard.language, seconds=heard.audio.seconds,
        model_id=heard.call.model_id if heard.call else None,
        latency_ms=None if speech_ms is None else speech_ms + command_ms,
        actions=_actions(outcome), command_id=outcome.command.id if outcome else None,
    )


@router.post("/text", response_model=VoiceResponse)
async def text_command(body: TextCommand, session: Session = Depends(get_session),
                       registry: ModelRegistry = Depends(get_registry)):
    """The same as speaking, for a typed command (phones, testing)."""
    text = " ".join(body.text.split())
    if not text:
        raise HTTPException(422, "Type a command")
    with http_errors():
        outcome, latency = await run_in_threadpool(act_on, session, registry, text, None, "text")
    return VoiceResponse(text=text, reply=outcome.reply if outcome else NOT_UNDERSTOOD, english=text, language=None,
                         seconds=None, model_id=None, latency_ms=latency, actions=_actions(outcome),
                         command_id=outcome.command.id if outcome else None)


@router.post("/undo", response_model=UndoResponse)
def undo(session: Session = Depends(get_session)):
    """Undo the last command that changed something (the same as saying "undo")."""
    return UndoResponse(reply=undo_last(session))


@router.get("/history", response_model=list[CommandRead])
def history(limit: int = Query(20, ge=1, le=200), session: Session = Depends(get_session)):
    """Recent commands, newest first: what was said, understood and done."""
    commands = session.exec(select(VoiceCommand).order_by(col(VoiceCommand.id).desc()).limit(limit)).all()
    return [CommandRead(id=c.id, source=c.source, text=c.text, english=c.english, reply=c.reply, changed=c.changed,
                        actions=json.loads(c.actions or "[]"), model_id=c.model_id, created_at=c.created_at,
                        undone_at=c.undone_at) for c in commands]
