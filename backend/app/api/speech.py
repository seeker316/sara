"""SARA's voice: replies as audio, the voices to choose from, and the switchable settings.

The touch screen shows a reply's text first, then fetches the answer's `speech_url`
(/speech/<key>) and plays the WAV. POST /speak says any text.
"""

import re

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlmodel import Session

from app import choices
from app.ai import rest
from app.ai.registry import ModelRegistry, UnknownVoiceError, get_registry
from app.db.models import VoiceCommand
from app.db.session import get_session
from app.speech.base import SpeechError
from app.speech.language import target_of, voice_for
from app.config import get_settings
from app.speech.speaker import Speech, get_speaker

router = APIRouter(tags=["speech"])


class VoiceInfo(BaseModel):
    id: str
    engine: str
    voice: Optional[str]
    language: Optional[str]
    description: Optional[str]
    default: bool  # the default in models.yaml
    in_use: bool  # the one speaking now
    ready: bool
    problem: Optional[str]  # why it can't speak (a missing voice file or key)


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000, examples=["Add 2 L of Milk? Say yes or no."])
    voice: Optional[str] = Field(default=None, description="A voice id from /voices; empty = the one in use")


class SettingInfo(BaseModel):
    value: str  # the id in use
    source: str  # set (by voice or PUT /settings), env (.env) or default (models.yaml)
    options: list[str]  # the ids it can be


class SettingsUpdate(BaseModel):
    """Any of these; null puts it back to the .env value or the default."""
    voice: Optional[str] = None
    command_model: Optional[str] = None
    speech_model: Optional[str] = None
    photo_model: Optional[str] = None


def _audio(speech: Speech) -> Response:
    headers = {"X-Sara-Voice": speech.voice_id, "X-Sara-Cached": "true" if speech.cached else "false",
               "X-Sara-Latency-Ms": str(speech.latency_ms), "Cache-Control": "no-store"}
    if speech.seconds is not None:
        headers["X-Sara-Seconds"] = f"{speech.seconds:.2f}"
    return Response(speech.wav, media_type="audio/wav", headers=headers)


async def _say(session: Session, registry: ModelRegistry, text: str, voice: Optional[str],
               language: Optional[str] = None, translate: bool = False) -> Response:
    """`translate`: an English reply, to be put in the voice's language first (SARA's replies);
    text sent to /speak is said as it is."""
    voice_id = voice or voice_for(session, registry, language)
    try:
        registry.voice_spec(voice_id)
    except UnknownVoiceError as exc:
        raise HTTPException(404, f"No voice '{voice_id}'; see GET /voices") from exc
    target = target_of(registry, voice_id, language) if translate else None
    try:
        speech = await run_in_threadpool(get_speaker().speak, registry, voice_id, text, target,
                                         choices.chosen(session, choices.COMMAND_MODEL))
    except SpeechError as exc:
        raise HTTPException(503, str(exc)) from exc
    return _audio(speech)


_WAV = {200: {"content": {"audio/wav": {}}, "description": "The words spoken, as a WAV recording"}}


@router.post("/speak", response_class=Response, responses=_WAV)
async def speak(body: SpeakRequest, session: Session = Depends(get_session),
                registry: ModelRegistry = Depends(get_registry)):
    """Say any text. Units are read out in full ("2 L" is "2 litres")."""
    return await _say(session, registry, body.text, body.voice)


@router.get("/speech/{key}", response_class=Response, responses=_WAV)
async def speech_by_key(key: str, registry: ModelRegistry = Depends(get_registry)):
    """The recording a voice answer names in `speech_url`. Usually ready already: it starts
    being made with the reply."""
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        raise HTTPException(404, "No such recording")
    try:
        speech = await run_in_threadpool(get_speaker().fetch, registry, key)
    except KeyError as exc:
        raise HTTPException(404, "No such recording") from exc
    except SpeechError as exc:
        raise HTTPException(503, str(exc)) from exc
    return _audio(speech)


def spoken_target(session: Session, registry: ModelRegistry, language: Optional[str]) -> Optional[str]:
    """The language a reply will be put in before it's spoken (None: said in English)."""
    try:
        return target_of(registry, voice_for(session, registry, language), language)
    except UnknownVoiceError:
        return None


def speech_url(session: Session, registry: ModelRegistry, text: Optional[str],
               language: Optional[str] = None, spoken: Optional[str] = None) -> Optional[str]:
    """Where an answer's reply can be heard (started now, when SARA_SPEAK_AHEAD is on), in the
    language it was asked in when there's a voice for it (spoken Hindi: the Hindi voice).
    `spoken`: the reply already in that language (app.persona), said as it is."""
    if not text:
        return None
    try:
        voice_id = voice_for(session, registry, language)
        target = target_of(registry, voice_id, language)
    except UnknownVoiceError:
        return None
    # her words already in that language are said as they are; the English stays for a fallback
    # voice that can't speak it (a local English voice never reads Hindi)
    key = get_speaker().prepare(registry, voice_id, text, ahead=get_settings().speak_ahead, target=target,
                                model_id=choices.chosen(session, choices.COMMAND_MODEL),
                                said=spoken if target else None)
    return f"/speech/{key}" if key else None


@router.get("/voice/{command_id}/speech", response_class=Response, responses=_WAV)
async def command_speech(command_id: int, voice: Optional[str] = Query(None, description="A voice id; empty = the one in use"),
                         session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry)):
    """The reply to a voice command, spoken. Usually ready already (it starts with the reply)."""
    command = session.get(VoiceCommand, command_id)
    if command is None:
        raise HTTPException(404, "No such command")
    if not command.reply:
        raise HTTPException(404, "That command has no reply to say")
    return await _say(session, registry, command.reply, voice, command.language, translate=True)


@router.get("/voices", response_model=list[VoiceInfo])
def list_voices(all: bool = Query(False, description="Also the voices SARA picks on her own (menu: false), "
                                                     "e.g. the Hindi one"),
                session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry)):
    """The voice menu. Each voice answers in the language spoken: the local one hands spoken Hindi
    to the local Hindi voice, a Gemini voice speaks both itself."""
    chosen = choices.resolved(session, registry, choices.VOICE)
    in_use = chosen if all else registry.menu_voice(chosen)
    voices = []
    for spec in registry.voice_specs() if all else registry.menu_voices():
        problem = registry.speech_engine(spec.id).problem()
        voices.append(VoiceInfo(id=spec.id, engine=spec.engine, voice=spec.voice, language=spec.language,
                                description=spec.description, default=spec.id == registry.default_voice_id,
                                in_use=spec.id == in_use, ready=problem is None, problem=problem))
    return voices


def settings_read(session: Session, registry: ModelRegistry) -> dict[str, SettingInfo]:
    result = {}
    for key in choices.KEYS:
        options = [v.id for v in registry.menu_voices()] if key == choices.VOICE else [m.id for m in registry.specs()]
        source = "set" if choices.stored(session, key) else ("env" if getattr(get_settings(), key) else "default")
        result[key] = SettingInfo(value=choices.resolved(session, registry, key), source=source, options=options)
    return result


@router.get("/settings", response_model=dict[str, SettingInfo])
def get_choices(session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry)):
    """Which voice speaks, and which AI model listens, understands commands and reads photos."""
    return settings_read(session, registry)


@router.put("/settings", response_model=dict[str, SettingInfo])
def put_choices(body: SettingsUpdate, session: Session = Depends(get_session),
                registry: ModelRegistry = Depends(get_registry)):
    """Switch voices or models without a restart, e.g. {"voice": "sara-hindi"} or
    {"command_model": "claude-haiku"}. Only the fields sent change; null resets one."""
    changes = body.model_dump(exclude_unset=True)
    try:
        for key, value in changes.items():
            if value is not None:
                choices.check(registry, key, value)
        for key, value in changes.items():
            choices.choose(session, registry, key, value, commit=False)
    except choices.ChoiceError as exc:
        session.rollback()
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    if changes.get(choices.VOICE):  # choosing a voice tries it at once, even if it was resting
        get_speaker().wake(changes[choices.VOICE])
    for key, value in changes.items():  # so does choosing a model (e.g. after turning on billing)
        if key != choices.VOICE and value:
            rest.wake(value)
    return settings_read(session, registry)
