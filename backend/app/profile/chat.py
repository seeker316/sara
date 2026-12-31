"""Getting to know someone: a short, casual chat when they are added ("add Raj"), or when asked
("get to know me"), by voice or on the screen.

SARA asks one easy question at a time (what they do, favourite food, anything they don't eat, tea
or coffee, hobbies...), reacts to the answer like a friend would, and picks the next question from
what was said, up to SARA_PROFILE_CHAT_MAX_QUESTIONS. What it hears is saved through ordinary
commands, so it is undoable one answer at a time: likes and facts ("plays badminton") straight
away, diet rules and allergies after a yes. "skip" moves on, "stop" or "that's all" ends it, and
something that isn't an answer ("add milk to the list") ends the chat and is done as usual. At
the end SARA reads back what it noted.

While a chat is open, what is said counts as that person's answer, whoever the screen says is
speaking (whoever added Raj is often still picked while Raj answers). Their spoken answers are kept on the Jetson (data/voice-samples, never sent
anywhere) for recognising voices later, and deleted with them.

One model call per answer (about 2k tokens); the opening question, skip and stop need none.
"""

import contextlib
import json
import logging
import os
import re
import uuid
from datetime import timedelta
from typing import Optional

from pydantic import BaseModel
from sqlmodel import Session, col, select

from app import choices, people
from app.ai.base import ProviderError
from app.ai.extract import ExtractionFailedError, prompt_template, run_structured
from app.ai.usage import note_call
from app.commands.act import DONE, PENDING, Done, Outcome, carry_out, undo_last
from app.commands.understand import Action, ActionKind, display_name
from app.config import get_settings
from app.db.models import (DietRule, Person, PersonFact, Preference, Product, ProfileChat, VoiceCommand, Voiceprint,
                           VoiceSample, as_utc, utcnow)
from app.prefs.score import LIKINGS, rule_text

log = logging.getLogger("sara.profile")

OPEN, FINISHED, STOPPED = "open", "done", "stopped"
SOURCE = "chat"  # VoiceCommand.source of what was said in a chat

# The opening question, and the ones used when the model isn't asked (skip, or it failed)
TOPICS = [  # (topic, question)
    ("work", "What do you do: work, study, something else?"),
    ("food", "What's your favourite food?"),
    ("diet", "Is there anything you don't eat, or are allergic to?"),
    ("drink", "Are you more of a tea person or a coffee person?"),
    ("cooking", "Do you like cooking?"),
    ("hobby", "What do you like doing in your free time?"),
    ("items", "Is there something you use every day that I should keep stocked, like a soap or shampoo you like?"),
]
QUESTIONS = [q for _, q in TOPICS]
_ASKED_WORDS = {  # a question the model wrote is about a topic when it has one of these
    "work": ("work", "study", "job", "college", "office"),
    "food": ("food", "dish", "breakfast", "lunch", "dinner", "snack"),
    "diet": ("allerg", "vegetarian", "don't eat", "avoid"),
    "drink": ("tea", "coffee", "chai", "drink"),
    "cooking": ("cook",),
    "hobby": ("hobb", "free time", "sport", "weekend"),
    "items": ("stock", "every day", "soap", "shampoo"),
}

_FILLER = {"please", "sara", "ok", "okay", "um", "hmm", "ji", "now", "this", "one", "question", "it"}
_STOP = {"stop", "enough", "bas", "that's all", "thats all", "that is all", "later", "not now", "baad mein",
         "bas karo", "no more", "done", "khatam", "that's enough", "enough for today", "let's stop", "end"}
_SKIP = {"skip", "pass", "next", "agla", "chhodo", "aage", "i don't know", "don't know", "dont know", "pata nahi",
         "no idea", "skip that", "pass karo"}
_UNDO = {"undo", "undo that", "that's wrong", "that was wrong", "galat"}


class ChatFact(BaseModel):
    topic: str
    fact: str


class ChatDiet(BaseModel):
    rule: str
    strict: bool = False


class ChatLike(BaseModel):
    name: str
    brand: Optional[str] = None
    liking: int
    note: Optional[str] = None


class Heard(BaseModel):
    is_answer: bool = True
    stop: bool = False
    facts: list[ChatFact] = []
    diet: list[ChatDiet] = []
    likes: list[ChatLike] = []
    reaction: str = ""
    next_question: Optional[str] = None
    language: Optional[str] = None


def _nullable(json_type: str) -> dict:
    return {"type": [json_type, "null"]}


SCHEMA: dict = {
    "type": "object",
    "properties": {
        "is_answer": {"type": "boolean"},
        "stop": {"type": "boolean"},
        "facts": {"type": "array", "items": {
            "type": "object", "properties": {"topic": {"type": "string"}, "fact": {"type": "string"}},
            "required": ["topic", "fact"], "additionalProperties": False}},
        "diet": {"type": "array", "items": {
            "type": "object", "properties": {"rule": {"type": "string"}, "strict": {"type": "boolean"}},
            "required": ["rule", "strict"], "additionalProperties": False}},
        "likes": {"type": "array", "items": {
            "type": "object", "properties": {"name": {"type": "string"}, "brand": _nullable("string"),
                                             "liking": {"type": "integer"}, "note": _nullable("string")},
            "required": ["name", "brand", "liking", "note"], "additionalProperties": False}},
        "reaction": {"type": "string"},
        "next_question": _nullable("string"),
        "language": _nullable("string"),
    },
    "required": ["is_answer", "stop", "facts", "diet", "likes", "reaction", "next_question", "language"],
    "additionalProperties": False,
}


def _plain(text: Optional[str]) -> str:
    words = [w for w in re.findall(r"[a-z']+", (text or "").lower()) if w not in _FILLER]
    return " ".join(words)


def _is(text: str, english: Optional[str], phrases: set[str]) -> bool:
    return _plain(text) in phrases or (bool(english) and _plain(english) in phrases)


def _list(value: Optional[str]) -> list:
    return json.loads(value or "[]")


def _touch(session: Session, chat: ProfileChat) -> None:
    chat.updated_at = utcnow()
    session.add(chat)


# ---------- starting and finding a chat ----------

def open_chat(session: Session) -> Optional[ProfileChat]:
    """The chat going on now, if any. A chat nobody answered for SARA_PROFILE_CHAT_IDLE_SECONDS
    is dropped."""
    settings = get_settings()
    chats = session.exec(select(ProfileChat).where(ProfileChat.status == OPEN)
                         .order_by(col(ProfileChat.updated_at).desc())).all()
    if not chats:
        return None
    cutoff = utcnow() - timedelta(seconds=settings.profile_chat_idle_seconds)
    newest = chats[0] if as_utc(chats[0].updated_at) >= cutoff else None
    stale = [c for c in chats if c is not newest]
    for chat in stale:
        chat.status, chat.question, chat.queued = STOPPED, None, None
        session.add(chat)
    if stale:
        session.commit()
    return newest


def chat_of(session: Session, person_id: int) -> Optional[ProfileChat]:
    """This person's open chat, if any."""
    chat = open_chat(session)
    return chat if chat is not None and chat.person_id == person_id else None


def start(session: Session, person: Person, source: str = "voice") -> ProfileChat:
    """A new chat with `person` (any other open chat ends), asking the first question."""
    for other in session.exec(select(ProfileChat).where(ProfileChat.status == OPEN)).all():
        other.status, other.question, other.queued = STOPPED, None, None
        session.add(other)
    if people.former_match(session, person) is not None:  # first: are they who she remembers?
        chat = ProfileChat(person_id=person.id, source=source, purpose=RECONNECT, question=_were_you_here(person))
    else:
        chat = ProfileChat(person_id=person.id, source=source, question=QUESTIONS[0], asked=1)
    session.add(chat)
    session.commit()
    session.refresh(chat)
    log.info("profile chat %d started for person %d", chat.id, person.id)
    return chat


def opening(chat: ProfileChat, person: Person) -> str:
    if chat.purpose != GET_TO_KNOW:
        return chat.question or ""
    keep = (" I'll keep your spoken answers here at home, to learn your voice."
            if get_settings().keep_voice_samples and chat.source == "voice" else "")
    return (f"Let's get to know you a little, {people.first_name(person)}. {chat.question} "
            f"You can say skip, or stop, any time.{keep}")


# ---------- what was noted ----------

def notes(session: Session, chat: ProfileChat) -> list[str]:
    """What this chat saved and is still saved: "plays badminton", "loves rajma chawal", "vegetarian"."""
    found = [f.fact for f in session.exec(select(PersonFact).where(PersonFact.chat_id == chat.id)
                                          .order_by(col(PersonFact.id))).all()]
    for command_id in _list(chat.command_ids):
        command = session.get(VoiceCommand, command_id)
        if command is None or command.status != DONE or command.undone_at is not None:
            continue
        changes = json.loads(command.changes or "{}")
        for pref_id in changes.get("preferences_created", []):
            pref = session.get(Preference, pref_id)
            if pref is None:
                continue
            product = session.get(Product, pref.product_id) if pref.product_id else None
            about = display_name(product) if product else (pref.brand or pref.category)
            found.append(f"{LIKINGS[pref.liking]} {about}" + (f" ({pref.note})" if pref.note else ""))
        for table, row_id in changes.get("taste_created", []):
            if table == "DietRule" and (rule := session.get(DietRule, row_id)) is not None:
                found.append(rule_text(rule))
    return list(dict.fromkeys(found))


def _end(session: Session, chat: ProfileChat, status: str) -> str:
    """End the chat; what to say: what was noted."""
    chat.status, chat.question, chat.queued, chat.pending_command_id = status, None, None, None
    _touch(session, chat)
    session.flush()
    person = session.get(Person, chat.person_id)
    name = people.first_name(person) if person else "you"
    noted = notes(session, chat)
    if not noted:
        return (f"Thanks, {name}, nice to meet you!" if status == FINISHED
                else "No problem. Say \"get to know me\" any time to carry on.")
    opener = f"Thanks, {name}!" if status == FINISHED else "Okay, let's stop here."
    return f"{opener} Here's what I noted: {'; '.join(noted)}. If anything's wrong, just tell me."


def stop(session: Session, chat: ProfileChat) -> str:
    """End the chat now (the ✗ on the screen); what was noted."""
    reply = _end(session, chat, STOPPED)
    session.commit()
    return reply


def _ask_next(session: Session, chat: ProfileChat, question: Optional[str]) -> str:
    """Ask `question` next, or end when there is none or enough was asked."""
    if question and chat.asked < get_settings().profile_chat_max_questions:
        chat.question, chat.queued = question, None
        chat.asked += 1
        _touch(session, chat)
        return question
    return _end(session, chat, FINISHED)


def _covered(session: Session, chat: ProfileChat) -> set[str]:
    """The topics this chat already has answers for."""
    topics = set(session.exec(select(PersonFact.topic).where(PersonFact.chat_id == chat.id)).all())
    for command_id in _list(chat.command_ids):
        command = session.get(VoiceCommand, command_id)
        changes = json.loads(command.changes or "{}") if command is not None else {}
        if changes.get("preferences_created"):
            topics.add("food")
        if any(table == "DietRule" for table, _ in changes.get("taste_created", [])):
            topics.add("diet")
    return topics


def _fixed_next(session: Session, chat: ProfileChat) -> Optional[str]:
    """A ready question about something not asked or answered yet (when the model isn't asked)."""
    asked = " ".join(q.lower() for q in [t["q"] for t in _list(chat.turns)] + [chat.question or ""])
    covered = _covered(session, chat) | {t for t, words in _ASKED_WORDS.items() if any(w in asked for w in words)}
    return next((q for topic, q in TOPICS if topic not in covered), None)


# ---------- after each command ----------

def follow_up(session: Session, outcome: Optional[Outcome]) -> Optional[Outcome]:
    """After any command: start a chat with someone just added (or on "get to know me"), and go
    on with a chat that was waiting for a yes or no (now given, or dropped for something else)."""
    if outcome is None or not get_settings().profile_chat:
        return outcome
    command, extra = outcome.command, []
    waiting = session.exec(select(ProfileChat).where(ProfileChat.status == OPEN,
                                                     col(ProfileChat.pending_command_id).is_not(None))).all()
    for chat in waiting:
        asked = session.get(VoiceCommand, chat.pending_command_id)
        if asked is not None and asked.status == PENDING:
            continue
        chat.pending_command_id = None
        extra.append(_ask_next(session, chat, chat.queued))
        outcome.chat_id = chat.id
    who = None
    if command.status == DONE and command.source != SOURCE:
        created = json.loads(command.changes or "{}").get("people_created", [])
        who = created[0] if len(created) == 1 else None
    who = next((d.person_id for d in outcome.done if d.kind == ActionKind.get_to_know.value and d.person_id), who)
    person = session.get(Person, who) if who is not None else None
    if person is not None:
        chat = start(session, person, source="voice" if command.source == "voice" else "screen")
        extra.append(opening(chat, person))
        outcome.chat_id = chat.id
    if not extra and person is None and not outcome.pending and not outcome.reply.rstrip().endswith("?"):
        asked = _ask_about_name(session, command)  # never on top of a question of her own
        if asked is not None:
            extra.append(opening(asked, session.get(Person, asked.person_id)))
            outcome.chat_id = asked.id
    if extra:
        outcome.reply = " ".join(p for p in [outcome.reply, *extra] if p)
        if not command.reply:  # "get to know me" (else the command keeps its own reply, for undo)
            command.reply = outcome.reply
            session.add(command)
    session.commit()
    return outcome


# ---------- an answer ----------

def _said(session: Session, chat: Optional[ProfileChat], text: str, english: Optional[str], reply: str,
          language: Optional[str], model_id: Optional[str] = None, latency_ms: Optional[int] = None) -> Outcome:
    """A chat answer that saved nothing, logged like any command."""
    command = VoiceCommand(source=SOURCE, text=text, english=english, language=language, reply=reply, status=DONE,
                           changed=False, actions="[]", person_id=chat.person_id if chat else None, model_id=model_id,
                           latency_ms=latency_ms)
    session.add(command)
    session.commit()
    session.refresh(command)
    return Outcome(reply=reply, done=[Done("chat", reply)], command=command, language=language)


def _prompt(session: Session, chat: ProfileChat, person: Person, text: str, english: Optional[str]) -> str:
    from app.context.builder import preference_lines
    turns = _list(chat.turns)[-6:]
    name = people.first_name(person)
    earlier = "\n".join(f'SARA: "{t["q"]}" {name}: "{t["a"]}"' for t in turns) or "(this was the first question)"
    known = preference_lines(session, person.id, max_chars=400)
    left = max(0, get_settings().profile_chat_max_questions - chat.asked)
    english_line = f'\nIn English: "{english}"' if english and english != text else ""
    return prompt_template("profile_chat.md").format(
        person=name, question=chat.question, answer=text, english=english_line, turns=earlier,
        known="\n".join(known) or "(nothing yet)", left=left, schema=json.dumps(SCHEMA, separators=(",", ":")))


def _actions(heard: Heard, person: Person) -> list[Action]:
    actions = [Action(kind=ActionKind.note_fact, note=f.fact, category=f.topic.lower(), person=person.name)
               for f in heard.facts[:6] if f.fact.strip()]
    for like in heard.likes[:6]:
        if like.liking not in (-2, -1, 1, 2) or not like.name.strip():
            continue
        if like.brand:
            actions.append(Action(kind=ActionKind.like, name=like.name, brand=like.brand, liking=like.liking,
                                  note=like.note, person=person.name))
        else:  # a kind of thing ("rajma chawal", "coffee"), not a product SARA knows
            actions.append(Action(kind=ActionKind.like, category=like.name, liking=like.liking, note=like.note,
                                  person=person.name))
    actions += [Action(kind=ActionKind.set_diet, name=d.rule, strict=d.strict, person=person.name)
                for d in heard.diet[:3] if d.rule.strip()]
    return actions


def answer(session: Session, registry, chat: ProfileChat, text: str, english: Optional[str] = None,
           language: Optional[str] = None, *, shops=None, force: bool = False) -> tuple[Optional[Outcome], int]:
    """Take what was said as the answer to the chat's question: save what it tells, then react and
    ask the next one. Returns (None, latency) when it wasn't an answer but something else to do
    (the chat ends, so it can be done as usual), unless `force` (typed into the chat card)."""
    settings = get_settings()
    person = session.get(Person, chat.person_id)
    if person is None or not chat.question:
        chat.status = STOPPED
        _touch(session, chat)
        session.commit()
        return None, 0
    if chat.purpose != GET_TO_KNOW:
        return _answer_about_name(session, chat, person, text, english, language, force)
    if _is(text, english, _STOP):
        return _said(session, chat, text, english, _end(session, chat, STOPPED), language), 0
    if _is(text, english, _UNDO):
        chat_id, question = chat.id, chat.question
        undone = undo_last(session)
        if session.get(ProfileChat, chat_id) is None:  # undid adding them: the chat went with them
            return _said(session, None, text, english, undone, language), 0
        _touch(session, chat)
        return _said(session, chat, text, english, f"{undone} {question}", language), 0
    turns = _list(chat.turns)
    if _is(text, english, _SKIP):
        chat.turns = json.dumps(turns + [{"q": chat.question, "a": text}])
        return _said(session, chat, text, english, _ask_next(session, chat, _fixed_next(session, chat)), language), 0

    model = settings.profile_chat_model or choices.chosen(session, choices.COMMAND_MODEL)
    try:
        heard, call = run_structured(registry.provider(model), [], _prompt(session, chat, person, text, english),
                                     SCHEMA, Heard)
    except (ProviderError, ExtractionFailedError, KeyError) as exc:
        log.warning("profile chat answer not understood: %s", exc)
        if isinstance(exc, ExtractionFailedError):
            note_call(session, "profile_chat", exc.call)
        chat.turns = json.dumps(turns + [{"q": chat.question, "a": text}])
        reply = f"Sorry, I couldn't take that in. {_ask_next(session, chat, _fixed_next(session, chat))}"
        return _said(session, chat, text, english, reply, language), 0
    note_call(session, "profile_chat", call)
    session.commit()  # a change waiting for a yes rolls back what isn't saved
    if not heard.is_answer and not force:
        log.info("profile chat %d: not an answer, ending it", chat.id)
        chat.status, chat.question, chat.queued = STOPPED, None, None
        _touch(session, chat)
        session.commit()
        return None, call.latency_ms

    question = chat.question
    language = language or heard.language
    actions = _actions(heard, person)
    now = [a for a in actions if a.kind != ActionKind.set_diet]
    ask = [a for a in actions if a.kind == ActionKind.set_diet]
    common = dict(source=SOURCE, model_id=call.model_id, latency_ms=call.latency_ms, speaker_id=person.id,
                  registry=registry, language=language, shops=shops, chat_id=chat.id)
    saved = carry_out(session, text, english, now, confirm=True, **common) if now else None
    asking = carry_out(session, text, english, ask, confirm=settings.voice_confirm, **common) if ask else None
    session.refresh(chat)
    chat.turns = json.dumps(turns + [{"q": question, "a": text}])
    chat.command_ids = json.dumps(_list(chat.command_ids) + [o.command.id for o in (saved, asking) if o])

    reaction = " ".join(heard.reaction.split())
    if asking is not None and asking.pending:  # "Note that you are vegetarian? Say yes or no."
        chat.pending_command_id, chat.question = asking.command.id, None
        left = chat.asked < settings.profile_chat_max_questions and not heard.stop
        chat.queued = heard.next_question if left else None  # none: the chat ends after the yes or no
        _touch(session, chat)
        tail = asking.reply
    elif heard.stop:
        tail = _end(session, chat, STOPPED)
    else:
        tail = _ask_next(session, chat, heard.next_question)
    reply = " ".join(p for p in (reaction, tail) if p)
    session.commit()
    outcome = asking or saved or _said(session, chat, text, english, reply, language, call.model_id,
                                       call.latency_ms)
    outcome.reply, outcome.language = reply, language
    outcome.chat_id, outcome.chat_person_id = chat.id, person.id
    return outcome, call.latency_ms


# ---------- names: "what's your last name?" and "are you the Raj Sharma who was here before?" ----------

GET_TO_KNOW, RECONNECT, LAST_NAME = "get_to_know", "reconnect", "last_name"
ASK_AGAIN_AFTER = timedelta(hours=20)  # at most about once a day
_YES = {"yes", "yeah", "yep", "yup", "haan", "ha", "han", "hanji", "haanji", "sure", "correct", "right", "exactly"}
_NO = {"no", "nope", "nah", "nahi", "nahin", "na", "never", "not"}
_ME_PHRASES = ("that's me", "thats me", "it's me", "its me", "it is me", "that was me", "same person", "main hi")
_NAME_FILLER = re.compile(r"^(?:(?:yes|yeah|okay|ok|so|well|haan|ha|ji|sara)[ ,.!]+)*(?:(?:it'?s|it is|my|mera|meri|"
                          r"last name|surname|family name|is|hai|i'?m|i am|main|naam|the)\s+)*", re.I)
_NAME_TAIL = re.compile(r"\s+(?:hai|hain|he|ji|only|bas)$", re.I)
_NAME_WORD = re.compile(r"^[^\W\d_][\w'.-]*$")


def _were_you_here(person: Person) -> str:
    return f"Wait, {person.name}? Are you the {person.name} who was here before?"


def _due(person: Person, now) -> bool:
    return person.name_asked_at is None or now - as_utc(person.name_asked_at) >= ASK_AGAIN_AFTER


def _ask_about_name(session: Session, command: VoiceCommand) -> Optional[ProfileChat]:
    """After a command from someone known: if they may be someone SARA remembers, ask that; if
    they were added without a last name, ask for it. At most about once a day, never in the middle
    of something else."""
    if command.person_id is None or command.source == SOURCE or command.status != DONE or open_chat(session):
        return None
    person = session.get(Person, command.person_id)
    now = utcnow()
    if person is None or not _due(person, now):
        return None
    if people.former_match(session, person) is not None:
        purpose, question = RECONNECT, _were_you_here(person)
    elif not person.last_name:
        purpose, question = LAST_NAME, (f"By the way, {people.first_name(person)}, sorry, I never asked your "
                                        "last name, so I don't mix you up with someone else. What is it?")
    else:
        return None
    person.name_asked_at = now
    session.add(person)
    chat = ProfileChat(person_id=person.id, source="voice" if command.source == "voice" else "screen",
                       purpose=purpose, question=question)
    session.add(chat)
    session.flush()
    log.info("asking person %d about their name (%s)", person.id, purpose)
    return chat


def _yes_no(text: str, english: Optional[str]) -> Optional[bool]:
    for said in (text, english or ""):
        low = said.lower()
        if any(p in low for p in _ME_PHRASES):
            return True
        words = re.findall(r"[a-z']+", low)
        if not words or len(words) > 8:
            continue
        if words[0] in _NO or "not me" in low:
            return False
        if words[0] in _YES:
            return True
    return None


def _last_name_in(text: str) -> Optional[str]:
    said = " ".join(text.strip().strip(".!?").split())
    said = _NAME_TAIL.sub("", _NAME_FILLER.sub("", said)).strip(" ,.!?")
    words = said.split()
    if 1 <= len(words) <= 3 and all(_NAME_WORD.match(w) for w in words):
        return people.tidy(said)
    return None


def _remembered(session: Session, person: Person) -> str:
    """One thing SARA remembers about someone who's back, for the plain reply."""
    fact = session.exec(select(PersonFact).where(PersonFact.person_id == person.id)
                        .order_by(col(PersonFact.id).desc())).first()
    return f" I remember: {fact.fact}." if fact else ""


def _name_said(session: Session, chat: ProfileChat, text: str, english: Optional[str], reply: str,
               language: Optional[str]) -> Outcome:
    outcome = _said(session, chat, text, english, reply, language)
    outcome.chat_id, outcome.chat_person_id = chat.id, chat.person_id
    return outcome


def _sounds_different(session: Session, person: Person, former) -> bool:
    """Their voice so far clearly isn't the voice of the person SARA remembers (app.voiceid).
    False when there isn't enough of either to tell."""
    from app.voiceid import match, prints
    score = match.sounds_like(prints.of(session, person.id), prints.of(session, former_id=former.id))
    return score is not None and score < get_settings().voiceid_maybe


def _answer_about_name(session: Session, chat: ProfileChat, person: Person, text: str, english: Optional[str],
                       language: Optional[str], force: bool) -> tuple[Optional[Outcome], int]:
    """The answer to "what's your last name?" or "are you the Raj Sharma who was here before?".
    Something else ends the question (asked again another day) and is done as usual."""
    now = utcnow()
    first = people.first_name(person)
    if _is(text, english, _STOP | _SKIP):
        chat.status, chat.question = STOPPED, None
        _touch(session, chat)
        return _name_said(session, chat, text, english, "No problem.", language), 0
    if chat.purpose == RECONNECT:
        yes = _yes_no(text, english)
        former = people.former_match(session, person)
        if yes is None or former is None:
            return _not_about_name(session, chat, text, english, language, force)
        if yes and _sounds_different(session, person, former):
            person.former_answered_at = now  # "yes", but not their voice: a fresh start
            session.add(person)
            chat.status, chat.question = FINISHED, None
            reply = f"Hmm, you don't sound like the {first} I knew. Nice to meet you, {first}!"
            log.info("person %d said they were former %d, but the voice is different", person.id, former.id)
        elif yes:
            people.reconnect(session, person, former, now)
            chat.status, chat.question = FINISHED, None
            reply = f"I knew it! Welcome back, {first}.{_remembered(session, person)}"
            log.info("person %d is someone SARA remembered (former %d)", person.id, former.id)
        else:
            person.former_answered_at = now
            session.add(person)
            reply = f"Oh, sorry, my mistake! Nice to meet you, {first}."
            if get_settings().profile_chat:  # a fresh start: get to know them
                chat.purpose, chat.question, chat.asked = GET_TO_KNOW, QUESTIONS[0], 1
                reply += f" Let's get to know you a little. {chat.question}"
            else:
                chat.status, chat.question = FINISHED, None
        _touch(session, chat)
        session.commit()
        return _name_said(session, chat, text, english, reply, language), 0
    last = _last_name_in(text) or (_last_name_in(english) if english else None)
    if last is None:
        return _not_about_name(session, chat, text, english, language, force)
    full = people.full_name(first, last)
    if people.named(session, full, but=person.id):
        chat.status, chat.question = STOPPED, None
        _touch(session, chat)
        session.commit()
        return _name_said(session, chat, text, english, f"Hmm, there's already a {full} here. I'll ask you again "
                     "another time.", language), 0
    people.set_name(person, first, last)
    session.add(person)
    session.flush()
    reply = f"{person.name}, got it. Thanks!"
    if people.former_match(session, person) is not None:  # the full name is someone she remembers
        chat.purpose, chat.question = RECONNECT, _were_you_here(person)
        reply = f"{person.name}, got it. {chat.question}"
    else:
        chat.status, chat.question = FINISHED, None
    _touch(session, chat)
    session.commit()
    return _name_said(session, chat, text, english, reply, language), 0


def _not_about_name(session: Session, chat: ProfileChat, text: str, english: Optional[str],
                    language: Optional[str], force: bool) -> tuple[Optional[Outcome], int]:
    if force:  # typed into the chat card: ask again
        _touch(session, chat)
        session.commit()
        again = ("Just yes or no: " if chat.purpose == RECONNECT else "Sorry, just your last name: ") + (chat.question or "")
        return _said(session, chat, text, english, again, language), 0
    chat.status, chat.question = STOPPED, None
    _touch(session, chat)
    session.commit()
    return None, 0


# ---------- voice samples ----------

_EXTENSIONS = {"audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav", "audio/webm": ".webm",
               "audio/ogg": ".ogg", "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/flac": ".flac"}


def keep_sample(session: Session, person_id: int, chat_id: Optional[int], audio: bytes,
                content_type: Optional[str], seconds: Optional[float]) -> Optional[VoiceSample]:
    """Keep a spoken chat answer as `person_id`'s voice, up to SARA_VOICE_SAMPLES_MAX each. The
    folder is readable by SARA only."""
    settings = get_settings()
    if not settings.keep_voice_samples or not audio:
        return None
    have = len(session.exec(select(VoiceSample.id).where(VoiceSample.person_id == person_id)).all())
    if have >= settings.voice_samples_max:
        return None
    root = settings.voice_samples_dir
    folder = root / str(person_id)
    ext = _EXTENSIONS.get((content_type or "").split(";")[0].strip().lower(), ".bin")
    name = f"{utcnow():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}{ext}"
    target = folder / name
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for path in (root, folder):
            os.chmod(path, 0o700)
        target.write_bytes(audio)
        os.chmod(target, 0o600)
    except OSError as exc:  # a recording SARA can't keep must never cost the reply
        log.warning("couldn't keep a voice sample in %s: %s", root, exc)
        with contextlib.suppress(OSError):
            target.unlink(missing_ok=True)
        return None
    sample = VoiceSample(person_id=person_id, path=f"voice-samples/{person_id}/{name}", seconds=seconds,
                         chat_id=chat_id)
    session.add(sample)
    session.commit()
    session.refresh(sample)
    return sample


def delete_samples(session: Session, person_id: int) -> int:
    """Delete someone's kept recordings, files too. Not committed."""
    data_dir = get_settings().data_dir
    samples = session.exec(select(VoiceSample).where(VoiceSample.person_id == person_id)).all()
    ids = [s.id for s in samples]
    for print_ in session.exec(select(Voiceprint).where(col(Voiceprint.voice_sample_id).in_(ids))).all() if ids else []:
        session.delete(print_)  # the voiceprints made from them go with them
    session.flush()
    for sample in samples:
        try:
            (data_dir / sample.path).unlink(missing_ok=True)
        except OSError as exc:
            log.warning("couldn't delete voice sample %s: %s", sample.path, exc)
        session.delete(sample)
    return len(samples)


def forget_chats(session: Session, person_id: int) -> None:
    """Delete someone's chats, what they noted and their recordings (when they are deleted). Not committed."""
    delete_samples(session, person_id)
    for fact in session.exec(select(PersonFact).where(PersonFact.person_id == person_id)).all():
        session.delete(fact)
    session.flush()
    for chat in session.exec(select(ProfileChat).where(ProfileChat.person_id == person_id)).all():
        session.delete(chat)
    session.flush()
