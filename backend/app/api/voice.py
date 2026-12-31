"""Voice from the HMI or a phone: a recorded command in; what was said and what SARA did out.

The HMI sends the raw recording as the request body (Content-Type: audio/wav, 16-bit mono,
16 kHz, or 8 kHz from a Bluetooth speaker) and shows `text`, then `reply`. What was said is
turned into actions (app.commands): stock, the shopping list, questions, undo.

Changes wait for a yes (SARA_VOICE_CONFIRM): the reply asks "Add 2 L of Milk? Say yes or no.",
`pending` is true, and the next "yes" / "no" (spoken, typed, or POST /voice/{id}/confirm or
/cancel from a button) decides. A new request instead of yes/no drops the waiting one.

Who is speaking, when known, comes with the request: the X-Sara-Person header or ?person=
(a name or person id, e.g. the phone's owner). Then "my soap" is theirs.

Every answer has a `speech_url`: GET it for the reply spoken (a WAV), in the voice in use.
The models used are the ones chosen in /settings (or by voice), else the .env ones.
"""

import json
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.ai.base import ProviderError
from app.ai.extract import ExtractionFailedError
from app.ai.usage import note_call
from app import choices
from app.ai.registry import ModelRegistry, get_registry
from app.shops.registry import ShopRegistry, get_shop_registry
from app.api.ai import http_errors
from app.api.speech import speech_url, spoken_target
from app.commands.act import (CANCELLED, DONE, EXPIRED, PENDING, Outcome, answer_my_name, cancel_command,
                              carry_out, confirm_command, only_my_name, pending_command, recent_exchanges,
                              recent_question, stops, undo_last, yes_or_no)
from app.commands.understand import ActionKind
from app.commands.understand import display_name, understand
from app import people
from app.persona import voice as persona
from app.profile import chat as profile_chat
from app.prefs.service import open_question
from app.config import get_settings
from app.db.models import Person, Product, Store, VoiceCommand
from app.db.session import get_session
from app.speech.language import NAMES, SCRIPTS
from app.speech.transcribe import AudioError, transcribe

log = logging.getLogger("sara.voice")

router = APIRouter(prefix="/voice", tags=["voice"])

MAX_BYTES = 10 * 1024 * 1024  # 15 s of 16 kHz WAV is about 0.5 MB
VOCABULARY_SIZE = 80


class ActionInfo(BaseModel):
    kind: str  # add_stock, use, ..., note_fact, get_to_know, chat (a getting-to-know answer), undo, unclear
    message: str
    changed: bool  # whether anything changed (stock, the list, routines, people)
    product_id: Optional[int]
    product: Optional[str]


class MusicRequest(BaseModel):
    """For the HMI, which has the player: what to do once the reply was said."""

    do: str  # play, pause, resume, next, previous, louder, quieter or volume
    name: Optional[str] = None  # play: what to look for ("Seedhe Maut")
    artist: Optional[str] = None  # play: whose song or album, if said
    kind: Optional[str] = None  # play: song, artist, album or playlist, if said
    mine: bool = False  # play: their own playlist
    level: Optional[int] = None  # volume: 0 to 100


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
    pending: bool = False  # true: nothing changed yet; `reply` asks, and yes/no or the buttons decide
    status: Optional[str] = None  # done, pending, cancelled, expired
    speech_url: Optional[str] = None  # GET it for `reply` spoken (audio/wav); None when there's nothing to say
    # Set for an either-or question ("Juice is shared by everyone. Should it be just yours?"),
    # where no is an answer: what ✓ and ✗ do, for their labels. Otherwise ✗ cancels.
    yes_means: Optional[str] = None  # "keep Juice as yours"
    no_means: Optional[str] = None  # "add Juice to the shared stock"
    # true when SARA asked something (or was only called by name): keep the mic open for the
    # answer without "Hey SARA" again
    listening: bool = False
    details: Optional[str] = None  # a fuller answer for the screen (a recipe's steps); not spoken
    music: Optional[MusicRequest] = None  # only for a device that sent X-Sara-Music: 1


class TextCommand(BaseModel):
    text: str = Field(min_length=1, max_length=500, description="A typed command, e.g. 'add 2 litres of milk'")


class UndoResponse(BaseModel):
    reply: str


class DecisionResponse(BaseModel):
    """The answer to a confirm or cancel button."""

    command_id: int
    status: str  # done or cancelled
    reply: str  # what SARA did ("Added 2 L of Milk.") or "Cancelled, nothing changed."
    actions: list[ActionInfo] = []
    speech_url: Optional[str] = None


class CommandRead(BaseModel):
    id: int
    source: str
    text: str
    english: Optional[str]
    reply: str
    status: str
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


def speaker(session: Session, header: Optional[str], query: Optional[str]) -> Optional[Person]:
    """Who is speaking, from ?person= or the X-Sara-Person header: a person id, full name, or a
    first name only one person has."""
    said = (query or header or "").strip()
    if not said:
        return None
    if said.isdigit():
        person = session.get(Person, int(said))
    else:  # the full name, or a first name only one person has
        found = people.matching(session, said)
        if len(found) > 1:
            raise HTTPException(409, f"{people.which(found)} Send their id or full name.")
        person = found[0] if found else None
    if person is None:
        raise HTTPException(404, f"No person '{said}'; add them with POST /people")
    return person


_PERSON_QUERY = Query(None, description="Who is speaking: a person's name or id (or the X-Sara-Person header)")


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BYTES:
            raise HTTPException(413, "The recording is too large")
    return bytes(body)


def _switchable(session: Session, registry: ModelRegistry, shops: Optional[ShopRegistry]) -> str:
    apps = shops.describe(session) if shops is not None else ""
    return choices.describe(session, registry) + (f"\n{apps}" if apps else "")


def act_on(session: Session, registry: ModelRegistry, text: str, english: Optional[str],
           source: str, person: Optional[Person] = None,
           language: Optional[str] = None, shops: Optional[ShopRegistry] = None,
           tone: Optional[str] = None, music: bool = False) -> tuple[Optional[Outcome], int]:
    """Understand and carry out a command, or answer the question SARA is waiting on (a yes or no,
    or a getting-to-know question: app.profile.chat). A failing model doesn't lose what was
    heard: the reply says so instead. Returns the outcome and the model's latency (0 when no
    model was needed). `language`: what it was said in, when the speech model knows; the
    outcome's `language` is what the reply should be said in. The reply is then said SARA's way
    (app.persona); `tone`: how their voice sounded."""
    if only_my_name(text) or only_my_name(english):  # "सारा" too, through its English
        return answer_my_name(session, text, english, source=source, speaker_id=person.id if person else None,
                              language=language), 0
    outcome, latency = _act_on(session, registry, text, english, source, person, language, shops, music)
    outcome = profile_chat.follow_up(session, outcome)
    if outcome is not None and getattr(outcome, "chat_person_id", None):  # a chat answer is theirs
        person = session.get(Person, outcome.chat_person_id) or person
    outcome = good_morning(session, outcome, person)
    return tell_missed(session, her_way(session, registry, outcome, text, person, tone), person), latency


def good_morning(session: Session, outcome: Optional[Outcome], person: Optional[Person]) -> Optional[Outcome]:
    """Their first talk of the morning (after their morning_at, before noon, once a day) brings
    their summary: a greeting is answered with it, "what's my day?" is it; after anything else
    it waits in GET /announcements, to be played right after the reply."""
    from app.planner import reminders, summary
    if (outcome is None or person is None or getattr(outcome, "chat_id", None) or outcome.talk == "name"
            or not summary.morning_due(person)):
        return outcome
    today = reminders.now().date()
    if outcome.talk == "greeting":
        lines = summary.facts(session, person)
        outcome.facts = outcome.details = "\n".join(lines)
        outcome.reply = outcome.command.reply = summary.plain(person, lines)
        outcome.talk = "morning"
        summary.said_today(session, person, today)
    elif outcome.talk == "summary" and any(d.kind == ActionKind.my_day.value for d in outcome.done):
        summary.said_today(session, person, today)
    elif not outcome.pending and not outcome.reply.rstrip().endswith("?"):
        person.morning_queued_on = today  # said after this reply; an open question goes first
        session.add(person)
        session.commit()
    return outcome


def tell_missed(session: Session, outcome: Optional[Outcome], person: Optional[Person]) -> Optional[Outcome]:
    """Reminders of theirs that went unsaid (the HMI didn't say them in time): told first, once."""
    from app.planner.reminders import missed_note
    if outcome is None:
        return outcome
    note = missed_note(session, person.id if person else None)
    if note:
        outcome.reply = f"{note} {outcome.reply}"
        outcome.command.reply = outcome.reply
        outcome.spoken = None  # said again in full, in their language
        session.add(outcome.command)
        session.commit()
    return outcome


def her_way(session: Session, registry: ModelRegistry, outcome: Optional[Outcome], said: str,
            person: Optional[Person] = None, tone: Optional[str] = None) -> Optional[Outcome]:
    """The reply in SARA's words for this person (and already in the spoken language, when it
    will be said in Hindi or another one), when the personality is on."""
    if outcome is None or not get_settings().personality:
        return outcome
    target = spoken_target(session, registry, outcome.language)
    spoken_in = f"{NAMES.get(target, target)} (in {SCRIPTS.get(target, 'its usual')} script)" if target else None
    return persona.say_it_her_way(session, registry, outcome, said, person, tone, spoken_in)


def _person_of(session: Session, command: VoiceCommand) -> Optional[Person]:
    return session.get(Person, command.person_id) if command.person_id else None


_JUST_TALK = {ActionKind.talk, ActionKind.weather, ActionKind.look_up, ActionKind.cant_do, ActionKind.my_day,
              ActionKind.ask_reminders, ActionKind.snooze, ActionKind.play_music, ActionKind.control_music}


def _act_on(session: Session, registry: ModelRegistry, text: str, english: Optional[str], source: str,
            person: Optional[Person], language: Optional[str],
            shops: Optional[ShopRegistry], music: bool = False) -> tuple[Optional[Outcome], int]:
    settings = get_settings()
    waiting = pending_command(session, settings.voice_confirm_seconds)

    def said_in(outcome: Outcome, spoken: Optional[str]) -> Outcome:
        outcome.language = spoken or outcome.command.language
        return outcome

    if waiting is not None:
        answer = yes_or_no(text)
        if answer is None and english:
            answer = yes_or_no(english)
        if answer is not None:
            log.info("command %d %s by voice (no model)", waiting.id, "confirmed" if answer else "cancelled")
            if not answer and (stops(text) or stops(english)):
                return said_in(cancel_command(session, waiting), language), 0
            return said_in(confirm_command(session, waiting, registry=registry, answer=answer, shops=shops), language), 0
    chat_ms = 0
    if waiting is None and settings.profile_chat:
        chat = profile_chat.open_chat(session)
        if chat is not None and chat.question:
            outcome, chat_ms = profile_chat.answer(session, registry, chat, text, english, language, shops=shops)
            if outcome is not None:
                return outcome, chat_ms
            # not an answer but something to do: the chat ended, so do it as usual
    earlier = None if waiting else recent_question(session, settings.voice_confirm_seconds)
    asked = None
    if waiting is None and earlier is None:  # "How did you like the new Colgate?" just now
        question = open_question(session, settings.voice_confirm_seconds, person.id if person else None)
        product = session.get(Product, question.product_id) if question else None
        asked = display_name(product) if product else None
    try:
        understood, call = understand(registry.provider(choices.chosen(session, choices.COMMAND_MODEL)), session,
                                      text, english, switchable=_switchable(session, registry, shops),
                                      waiting=waiting.reply if waiting else None,
                                      speaker=person.name if person else None, earlier=earlier, asked=asked,
                                      recent=recent_exchanges(session), music=music)
    except (ProviderError, ExtractionFailedError) as exc:
        log.warning("command not understood: %s", exc)
        return None, 0
    note_call(session, "command", call)
    session.commit()  # before a change waiting for a yes rolls back what isn't saved
    actions, language = understood.actions, language or understood.language
    kinds = {a.kind for a in actions}
    if waiting is not None:
        if ActionKind.confirm in kinds:
            return said_in(confirm_command(session, waiting, registry=registry, shops=shops), language), call.latency_ms
        if ActionKind.cancel in kinds and ActionKind.undo not in kinds and not (stops(text) or stops(english)):
            # "no" (which, for an either-or question, is an answer); else nothing changes
            return said_in(confirm_command(session, waiting, registry=registry, answer=False, shops=shops),
                           language), call.latency_ms
        if kinds & {ActionKind.cancel, ActionKind.undo}:
            return said_in(cancel_command(session, waiting), language), call.latency_ms
        if not kinds <= _JUST_TALK:  # chat in between leaves the question waiting
            cancel_command(session, waiting)  # a new request replaces the one waiting for yes/no
    outcome = carry_out(session, text, english, actions, confirm=settings.voice_confirm, source=source,
                        model_id=call.model_id, latency_ms=call.latency_ms, speaker_id=person.id if person else None,
                        registry=registry, language=language, shops=shops, music=music)
    log.info("command model=%s actions=%s language=%s latency_ms=%d status=%s changed=%s", call.model_id,
             [a.kind.value for a in actions], language, call.latency_ms, outcome.command.status,
             outcome.command.changed)
    return said_in(outcome, language), call.latency_ms + chat_ms


def keeps_listening(outcome: Optional[Outcome]) -> bool:
    """Whether the HMI should keep listening: SARA asked something, or was only called by name."""
    if outcome is None:
        return False
    return outcome.pending or outcome.reply.rstrip().endswith("?") or outcome.talk == "name"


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
    person: Optional[str] = _PERSON_QUERY,
    x_sara_person: Optional[str] = Header(None),
    x_sara_music: Optional[str] = Header(None, description="1 = this device can play music"),
    session: Session = Depends(get_session),
    registry: ModelRegistry = Depends(get_registry),
    shops: ShopRegistry = Depends(get_shop_registry),
):
    """Turn one recorded command (the raw WAV as the body) into text, then do what it asks."""
    settings = get_settings()
    who = speaker(session, x_sara_person, person)
    audio = await _read_body(request)
    words = vocabulary(session)
    listening = model or choices.chosen(session, choices.SPEECH_MODEL)

    def run():
        heard = transcribe(registry.provider(listening), audio, words,
                           settings.voice_max_seconds)
        note_call(session, "speech", heard.call)
        session.commit()
        if not heard.text or not act:
            return heard, None, 0
        outcome, latency = act_on(session, registry, heard.text, heard.english, "voice", who, heard.language,
                                  shops=shops, tone=heard.tone, music=x_sara_music == "1")
        if outcome is not None and outcome.chat_person_id is not None:  # their voice, for recognising it later
            profile_chat.keep_sample(session, outcome.chat_person_id, outcome.chat_id, audio,
                                     request.headers.get("content-type"), heard.audio.seconds)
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
        pending=bool(outcome and outcome.pending), status=outcome.command.status if outcome else None,
        speech_url=speech_url(session, registry, reply, outcome.language if outcome else heard.language,
                              outcome.spoken if outcome else None),
        yes_means=outcome.yes_means if outcome else None, no_means=outcome.no_means if outcome else None,
        listening=keeps_listening(outcome), details=outcome.details if outcome else None,
        music=outcome.music if outcome else None,
    )


@router.post("/text", response_model=VoiceResponse)
async def text_command(body: TextCommand, person: Optional[str] = _PERSON_QUERY,
                       x_sara_person: Optional[str] = Header(None), x_sara_music: Optional[str] = Header(None),
                       session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry),
                       shops: ShopRegistry = Depends(get_shop_registry)):
    """The same as speaking, for a typed command (phones, testing)."""
    text = " ".join(body.text.split())
    if not text:
        raise HTTPException(422, "Type a command")
    who = speaker(session, x_sara_person, person)
    with http_errors():
        outcome, latency = await run_in_threadpool(act_on, session, registry, text, None, "text", who, shops=shops,
                                                   music=x_sara_music == "1")
    reply = outcome.reply if outcome else NOT_UNDERSTOOD
    return VoiceResponse(text=text, reply=reply, english=text, language=outcome.language if outcome else None,
                         seconds=None, model_id=None, latency_ms=latency, actions=_actions(outcome),
                         command_id=outcome.command.id if outcome else None,
                         pending=bool(outcome and outcome.pending),
                         status=outcome.command.status if outcome else None,
                         speech_url=speech_url(session, registry, reply, outcome.language if outcome else None,
                                               outcome.spoken if outcome else None),
                         yes_means=outcome.yes_means if outcome else None,
                         no_means=outcome.no_means if outcome else None,
                         listening=keeps_listening(outcome), details=outcome.details if outcome else None,
                         music=outcome.music if outcome else None)


def _waiting(session: Session, command_id: int) -> VoiceCommand:
    command = session.get(VoiceCommand, command_id)
    if command is None:
        raise HTTPException(404, "No such command")
    if command.status == PENDING:
        pending_command(session, get_settings().voice_confirm_seconds)  # expires it if it is too old
        session.refresh(command)
    message = {DONE: "That was already done.", CANCELLED: "That was already cancelled.",
               EXPIRED: "That waited too long and was dropped. Please say it again."}
    if command.status != PENDING:
        raise HTTPException(409, message.get(command.status, "That isn't waiting for a yes or no."))
    return command


@router.post("/{command_id}/confirm", response_model=DecisionResponse)
def confirm(command_id: int, session: Session = Depends(get_session),
            registry: ModelRegistry = Depends(get_registry), shops: ShopRegistry = Depends(get_shop_registry)):
    """Yes, for a command waiting for confirmation (the ✓ button). The same as saying "yes"."""
    outcome = profile_chat.follow_up(session, confirm_command(session, _waiting(session, command_id),
                                                              registry=registry, shops=shops))
    outcome = her_way(session, registry, outcome, "(tapped yes on the screen)", _person_of(session, outcome.command))
    return DecisionResponse(command_id=command_id, status=outcome.command.status, reply=outcome.reply,
                            actions=_actions(outcome),
                            speech_url=speech_url(session, registry, outcome.reply, outcome.command.language,
                                                  outcome.spoken))


@router.post("/{command_id}/cancel", response_model=DecisionResponse)
def cancel(command_id: int, drop: bool = Query(False, description="Drop it even when no is an answer "
                                                                   "(no_means was set): nothing changes"),
           session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry),
           shops: ShopRegistry = Depends(get_shop_registry)):
    """No, for a command waiting for confirmation (the ✗ button). The same as saying "no": nothing
    changes, except for an either-or question (no_means was set), where no does that instead."""
    command = _waiting(session, command_id)
    outcome = profile_chat.follow_up(session, cancel_command(session, command) if drop
                                     else confirm_command(session, command, registry=registry, answer=False,
                                                          shops=shops))
    outcome = her_way(session, registry, outcome, "(tapped no on the screen)", _person_of(session, outcome.command))
    return DecisionResponse(command_id=command_id, status=outcome.command.status, reply=outcome.reply,
                            actions=_actions(outcome),
                            speech_url=speech_url(session, registry, outcome.reply, outcome.command.language,
                                                  outcome.spoken))


@router.post("/undo", response_model=UndoResponse)
def undo(session: Session = Depends(get_session)):
    """Undo the last command that changed something (the same as saying "undo")."""
    return UndoResponse(reply=undo_last(session))


@router.get("/history", response_model=list[CommandRead])
def history(limit: int = Query(20, ge=1, le=200), session: Session = Depends(get_session)):
    """Recent commands, newest first: what was said, understood and done."""
    commands = session.exec(select(VoiceCommand).order_by(col(VoiceCommand.id).desc()).limit(limit)).all()
    return [CommandRead(id=c.id, source=c.source, text=c.text, english=c.english, reply=c.reply, status=c.status,
                        changed=c.changed,
                        actions=json.loads(c.actions or "[]"), model_id=c.model_id, created_at=c.created_at,
                        undone_at=c.undone_at) for c in commands]
