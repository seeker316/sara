"""SARA says it her way: one model call turns the plain reply ("Added 2 L of Milk.") into hers,
for the person she's talking to, and tells how they came across, so her bond with them and her
mood move (app.persona.bond).

The plain reply is always correct; hers is used only when it keeps every number and name, still
asks when the plain one asks, and isn't too long. A failing, slow or resting model gives the plain
reply, so a command never fails because of her personality.
"""

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Optional

from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app import choices
from app.ai.base import ProviderError
from app.ai.extract import ExtractionFailedError, prompt_template, run_structured
from app.ai.usage import note_call
from app.commands.act import CANT_DO
from app.config import get_settings
from app.db.models import Person, PersonFact, VoiceCommand
from app import people
from app.persona import bond as bonds

log = logging.getLogger("sara.persona")

TAGS = ("caring", "thankful", "nerdy", "playful", "flirty", "rude", "insulting", "apologetic", "sad", "stressed",
        "tired", "neutral")
LONG_PLAIN_WORDS = 35  # a longer plain reply (a list) is kept word for word; she only adds a line
MAX_WORDS = 30  # spoken aloud: short; the guard allows 10 more
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="persona")


class Steps(BaseModel):
    warmth: float = 0
    trust: float = 0
    play: float = 0
    flirt: float = 0
    annoyed: float = 0


class Said(BaseModel):
    reply: str
    spoken: Optional[str] = None
    read: list[str] = Field(default_factory=list)
    bond: Steps = Field(default_factory=Steps)
    mood: Optional[str] = None
    mood_strength: Optional[float] = None
    style: Optional[str] = None
    stance: Optional[str] = None
    remember: Optional[str] = None


_NUMBER = {"type": "number"}
_TEXT_OR_NULL = {"type": ["string", "null"]}
SCHEMA: dict = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "spoken": _TEXT_OR_NULL,
        "read": {"type": "array", "items": {"type": "string", "enum": list(TAGS)}},
        "bond": {"type": "object", "properties": {k: _NUMBER for k in bonds.NUMBERS},
                 "required": list(bonds.NUMBERS), "additionalProperties": False},
        "mood": {"type": "string", "enum": list(bonds.MOODS)},
        "mood_strength": _NUMBER,
        "style": _TEXT_OR_NULL,
        "stance": _TEXT_OR_NULL,
        "remember": _TEXT_OR_NULL,
    },
    "required": ["reply", "spoken", "read", "bond", "mood", "mood_strength", "style", "stance", "remember"],
    "additionalProperties": False,
}


def _words(text: str) -> int:
    return len(text.split())


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _history(session: Session, person_id: Optional[int], skip: Optional[int], count: int) -> str:
    query = select(VoiceCommand).where(VoiceCommand.person_id == person_id if person_id is not None
                                       else col(VoiceCommand.person_id).is_(None))
    if skip is not None:
        query = query.where(VoiceCommand.id != skip)
    rows = list(session.exec(query.order_by(col(VoiceCommand.id).desc()).limit(count)).all())
    lines = [f'They: "{r.text}" / You: "{r.reply}"' for r in reversed(rows) if r.reply]
    return "\n".join(lines) or "(nothing yet)"


def _facts(session: Session, person_id: Optional[int]) -> str:
    if person_id is None:
        return "nothing"
    rows = session.exec(select(PersonFact).where(PersonFact.person_id == person_id)
                        .order_by(col(PersonFact.id).desc()).limit(6)).all()
    return "; ".join(r.fact for r in rows) or "nothing yet"


# Told once, when someone who deleted their profile turns out to be back (app.people.reconnect).
BACK = ("\nThey deleted their profile before and have just come back: you remember them. Say so, "
        "and bring up something you know about them (or how they treated you).")

# Small talk (or something the home system can't do): she answers as herself, nothing to keep.
JUST_TALK = ("(nothing for the home system to do: they are just talking to you, or asked for something "
             "you can't do yet. Answer them as yourself. If they asked you to do something, say lightly "
             "that you can't do that yet. Never claim you did anything.)")


def build_prompt(session: Session, *, person: Optional[Person], bond, mood: tuple[str, float], said: str,
                 tone: Optional[str], plain: str, asks: bool, plays_along: bool, spoken_in: Optional[str],
                 command_id: Optional[int] = None) -> str:
    long = _words(plain) > LONG_PLAIN_WORDS
    rules = []
    if plain == CANT_DO:
        plain = JUST_TALK
        rules.append(f"At most about {MAX_WORDS} words.")
    elif long:
        rules.append("The plain reply is long: keep it word for word, and only add a short line of yours "
                     "before or after it.")
    else:
        rules.append(f"At most about {MAX_WORDS} words.")
    if asks:
        rules.append("It asks a question: yours must still ask it, ending with a question mark, and say "
                     "they can answer yes or no if the plain one does.")
    away = bonds.away_days(bond)
    values = {
        "flirt": "play along, in your own way" if plays_along else "dodge it playfully (a joke, a tease, a change of subject)",
        "mood": bonds.mood_words(*mood),
        "heat": bonds.heat(bond),
        "person": people.first_name(person) if person else "someone, you don't know who",
        "bond": bonds.describe(bond),
        "stance": bond.stance or "not decided yet",
        "style": bond.style or "not known yet",
        "facts": _facts(session, person.id if person else None),
        "away": (BACK if bond.returned_at else f"\nThey haven't talked to you for {away} days." if away else ""),
        "history": _history(session, person.id if person else None, command_id, get_settings().personality_history),
        "said": said,
        "tone": f" (their voice sounded {tone})" if tone and tone != "unclear" else "",
        "plain": plain,
        "rules": " ".join(rules),
        "spoken": (f"your reply in {spoken_in}, as it should be said aloud (the same meaning, natural "
                   f"{spoken_in}, in its usual script)." if spoken_in else "null."),
        "stance_rule": ("in a sentence or two, how you want to be with this person from now on, from "
                        "everything so far (at most 300 characters)." if bonds.wants_stance(bond) else "null."),
        "schema": json.dumps(SCHEMA, separators=(",", ":")),
    }
    prompt = prompt_template("persona.md")
    for key, value in values.items():
        prompt = prompt.replace("{" + key + "}", str(value))
    return prompt


NUMBER_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                "eleven", "twelve")  # "two litres" keeps the 2


def keeps_facts(plain: str, reply: str, names: list[str], asks: bool) -> Optional[str]:
    """Why her reply can't be used, or None when it keeps what matters."""
    if not reply.strip():
        return "empty"
    if plain == CANT_DO:  # small talk: nothing to keep, only keep it short
        return "too long" if _words(reply) > MAX_WORDS + 10 else None
    low = reply.lower()
    for number in re.findall(r"\d+(?:[.,]\d+)?", plain):
        word = NUMBER_WORDS[int(number)] if number.isdigit() and int(number) < len(NUMBER_WORDS) else None
        if number not in reply and not (word and re.search(rf"\b{word}\b", low)):
            return f"dropped {number}"
    for name in names:
        if name and name.lower() in plain.lower() and name.lower() not in low:
            return f"dropped {name}"
    if asks:
        if "?" not in reply:
            return "no longer asks"
        if re.search(r"\byes\b|\bno\b", plain, re.I) and not re.search(r"\byes\b|\bno\b|\bhaan\b|\bnahi\b", low):
            return "doesn't say yes or no"
    if _words(plain) > LONG_PLAIN_WORDS:
        if _norm(plain) not in _norm(reply):
            return "changed a long reply"
        if _words(reply) > _words(plain) + 25:
            return "too long"
    elif _words(reply) > MAX_WORDS + 10:
        return "too long"
    return None


def _names(session: Session, outcome) -> list[str]:
    names = [d.product for d in outcome.done if getattr(d, "product", None)]
    names += [people.first_name(p) for p in session.exec(select(Person)).all()]  # "Raj" keeps "Raj Sharma"
    return names


def _first_names(session: Session, text: str) -> str:
    """The plain reply with full names as first names, for checking hers ("Raj" is enough)."""
    for person in session.exec(select(Person)).all():
        if person.last_name:
            text = re.sub(re.escape(person.name), people.first_name(person), text, flags=re.I)
    return text


def _keep(session: Session, person: Optional[Person], bond, said: Said) -> None:
    """What the exchange did to her: the bond, her mood, her note on them, a new fact."""
    big = bonds.change(bond, said.bond.model_dump())
    if said.style and said.style.strip():
        bond.style = said.style.strip()[:120]
    if bonds.wants_stance(bond) or big:
        bonds.set_stance(bond, said.stance)
    bonds.set_mood(session, said.mood, said.mood_strength)
    if person is not None and said.remember and said.remember.strip():
        fact = said.remember.strip()[:200]
        known = {f.fact.lower() for f in session.exec(select(PersonFact).where(PersonFact.person_id == person.id))}
        if fact.lower() not in known:
            session.add(PersonFact(person_id=person.id, topic="other", fact=fact, source="sara"))


def say_it_her_way(session: Session, registry, outcome, said: str, person: Optional[Person] = None,
                   tone: Optional[str] = None, spoken_in: Optional[str] = None, rng=None):
    """Put her reply in `outcome.reply` (and the command's), and `outcome.spoken` when she said it
    in `spoken_in` (a language name) too. The plain reply stays when anything goes wrong."""
    settings = get_settings()
    plain = outcome.reply if outcome else ""
    if not settings.personality or not plain.strip():
        return outcome
    bond = bonds.bond_of(session, person.id if person else None)
    bonds.fade(bond)
    mood = bonds.mood_of(session)
    asks = bool(outcome.pending or plain.rstrip().endswith("?"))
    prompt = build_prompt(session, person=person, bond=bond, mood=mood, said=said, tone=tone, plain=plain,
                          asks=asks, plays_along=bonds.plays_along(bond, mood[0], rng), spoken_in=spoken_in,
                          command_id=outcome.command.id)
    model = settings.personality_model or choices.chosen(session, choices.COMMAND_MODEL)
    try:
        provider = registry.provider(model)
        answer, call = _pool.submit(run_structured, provider, [], prompt, SCHEMA, Said).result(
            timeout=settings.personality_timeout)
    except FutureTimeout:
        log.warning("persona: no answer within %.0f s; the plain reply", settings.personality_timeout)
        session.commit()
        return outcome
    except (ProviderError, ExtractionFailedError, KeyError, ValueError) as exc:
        log.warning("persona: %s; the plain reply", exc)
        session.commit()
        return outcome
    note_call(session, "persona", call)
    _keep(session, person, bond, answer)
    problem = keeps_facts(_first_names(session, plain), answer.reply, _names(session, outcome), asks)
    if problem:
        log.info("persona: her reply %s; the plain reply", problem)
    else:
        outcome.reply = answer.reply.strip()
        outcome.command.reply = outcome.reply
        bond.returned_at = None  # "you're back" is said once, in a reply of hers that was used
        if spoken_in and answer.spoken and answer.spoken.strip():
            outcome.spoken = answer.spoken.strip()
    session.commit()
    log.info("persona model=%s read=%s mood=%s latency_ms=%d used=%s", call.model_id, answer.read,
             answer.mood, call.latency_ms, problem is None)
    return outcome
