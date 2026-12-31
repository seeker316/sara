"""The household. Renaming and deleting someone are open to anyone with the API token for now;
they should need a login later (planned with the rest of the security work).

Getting to know someone on the screen (app.profile.chat): POST /people/{id}/chat starts the
chat, /chat/answer takes each answer, /chat/stop ends it. By voice it starts on its own after
"add Raj". What SARA knows about someone that isn't a taste is under /people/{id}/about.
"Learn my voice" (app.voiceid): GET /people/{id}/voice for sentences to read, POST a recording of
each to /people/{id}/voice."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, update
from sqlmodel import Session, SQLModel, col, select

from app import people
from app.ai.registry import ModelRegistry, get_registry
from app.api.ai import http_errors
from app.api.schemas import (BondRead, ChatAnswer, ChatTurnRead, FactCreate, FactRead, PersonCreate, PersonDeleted, PersonRead,
                             PersonUpdate, VoiceSampleRead)
from app.api.speech import speech_url
from app.commands.act import FACT_TOPICS, PENDING
from app.config import get_settings
from app.db.models import (CategoryStyle, DietRule, MealPlan, Person, PersonFact, Preference, ProfileChat, QualityWant, Reminder,
                           Routine, ShoppingItem, StockLot, TasteQuestion, TasteSignal, VoiceCommand, Voiceprint,
                           VoiceSample)
from app.db.session import get_session
from app.persona import bond as bonds
from app.profile import chat as profile_chat
from app.shops.registry import ShopRegistry, get_shop_registry

router = APIRouter(prefix="/people", tags=["people"])


def _get(session: Session, person_id: int) -> Person:
    person = session.get(Person, person_id)
    if person is None:
        raise HTTPException(404, "Person not found")
    return person


def _names(body: PersonCreate) -> tuple[str, str]:
    """The first and last name asked for (both needed, so two Rajs aren't mixed up)."""
    if body.first_name and body.first_name.strip():
        first, last = " ".join(body.first_name.split()), " ".join((body.last_name or "").split()) or None
    else:
        first, last = people.split_name(body.name or "")
    if not first or not last:
        raise HTTPException(422, "Please give a first and last name")
    return first, last


@router.get("", response_model=list[PersonRead])
def list_people(session: Session = Depends(get_session)):
    return session.exec(select(Person).order_by(Person.name)).all()


@router.post("", response_model=PersonRead, status_code=201)
def create_person(body: PersonCreate, session: Session = Depends(get_session)):
    """Add someone, with a first and a last name. If SARA remembers someone of that name (their
    profile was deleted), she asks them if that's them when they first talk, or in their
    getting-to-know chat."""
    person = Person()
    people.set_name(person, *_names(body))
    if people.named(session, person.name):
        raise HTTPException(409, f"'{person.name}' already exists")
    session.add(person)
    session.commit()
    session.refresh(person)
    return person


@router.patch("/{person_id}", response_model=PersonRead)
def rename_person(person_id: int, body: PersonUpdate, session: Session = Depends(get_session)):
    """Rename someone (everything of theirs follows: it is stored by id, not by name), and/or set
    from when their morning summary is given (on their first talk after it): `morning_at`
    "07:30", or null to stop it."""
    from app.planner.summary import UNTIL_HOUR
    person = _get(session, person_id)
    if body.name or body.first_name or body.last_name:
        first, last = _names(body)
        if people.named(session, people.full_name(first, last), but=person.id):
            raise HTTPException(409, f"'{people.full_name(first, last)}' already exists")
        people.set_name(person, first, last)
    elif "morning_at" not in body.model_fields_set:
        raise HTTPException(422, "Give a new name or morning_at")
    if "morning_at" in body.model_fields_set:
        if body.morning_at is not None:
            hour, minute = map(int, body.morning_at.split(":"))
            if hour >= UNTIL_HOUR or minute > 59:
                raise HTTPException(422, "The morning summary is for mornings: a time before 12:00")
            body.morning_at = f"{hour:02d}:{minute:02d}"
        person.morning_at = body.morning_at
    session.add(person)
    session.commit()
    session.refresh(person)
    return person


# their own rows, deleted with them
_THEIRS = ("routine", "preference", "dietrule", "qualitywant", "categorystyle", "tastesignal", "tastequestion",
           "personfact", "profilechat", "voicesample", "voiceprint", "bond")


@router.delete("/{person_id}", response_model=PersonDeleted)
def delete_person(person_id: int, give_to: Optional[int] = Query(None, description="Give their personal "
                                                                   "stock to this person instead of nobody"),
                  session: Session = Depends(get_session)):
    """Remove someone from the household. Their personal stock stays, belonging to nobody (say or
    set whose it is) or to `give_to`; their routines, likes and diet rules go; their shopping-list
    entries become everyone's, and their name is taken off the history (who bought, used or said
    what). SARA still remembers them: how she feels about them, what she learnt about them and
    their voice recordings are kept, and if a new profile with the same full name turns out to be
    them (she asks), it all comes back. Can't be undone."""
    person = _get(session, person_id)
    if give_to is not None and (give_to == person.id or session.get(Person, give_to) is None):
        raise HTTPException(422, "give_to must be someone else in the household")
    stock = session.exec(select(func.count()).select_from(StockLot).where(
        StockLot.owner_id == person.id, col(StockLot.finished_at).is_(None))).one()
    routines = session.exec(select(Routine).where(Routine.person_id == person.id)).all()
    entries = session.exec(select(func.count()).select_from(ShoppingItem).where(
        ShoppingItem.for_id == person.id, col(ShoppingItem.done_at).is_(None))).one()
    preferences = session.exec(select(Preference).where(Preference.person_id == person.id)).all()
    tastes = [row for table in (DietRule, QualityWant, CategoryStyle, TasteSignal, TasteQuestion)
              for row in session.exec(select(table).where(table.person_id == person.id)).all()]
    gone = {p.id for p in preferences}
    for question in session.exec(select(TasteQuestion)).all():
        if question.preference_id in gone:
            question.preference_id = None  # answered with a preference that goes now
            session.add(question)
    session.flush()
    reminders = session.exec(select(Reminder).where(Reminder.person_id == person.id)).all()
    meals = session.exec(select(MealPlan).where(MealPlan.person_id == person.id)).all()  # just theirs
    for row in [*routines, *tastes, *preferences, *reminders, *meals]:
        session.delete(row)
    facts = session.exec(select(func.count()).select_from(PersonFact).where(PersonFact.person_id == person.id)).one()
    samples = session.exec(select(func.count()).select_from(VoiceSample).where(
        VoiceSample.person_id == person.id)).one()
    former = people.remember(session, person)  # before their chats go (her notes and recordings stay)
    facts -= session.exec(select(func.count()).select_from(PersonFact).where(PersonFact.former_id == former.id)).one() \
        if former else 0
    samples -= session.exec(select(func.count()).select_from(VoiceSample).where(
        VoiceSample.former_id == former.id)).one() if former else 0
    profile_chat.forget_chats(session, person.id)
    for print_ in session.exec(select(Voiceprint).where(Voiceprint.person_id == person.id)).all():
        session.delete(print_)  # not remembered: their voice goes too
    bonds.forget(session, person.id)
    if give_to is not None:
        session.execute(update(StockLot).where(StockLot.owner_id == person.id).values(owner_id=give_to))
    session.flush()
    # every other reference to them (owner, who did it, whose it is) becomes empty
    for table in SQLModel.metadata.sorted_tables:
        for fk in table.foreign_keys:
            if fk.column.table.name == "person" and table.name not in _THEIRS:
                session.execute(update(table).where(fk.parent == person.id).values({fk.parent.name: None}))
    heir = session.get(Person, give_to) if give_to is not None else None
    deleted = PersonDeleted(deleted=person.name, stock_lots=stock, given_to=heir.name if heir else None,
                            routines_removed=len(routines),
                            preferences_removed=len(preferences) + len(tastes) - sum(isinstance(t, (TasteSignal,
                                                                                   TasteQuestion)) for t in tastes),
                            list_entries_for_everyone=entries, facts_removed=facts, voice_samples_removed=samples,
                            remembered=former is not None)
    session.delete(person)
    session.commit()
    return deleted


# ---------- getting to know them ----------

def _turn(session: Session, registry: ModelRegistry, chat: ProfileChat, reply: str,
          command_id: Optional[int] = None, language: Optional[str] = None) -> ChatTurnRead:
    session.refresh(chat)
    person = session.get(Person, chat.person_id)
    waiting = session.get(VoiceCommand, chat.pending_command_id) if chat.pending_command_id else None
    pending = waiting is not None and waiting.status == PENDING
    return ChatTurnRead(chat_id=chat.id, person_id=chat.person_id, person=person.name if person else "",
                        status=chat.status, reply=reply, question=chat.question, pending=pending,
                        command_id=waiting.id if pending else command_id, asked=chat.asked,
                        max_questions=get_settings().profile_chat_max_questions,
                        noted=profile_chat.notes(session, chat), speech_url=speech_url(session, registry, reply,
                                                                                         language))


def _open_chat(session: Session, person_id: int) -> ProfileChat:
    _get(session, person_id)
    chat = profile_chat.chat_of(session, person_id)
    if chat is None:
        raise HTTPException(404, "No chat going on with them; start one with POST /people/{id}/chat")
    return chat


@router.post("/{person_id}/chat", response_model=ChatTurnRead, status_code=201)
def start_chat(person_id: int, session: Session = Depends(get_session),
               registry: ModelRegistry = Depends(get_registry)):
    """Start getting to know someone (a new chat; one already going on ends). `reply` greets them
    and asks the first question."""
    person = _get(session, person_id)
    chat = profile_chat.start(session, person, source="screen")
    return _turn(session, registry, chat, profile_chat.opening(chat, person))


@router.get("/{person_id}/chat", response_model=ChatTurnRead)
def get_chat(person_id: int, session: Session = Depends(get_session),
             registry: ModelRegistry = Depends(get_registry)):
    """The chat going on with them now (404 when none): the question waiting, or the yes or no."""
    chat = _open_chat(session, person_id)
    waiting = session.get(VoiceCommand, chat.pending_command_id) if chat.pending_command_id else None
    return _turn(session, registry, chat, chat.question or (waiting.reply if waiting else ""))


@router.post("/{person_id}/chat/answer", response_model=ChatTurnRead)
async def answer_chat(person_id: int, body: ChatAnswer, session: Session = Depends(get_session),
                      registry: ModelRegistry = Depends(get_registry),
                      shops: ShopRegistry = Depends(get_shop_registry)):
    """Their answer to the question waiting (typed, or a suggestion tapped). What it tells is
    saved (one undoable command per answer); a diet rule or allergy asks for a yes first."""
    chat = _open_chat(session, person_id)
    if not chat.question:
        raise HTTPException(409, "Waiting for a yes or no first (POST /voice/{command_id}/confirm or /cancel)")
    text = " ".join(body.text.split())
    with http_errors():
        outcome, _ = await run_in_threadpool(profile_chat.answer, session, registry, chat, text, None, None,
                                             shops=shops, force=True)
    return _turn(session, registry, chat, outcome.reply, outcome.command.id, outcome.language)


@router.post("/{person_id}/chat/stop", response_model=ChatTurnRead)
def stop_chat(person_id: int, session: Session = Depends(get_session),
              registry: ModelRegistry = Depends(get_registry)):
    """End the chat now; `reply` says what was noted."""
    chat = _open_chat(session, person_id)
    return _turn(session, registry, chat, profile_chat.stop(session, chat))


@router.get("/{person_id}/about", response_model=list[FactRead])
def list_facts(person_id: int, session: Session = Depends(get_session)):
    """What SARA knows about them that isn't a taste ("plays badminton"), oldest first. Their
    likes and diet rules are under /preferences."""
    _get(session, person_id)
    return session.exec(select(PersonFact).where(PersonFact.person_id == person_id)
                        .order_by(col(PersonFact.id))).all()


@router.post("/{person_id}/about", response_model=FactRead, status_code=201)
def add_fact(person_id: int, body: FactCreate, session: Session = Depends(get_session)):
    _get(session, person_id)
    fact = " ".join(body.fact.split()).rstrip(".")
    if not fact:
        raise HTTPException(422, "Say what to remember")
    topic = body.topic.strip().lower()
    row = PersonFact(person_id=person_id, topic=topic if topic in FACT_TOPICS else "other", fact=fact,
                     source="manual")
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


@router.delete("/{person_id}/about/{fact_id}", status_code=204)
def delete_fact(person_id: int, fact_id: int, session: Session = Depends(get_session)):
    row = session.get(PersonFact, fact_id)
    if row is None or row.person_id != person_id:
        raise HTTPException(404, "No such fact")
    session.delete(row)
    session.commit()


# ---------- learn my voice ----------

SENTENCES = (
    "Hi SARA, add two litres of milk to the shopping list, please.",
    "Remind me to call mom at six in the evening.",
    "Kal subah saat baje mujhe gym yaad dilana.",
    "What's the weather like today, and what's my day looking like?",
    "Mera sabun khatam hone wala hai, usse list mein daal do.",
)
ENOUGH = 3  # voiceprints for SARA to know a voice
MAX_RECORDING = 2 * 1024 * 1024


class VoiceRead(BaseModel):
    """How well SARA knows someone's voice (from their chat answers, these recordings and
    commands she was sure about). Everything stays on this box."""

    enabled: bool  # false: no speaker model on this box, voices aren't recognised
    prints: int
    enough: bool  # she knows the voice
    sentences: list[str]  # to read aloud, one recording each


class VoiceLearnt(VoiceRead):
    kept: bool  # this recording was used (false: too short, too quiet, or not a WAV)
    sounds_like: Optional[str] = None  # set when it sounded clearly like someone else: say so


def _voice_read(session: Session, person_id: int) -> dict:
    from app import voiceid
    from app.voiceid import prints
    count = prints.count(session, person_id)
    return {"enabled": voiceid.enabled(), "prints": count, "enough": count >= ENOUGH, "sentences": list(SENTENCES)}


@router.get("/{person_id}/voice", response_model=VoiceRead)
def get_voice(person_id: int, session: Session = Depends(get_session)):
    """How well SARA knows their voice, and sentences to read for "learn my voice"."""
    _get(session, person_id)
    return _voice_read(session, person_id)


@router.post("/{person_id}/voice", response_model=VoiceLearnt)
async def learn_voice(person_id: int, request: Request, session: Session = Depends(get_session)):
    """One "learn my voice" recording (the raw WAV as the body, a sentence read aloud): kept on
    this box as theirs, like their chat answers."""
    from app import voiceid
    from app.voiceid import engine, match, prints
    person = _get(session, person_id)
    if not voiceid.enabled():
        raise HTTPException(409, "Voices aren't recognised on this box (no speaker model)")
    from app.speech.transcribe import AudioError, inspect_audio
    audio = await request.body()
    if len(audio) > MAX_RECORDING:
        raise HTTPException(413, "The recording is too large")
    try:
        seconds = inspect_audio(audio).seconds
    except AudioError as exc:
        raise HTTPException(422, str(exc)) from exc

    def run() -> dict:
        vector = engine.embed(audio)
        if vector is None:
            return {**_voice_read(session, person_id), "kept": False}
        heard = match.identify(session, vector)
        other = session.get(Person, heard.person_id) if heard.confident and heard.person_id != person.id else None
        if other is not None:  # it's someone else's voice: not kept as theirs
            return {**_voice_read(session, person_id), "kept": False, "sounds_like": people.first_name(other)}
        sample = profile_chat.keep_sample(session, person.id, None, audio, request.headers.get("content-type"),
                                          seconds)
        prints.add(session, vector, "learn", person.id, voice_sample_id=sample.id if sample else None)
        session.commit()
        return {**_voice_read(session, person_id), "kept": True}

    return await run_in_threadpool(run)


@router.get("/{person_id}/voice-samples", response_model=list[VoiceSampleRead])
def list_voice_samples(person_id: int, session: Session = Depends(get_session)):
    """Their spoken chat answers kept on this box (for recognising voices later). The recordings
    themselves are never served."""
    _get(session, person_id)
    return session.exec(select(VoiceSample).where(VoiceSample.person_id == person_id)
                        .order_by(col(VoiceSample.id))).all()


@router.delete("/{person_id}/voice-samples")
def delete_voice_samples(person_id: int, session: Session = Depends(get_session)) -> dict:
    """Delete their kept recordings, files too."""
    _get(session, person_id)
    removed = profile_chat.delete_samples(session, person_id)
    session.commit()
    return {"removed": removed}


@router.get("/{person_id}/bond", response_model=BondRead)
def get_bond(person_id: int, session: Session = Depends(get_session)):
    """How SARA feels about them (never shown on the screen; for a look behind the scenes):
    -100..100 each, her note on how she wants to be with them, and how they talk to her.
    Read only on purpose: her feelings change only through how she's treated, and with time."""
    _get(session, person_id)
    bond = bonds.bond_of(session, person_id)
    bonds.fade(bond)
    mood, strength = bonds.mood_of(session)
    return BondRead(person_id=person_id, warmth=round(bond.warmth, 1), trust=round(bond.trust, 1),
                    play=round(bond.play, 1), flirt=round(bond.flirt, 1), annoyed=round(bond.annoyed, 1),
                    stance=bond.stance or None, style=bond.style or None, talks=bond.talks,
                    last_talk_at=bond.last_talk_at, sara_mood=mood, sara_mood_strength=strength)

