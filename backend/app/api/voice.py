"""Voice from the HMI or a phone: a recorded command in; what was said and what SARA did out.

The HMI sends the raw recording as the request body (Content-Type: audio/wav, 16-bit mono,
16 kHz, or 8 kHz from a Bluetooth speaker) and shows `text`, then `reply`. What was said is
turned into actions (app.commands): stock, the shopping list, questions, undo.

Changes wait for a yes (SARA_VOICE_CONFIRM): the reply asks "Add 2 L of Milk? Say yes or no.",
`pending` is true, and the next "yes" / "no" (spoken, typed, or POST /voice/{id}/confirm or
/cancel from a button) decides. A new request instead of yes/no drops the waiting one.

Who is speaking, when known, comes with the request: the X-Sara-Person header or ?person=
(a name or person id, e.g. the phone's owner). Then "my soap" is theirs. A recording's voice is
also compared with everyone's voiceprints (app.voiceid): a voice SARA is sure of wins over the
picker; when she isn't sure and it matters, she asks who it was, then does it as them. `speaker`
says who she took it to be, and how.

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
from app.commands.act import (CANCELLED, DONE, EXPIRED, PENDING, Done, Outcome, answer_my_name, cancel_command,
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
from app import voiceid
from app.voiceid import VoiceMatch
from app.voiceid import prints as voiceprints
from app.voiceid import who as asking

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


class SpeakerInfo(BaseModel):
    """Who SARA took the speaker to be."""

    id: int
    name: str
    first_name: str
    how: str  # voice (she knew the voice), picker (the screen or phone said), asked (she asked)
    sure: Optional[float] = None  # how much it sounded like them, 0..1, when the voice was compared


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
    speaker: Optional[SpeakerInfo] = None  # who she took it to be; None when nobody is known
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
           tone: Optional[str] = None, voice: Optional[VoiceMatch] = None,
           music: bool = False) -> tuple[Optional[Outcome], int]:
    """Understand and carry out a command, or answer the question SARA is waiting on (a yes or no,
    or a getting-to-know question: app.profile.chat). A failing model doesn't lose what was
    heard: the reply says so instead. Returns the outcome and the model's latency (0 when no
    model was needed). `language`: what it was said in, when the speech model knows; the
    outcome's `language` is what the reply should be said in. The reply is then said SARA's way
    (app.persona); `tone`: how their voice sounded. `voice`: whom the recording sounded like
    (app.voiceid): when it's unsure and the command needs to know, she asks who it was."""
    if only_my_name(text) or only_my_name(english):  # "सारा" too, through its English
        return answer_my_name(session, text, english, source=source, speaker_id=person.id if person else None,
                              language=language), 0
    unsure = _unsure(session, person, voice)
    outcome, latency = _act_on(session, registry, text, english, source, person, language, shops, bool(unsure),
                               music)
    outcome = profile_chat.follow_up(session, outcome)
    if outcome is not None and getattr(outcome, "chat_person_id", None):  # a chat answer is theirs
        person = session.get(Person, outcome.chat_person_id) or person
    elif person is None:
        outcome = asking.ask(session, outcome, unsure)
    outcome = good_morning(session, outcome, person, registry)
    return tell_missed(session, her_way(session, registry, outcome, text, person, tone), person), latency


def _unsure(session: Session, person: Optional[Person], voice: Optional[VoiceMatch]) -> list[Person]:
    """Whom the voice may be, when nobody is known and SARA isn't sure."""
    if person is not None or voice is None:
        return []
    found = [session.get(Person, pid) for pid in voice.candidates]
    return [p for p in found if p is not None]


def choose(session: Session, picked: Optional[Person], voice: Optional[VoiceMatch]) -> tuple[Optional[Person],
                                                                                             Optional[str]]:
    """Who is speaking: a voice SARA is sure of, else the picker's person, else nobody."""
    if voice is not None and voice.confident and voice.person_id is not None:
        heard = session.get(Person, voice.person_id)
        if heard is not None:
            if picked is not None and picked.id != heard.id:
                log.info("voice says person %d, the picker said %d: the voice wins", heard.id, picked.id)
            return heard, "voice"
    return (picked, "picker") if picked is not None else (None, None)


def learn(session: Session, outcome: Optional[Outcome], voice: Optional[VoiceMatch], picked: Optional[Person],
          how: Optional[str], kept_sample: bool) -> None:
    """Keep the recording's voiceprint: as theirs when SARA was sure (and the picker agreed), or
    for later when she asked who it was."""
    if voice is None or outcome is None:
        return
    if how == "voice" and not kept_sample and (picked is None or picked.id == voice.person_id):
        voiceprints.add(session, voice.vector, "command", voice.person_id, command_id=outcome.command.id)
    elif outcome.command.asked_who:
        voiceprints.add(session, voice.vector, "asked", None, command_id=outcome.command.id)
    session.commit()


def run_as(session: Session, registry: ModelRegistry, row: VoiceCommand, person: Person, source: str,
           voice: Optional[VoiceMatch] = None, shops: Optional[ShopRegistry] = None,
           tone: Optional[str] = None) -> Outcome:
    """They said who it was: what waited on it is done as them, and their voice is learnt."""
    waiting_actions = asking.actions(row)
    asking.answered(session, row)
    voiceprints.claim(session, row.id, person.id)
    if voice is not None:
        voiceprints.add(session, voice.vector, "asked", person.id, command_id=row.id)
    session.commit()
    outcome = carry_out(session, row.text, row.english, waiting_actions, confirm=get_settings().voice_confirm,
                        source=source, speaker_id=person.id, registry=registry, language=row.language, shops=shops)
    outcome.language = row.language or outcome.language
    outcome = profile_chat.follow_up(session, outcome)
    outcome = good_morning(session, outcome, person, registry)
    return tell_missed(session, her_way(session, registry, outcome, row.text, person, tone), person)


def answer_who(session: Session, registry: ModelRegistry, text: str, english: Optional[str], source: str,
               language: Optional[str], shops: Optional[ShopRegistry] = None, voice: Optional[VoiceMatch] = None,
               tone: Optional[str] = None) -> Optional[tuple[Outcome, Optional[Person]]]:
    """The answer to "who was that?", if SARA asked and this is one: the outcome, and who it was.
    Anything else drops the question (None: it's a command of its own)."""
    row = asking.waiting(session)
    if row is None:
        return None
    person = asking.answered_by(session, row, text, english, voice)
    if person is not None:
        log.info("command %d was person %d (they said)", row.id, person.id)
        return run_as(session, registry, row, person, source, voice, shops, tone), person
    said_no, still = asking.said_no(row, session, text, english), asking.actions(row)
    asking.answered(session, row)
    if said_no:  # "was that you, Raj?" "no": who then?
        reply = asking.question([])
        command = VoiceCommand(source=source, text=row.text, english=row.english, language=row.language,
                               reply=reply, status=DONE, asked_who=json.dumps(
                                   {"candidates": [], "actions": [a.model_dump(mode="json") for a in still]}))
        session.add(command)
        session.commit()
        session.refresh(command)
        return Outcome(reply=reply, done=[Done(ActionKind.unclear.value, reply)], command=command,
                       language=language), None
    session.commit()
    return None


def _speaker_info(person: Optional[Person], how: Optional[str], voice: Optional[VoiceMatch]) -> Optional[SpeakerInfo]:
    if person is None:
        return None
    sure = voice.scores.get(person.id) if voice is not None else None
    return SpeakerInfo(id=person.id, name=person.name, first_name=people.first_name(person), how=how or "picker",
                       sure=round(max(0.0, min(1.0, sure)), 2) if sure is not None else None)


def good_morning(session: Session, outcome: Optional[Outcome], person: Optional[Person],
                 registry=None) -> Optional[Outcome]:
    """Their first talk of the morning (after their morning_at, before noon, once a day) brings
    their summary: a greeting is answered with it, "what's my day?" is it; after anything else
    it waits in GET /announcements, to be played right after the reply."""
    from app.planner import reminders, summary
    if (outcome is None or person is None or getattr(outcome, "chat_id", None) or outcome.talk == "name"
            or not summary.morning_due(person)):
        return outcome
    today = reminders.now().date()
    if outcome.talk == "greeting":
        lines = summary.facts(session, person, registry=registry)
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
              ActionKind.ask_reminders, ActionKind.snooze, ActionKind.play_music, ActionKind.control_music,
              ActionKind.meal_ideas, ActionKind.recipe, ActionKind.ask_meal_plan}


def _act_on(session: Session, registry: ModelRegistry, text: str, english: Optional[str], source: str,
            person: Optional[Person], language: Optional[str],
            shops: Optional[ShopRegistry], unsure: bool = False,
            music: bool = False) -> tuple[Optional[Outcome], int]:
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
                        registry=registry, language=language, shops=shops, unsure=unsure,
                        music=music)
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
    picked = speaker(session, x_sara_person, person)
    audio = await _read_body(request)
    words = vocabulary(session)
    listening = model or choices.chosen(session, choices.SPEECH_MODEL)
    started = voiceid.listen(audio) if act else None  # their voiceprint, made while it's transcribed

    def run():
        heard = transcribe(registry.provider(listening), audio, words,
                           settings.voice_max_seconds)
        note_call(session, "speech", heard.call)
        session.commit()
        match = voiceid.hear(session, started)
        who, how = choose(session, picked, match)
        if not heard.text or not act:
            return heard, None, 0, who, how, match
        answered = answer_who(session, registry, heard.text, heard.english, "voice", heard.language, shops, match,
                              heard.tone)
        if answered is not None:
            outcome, latency = answered[0], 0
            if answered[1] is not None:
                who, how = answered[1], "asked"
        else:
            outcome, latency = act_on(session, registry, heard.text, heard.english, "voice", who, heard.language,
                                      shops=shops, tone=heard.tone, voice=match,
                                      music=x_sara_music == "1")
        kept = None
        if outcome is not None and outcome.chat_person_id is not None:  # their voice, for recognising it later
            kept = profile_chat.keep_sample(session, outcome.chat_person_id, outcome.chat_id, audio,
                                            request.headers.get("content-type"), heard.audio.seconds)
            if kept is not None and match is not None:
                voiceprints.add(session, match.vector, "sample", kept.person_id, voice_sample_id=kept.id)
                session.commit()
            who = session.get(Person, outcome.chat_person_id) or who
        if answered is None:
            learn(session, outcome, match, picked, how, kept is not None)
        return heard, outcome, latency, who, how if who is not None else None, match

    try:
        with http_errors():
            heard, outcome, command_ms, who, how, match = await run_in_threadpool(run)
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
        speaker=_speaker_info(who, how, match),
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
    how = "picker" if who is not None else None

    def run():
        answered = answer_who(session, registry, text, None, "text", None, shops)
        if answered is not None:
            return answered[0], 0, answered[1] or who, "asked" if answered[1] else how
        outcome, latency = act_on(session, registry, text, None, "text", who, shops=shops, music=x_sara_music == "1")
        return outcome, latency, who, how

    with http_errors():
        outcome, latency, who, how = await run_in_threadpool(run)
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
                         speaker=_speaker_info(who, how, None),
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
    """Yes, for a command waiting for confirmation (the ✓ button). The same as saying "yes". For
    "Prateek or Raj?", the first name (yes_means)."""
    if (row := session.get(VoiceCommand, command_id)) is not None and row.asked_who:
        return _who_button(session, registry, shops, row, first=True)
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
    changes, except for an either-or question (no_means was set), where no does that instead.
    For "Prateek or Raj?", the second name (no_means)."""
    if (row := session.get(VoiceCommand, command_id)) is not None and row.asked_who and not drop:
        return _who_button(session, registry, shops, row, first=False)
    command = _waiting(session, command_id)
    outcome = profile_chat.follow_up(session, cancel_command(session, command) if drop
                                     else confirm_command(session, command, registry=registry, answer=False,
                                                          shops=shops))
    outcome = her_way(session, registry, outcome, "(tapped no on the screen)", _person_of(session, outcome.command))
    return DecisionResponse(command_id=command_id, status=outcome.command.status, reply=outcome.reply,
                            actions=_actions(outcome),
                            speech_url=speech_url(session, registry, outcome.reply, outcome.command.language,
                                                  outcome.spoken))


def _who_button(session: Session, registry: ModelRegistry, shops: Optional[ShopRegistry], row: VoiceCommand,
                first: bool) -> DecisionResponse:
    """A name tapped for "Prateek or Raj?" (or yes / no for "was that you, Raj?")."""
    asked = asking.candidates(session, row)
    person = (asked[0] if asked else None) if first else (asked[1] if len(asked) == 2 else None)
    if person is None:
        asking.answered(session, row)
        session.commit()
        reply = "Okay, sorry! Tell me again with your name."
        return DecisionResponse(command_id=row.id, status=row.status, reply=reply,
                                speech_url=speech_url(session, registry, reply, row.language, None))
    outcome = run_as(session, registry, row, person, row.source, shops=shops)
    return DecisionResponse(command_id=row.id, status=outcome.command.status, reply=outcome.reply,
                            actions=_actions(outcome),
                            speech_url=speech_url(session, registry, outcome.reply, outcome.language, outcome.spoken))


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
