"""SARA says it her way: one model call turns the plain reply ("Added 2 L of Milk.") into hers,
for the person she's talking to, and tells how they came across, so her bond with them and her
mood move (app.persona.bond).

The plain reply is always correct; hers is used only when it keeps every number and name, still
asks when the plain one asks, and isn't too long. A failing, slow or resting model gives the plain
reply, so a command never fails because of her personality.
"""

import json
import logging
import random
import re
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Optional

from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app import choices
from app.ai.base import ProviderError
from app.ai.extract import ExtractionFailedError, prompt_template, run_structured
from app.ai.usage import note_call
from app.config import get_settings
from app.db.models import Person, PersonFact, VoiceCommand
from app import people
from app.persona import bond as bonds

log = logging.getLogger("sara.persona")

TAGS = ("caring", "thankful", "nerdy", "playful", "flirty", "rude", "insulting", "apologetic", "sad", "stressed",
        "tired", "neutral")
LONG_PLAIN_WORDS = 35  # a longer plain reply (a list) is kept word for word; she only adds a line
MAX_WORDS = 30  # spoken aloud: short; the guard allows 10 more
TALK_WORDS = 60  # chat and answers to questions; a fuller answer goes on the screen (`more`)
TALK_HISTORY = 5  # exchanges she sees when it is a conversation
FACT_CHANCE = 0.08  # an everyday reply: how often she may bring up one thing she knows about them
TALK_FACT_CHANCE = 0.2  # chat and greetings: a little more often
RECENT_REPLIES = 10  # something named in her last replies to them isn't brought up again on its own
# words that don't make a topic ("likes playing poker" is about poker)
_COMMON = {"likes", "like", "loves", "love", "enjoys", "playing", "plays", "play", "really", "very", "their",
           "they", "them", "with", "from", "about", "have", "has", "every", "favourite", "favorite", "wants",
           "prefers", "hates", "doesn't", "does", "works", "lives", "when", "what", "this", "that", "into",
           "some", "most", "also", "often", "usually", "always", "never", "good", "well", "much", "more",
           "lot", "lots", "friends", "time", "weekends", "evenings", "sara", "home", "night", "nights", "whole",
           "spend", "spends", "tonight", "today", "tomorrow", "morning", "evening", "week", "weekend", "games",
           "three", "four", "five", "during", "days"}
# they ask what she knows about them: then she may use all of it
_ABOUT_ME = re.compile(r"\babout me\b|\bmy (hobb|interest|like|favou?rite)|\bdo i (like|love|enjoy)|"
                       r"\bwhat (do )?i (like|love|enjoy)|\bmere (baare|hobb|shauk)", re.I)
SUMMARY_MORE_SECONDS = 4  # the day is a longer answer: waited for a little longer
SPEAK_UP_SECONDS = 15  # said on her own (GET /announcements): nobody is waiting on it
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
    more: Optional[str] = None  # a fuller answer for the screen (a recipe's steps), not spoken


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
        "more": _TEXT_OR_NULL,
    },
    "required": ["reply", "spoken", "read", "bond", "mood", "mood_strength", "style", "stance", "remember",
                 "more"],
    "additionalProperties": False,
}


def _words(text: str) -> int:
    return len(text.split())


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _history(session: Session, person_id: Optional[int], skip: Optional[int], count: int,
             hide: frozenset = frozenset()) -> str:
    """Their last exchanges with her. Exchanges about a topic she is to leave alone now (`hide`,
    from _facts) are left out, whoever raised it then: else she keeps the running joke going."""
    query = select(VoiceCommand).where(VoiceCommand.person_id == person_id if person_id is not None
                                       else col(VoiceCommand.person_id).is_(None))
    if skip is not None:
        query = query.where(VoiceCommand.id != skip)
    rows = list(session.exec(query.order_by(col(VoiceCommand.id).desc()).limit(count)).all())
    lines = [f'They: "{r.text}" / You: "{r.reply}"' for r in reversed(rows)
             if r.reply and not (hide and _topics(f"{r.text} {r.reply}") & hide)]
    return "\n".join(lines) or "(nothing yet)"


def _topics(text: str) -> set[str]:
    """The words that make a topic, plurals as one ("cards" is "card")."""
    words = {w for w in re.findall(r"[a-z']+", (text or "").lower()) if len(w) > 3 and w not in _COMMON}
    return {w[:-1] if w.endswith("s") and len(w) > 4 else w for w in words}


def _facts(session: Session, person_id: Optional[int], said: str = "", talk: Optional[str] = None,
           rng=None) -> tuple[str, frozenset]:
    """What she may bring up about them now. All of it when they ask about themselves, or what
    touches the topic they raised; otherwise, now and then (FACT_CHANCE), one thing she hasn't
    named in her last replies to them, and most of the time nothing, with what she has talked
    about lately named, to be left alone (no poker in every reply). Shown the facts as
    "background", the model still brought them up."""
    if person_id is None:
        return "nothing", frozenset()
    rows = session.exec(select(PersonFact).where(PersonFact.person_id == person_id)
                        .order_by(col(PersonFact.id).desc()).limit(6)).all()
    if not rows:
        return "nothing yet", frozenset()
    if _ABOUT_ME.search(said or ""):
        return "; ".join(r.fact for r in rows) + " (they asked about themselves: answer from this)", frozenset()
    asked = [r.fact for r in rows if _topics(r.fact) & _topics(said)]
    if asked:
        return "; ".join(asked) + " (they brought this up: use it if it helps)", frozenset()
    replies = session.exec(select(VoiceCommand.reply).where(VoiceCommand.person_id == person_id)
                           .order_by(col(VoiceCommand.id).desc()).limit(RECENT_REPLIES)).all()
    used = _topics(" ".join(r or "" for r in replies))
    stale = [r.fact for r in rows if _topics(r.fact) & used]
    fresh = [r.fact for r in rows if r.fact not in stale]
    chance = TALK_FACT_CHANCE if talk in ("chat", "greeting") else FACT_CHANCE
    rng = rng or random
    hide = frozenset().union(*(_topics(f) for f in stale)) if stale else frozenset()
    if fresh and rng.random() < chance:
        return f"{rng.choice(fresh)} (you may bring this up once, only if it fits naturally)", hide
    # what she's to leave alone isn't named: naming it put it in front of her again
    note = "nothing to bring up this time"
    if stale:
        note += ("; leave their hobbies and habits alone, and drop any joke you've made about them lately, "
                 "unless they bring it up")
    return note, hide


# Told once, when someone who deleted their profile turns out to be back (app.people.reconnect).
BACK = ("\nThey deleted their profile before and have just come back: you remember them. Say so, "
        "and bring up something you know about them (or how they treated you).")

# Talk (app.commands.act Done.talk): nothing for the home system to do, so she answers as herself.
# Each replaces the plain reply in the prompt; {plain} and {facts} are filled in.
TALK = {
    "greeting": "(they greeted you; nothing for the home system to do) Greet them back as yourself, by name "
                "if you know it, with a touch of your mood or something from earlier.",
    "chat": "(they are just talking to you; nothing for the home system to do) Talk back like a friend: react, "
            "say what you think, and ask them something back if it fits.",
    "question": "(they asked you something; nothing for the home system to do) Answer it correctly and "
                "directly from what you know, in your own way. If you aren't sure, say so. You can't check live "
                "news, scores or prices: say that instead of guessing.",
    "cant_do": "(they asked for something you can't do: \"{plain}\") Say why, lightly and your way. Never "
               "claim you did anything.",
    "unclear": "(you didn't catch all of it: \"{plain}\") Ask them again in your own words, lightly; "
               "still ask what's missing.",
    "look_up": "(they asked about something real; what you found: \"{facts}\") Answer from this only, in your "
               "own words. Don't add facts that aren't in it.",
    "meal": "(about cooking, from the home system: \"{plain}\"; for the screen: \"{facts}\") Say it your way, "
            "like a friend who cooks: from this only, the main point first, no list. Never say something is at "
            "home, or missing, unless it says so; keep the dish names.",
    "summary": "(their day, from the home system: \"{facts}\") Tell them their day from this only, like a "
               "friend would: what matters today first, skip what doesn't, no list. Don't add facts that "
               "aren't in it.",
    "reminder": "(a reminder you were asked to give, due now: \"{plain}\") Remind them your way, by name, "
                "short; keep what it is about.",
    "nudge": "(an important reminder you gave a while ago, not done yet: \"{plain}\") Ask them again whether "
             "it's done, your way, by name, short; keep what it is about.",
    "morning": "(their first words to you this morning; their day, from the home system: \"{facts}\") Greet "
               "them back as yourself, then tell their day from this only, like a friend would: what matters "
               "today first, skip what doesn't, no list. Don't add facts that aren't in it.",
}
# Said on her own, nobody having spoken (app.planner: GET /announcements)
SPEAKING_UP = {"summary": "(nobody spoke: it's their morning, and you're telling them their day on your own)",
               "household": "(nobody spoke: you're telling the whole household the day on your own; nothing "
                            "personal about anyone)",
               "reminder": "(nobody spoke: you're speaking up on your own to remind them)",
               "nudge": "(nobody spoke: you're speaking up on your own to ask again)"}
LOOKED_UP_NOTHING = ("(they asked about something real, but looking it up found nothing: \"{plain}\") Say so; "
                     "add what you know only if you are sure of it.")


def _reply_language(language: Optional[str]) -> str:
    """The language rule for her reply: English answers English, Hindi and Hinglish get Hinglish."""
    spoken = (language or "").strip().lower().replace("_", "-").split("-")[0]
    if spoken == "en":
        return "in English, because they spoke English just now (whatever was spoken earlier)"
    if spoken == "hi":
        return "in Hinglish (Hindi in Latin letters), because they spoke Hindi or Hinglish just now"
    return "in English or Hinglish"


def build_prompt(session: Session, *, person: Optional[Person], bond, mood: tuple[str, float], said: str,
                 tone: Optional[str], plain: str, asks: bool, plays_along: bool, spoken_in: Optional[str],
                 command_id: Optional[int] = None, talk: Optional[str] = None, facts: Optional[str] = None,
                 now: Optional[datetime] = None, language: Optional[str] = None, rng=None) -> str:
    """`language`: what they spoke just now (en, hi, hi-en...); her reply follows it, not the
    language of earlier talk."""
    long = _words(plain) > LONG_PLAIN_WORDS
    rules = []
    if talk in TALK or talk == "look_up":
        mode = TALK[talk] if facts or talk != "look_up" else LOOKED_UP_NOTHING
        plain = mode.replace("{plain}", plain).replace("{facts}", facts or "")
        rules.append(f"At most about {TALK_WORDS} words.")
    elif talk == "weather":
        rules.append(f"At most about {TALK_WORDS} words; say the weather like a friend would.")
    elif long:
        rules.append("The plain reply is long: keep it word for word, and only add a short line of yours "
                     "before or after it.")
    else:
        rules.append(f"At most about {MAX_WORDS} words.")
    if asks:
        rules.append("It asks a question: yours must still ask it, ending with a question mark, and say "
                     "they can answer yes or no if the plain one does.")
    away = bonds.away_days(bond)
    facts_line, hide = _facts(session, person.id if person else None, said, talk, rng)
    values = {
        "flirt": "play along, in your own way" if plays_along else "dodge it playfully (a joke, a tease, a change of subject)",
        "mood": bonds.mood_words(*mood),
        "heat": bonds.heat(bond),
        "person": people.first_name(person) if person else "someone, you don't know who",
        "bond": bonds.describe(bond),
        "stance": bond.stance or "not decided yet",
        "style": bond.style or "not known yet",
        "facts": facts_line,
        "away": (BACK if bond.returned_at else f"\nThey haven't talked to you for {away} days." if away else ""),
        "history": _history(session, person.id if person else None, command_id,
                            max(get_settings().personality_history, TALK_HISTORY) if talk
                            else get_settings().personality_history, hide),
        "said": said,
        "tone": f" (their voice sounded {tone})" if tone and tone != "unclear" else "",
        "plain": plain,
        "language": _reply_language(language),
        "rules": " ".join(rules),
        "now": f"{(now or _now()).strftime('%A %d %B %Y, %I:%M %p')} at home in "
               f"{_home(session)}",
        "more": ("a fuller answer for the screen when one would help (the steps of a recipe, a list, an "
                 "explanation), plain text, at most 120 words; otherwise null." if talk in ("question", "look_up")
                 else "null."),
        "spoken": (f"your reply in {spoken_in}, as it should be said aloud (the same meaning, natural "
                   f"{spoken_in}, in its usual script)." if spoken_in else "null."),
        "stance_rule": ("in a sentence or two, how you want to be with this person from now on, from "
                        "everything so far: your tone with them (how warm, teasing or sharp), never topics, "
                        "hobbies or jokes to keep bringing up (at most 300 characters)." if bonds.wants_stance(bond) else "null."),
        "schema": json.dumps(SCHEMA, separators=(",", ":")),
    }
    prompt = prompt_template("persona.md")
    for key, value in values.items():
        prompt = prompt.replace("{" + key + "}", str(value))
    return prompt


NUMBER_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                "eleven", "twelve")  # "two litres" keeps the 2


def _now() -> datetime:
    from app.planner import reminders  # the planner's clock: the same "now" as the reminders
    return reminders.now()


_CLOCK = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\b", re.I)


def _changed_a_time(plain: str, reply: str) -> bool:
    """Her words turn a time round: "9 am" in the plain reply, "9 pm" in hers."""
    said = {(int(h), int(m or 0)): ap.lower() for h, m, ap in _CLOCK.findall(plain)}
    return any(said.get((int(h), int(m or 0)), ap.lower()) != ap.lower() for h, m, ap in _CLOCK.findall(reply))


def keeps_facts(plain: str, reply: str, names: list[str], asks: bool, talk: Optional[str] = None) -> Optional[str]:
    """Why her reply can't be used, or None when it keeps what matters."""
    if not reply.strip():
        return "empty"
    if _changed_a_time(plain, reply):
        return "changed a time"
    if talk in TALK:  # talk: nothing to keep, only keep it short and keep asking when it asked
        if asks and "?" not in reply:
            return "no longer asks"
        return "too long" if _words(reply) > TALK_WORDS + 10 else None
    if talk == "weather":
        names, limit = [], TALK_WORDS
    else:
        limit = MAX_WORDS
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
    elif _words(reply) > limit + 10:
        return "too long"
    return None


def _names(session: Session, outcome) -> list[str]:
    names = [d.product for d in outcome.done if getattr(d, "product", None)]
    names += [people.first_name(p) for p in session.exec(select(Person)).all()]  # "Raj" keeps "Raj Sharma"
    return names


def _home(session: Session) -> str:
    from app.lookup.weather import home_place
    return home_place(session)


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
        known = [f.fact for f in session.exec(select(PersonFact).where(PersonFact.person_id == person.id))]
        # nothing she knows already, in other words ("plays poker" when "likes poker" is kept)
        if fact.lower() not in {k.lower() for k in known} and not any(_topics(fact) & _topics(k) for k in known):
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
    talk, facts = getattr(outcome, "talk", None), getattr(outcome, "facts", None)
    # her fallback lines ("ask me again?") don't make talk a question she must keep asking
    asks = bool(outcome.pending or (plain.rstrip().endswith("?") and talk in (None, "unclear", "weather")))
    prompt = build_prompt(session, person=person, bond=bond, mood=mood, said=said, tone=tone, plain=plain,
                          asks=asks, plays_along=bonds.plays_along(bond, mood[0], rng), spoken_in=spoken_in,
                          command_id=outcome.command.id, talk=talk, facts=facts,
                          language=getattr(outcome, "language", None), rng=rng)
    timeout = settings.personality_talk_timeout if talk else settings.personality_timeout
    if talk in ("summary", "morning"):
        timeout += SUMMARY_MORE_SECONDS
    model = settings.personality_model or choices.chosen(session, choices.COMMAND_MODEL)
    try:
        provider = registry.provider(model)
        answer, call = _pool.submit(run_structured, provider, [], prompt, SCHEMA, Said).result(
            timeout=timeout)
    except FutureTimeout:
        log.warning("persona: no answer within %.0f s; the plain reply", timeout)
        session.commit()
        return outcome
    except (ProviderError, ExtractionFailedError, KeyError, ValueError) as exc:
        log.warning("persona: %s; the plain reply", exc)
        session.commit()
        return outcome
    note_call(session, "persona", call)
    _keep(session, person, bond, answer)
    problem = keeps_facts(_first_names(session, plain), answer.reply, _names(session, outcome), asks, talk)
    if problem:
        log.info("persona: her reply %s; the plain reply", problem)
    else:
        outcome.reply = answer.reply.strip()
        outcome.command.reply = outcome.reply
        bond.returned_at = None  # "you're back" is said once, in a reply of hers that was used
        if spoken_in and answer.spoken and answer.spoken.strip():
            outcome.spoken = answer.spoken.strip()
        if talk in ("question", "look_up") and answer.more and answer.more.strip():
            outcome.details = answer.more.strip()
    session.commit()
    log.info("persona model=%s read=%s mood=%s latency_ms=%d used=%s", call.model_id, answer.read,
             answer.mood, call.latency_ms, problem is None)
    return outcome


def _kept_the_point(plain: str, reply: str) -> bool:
    """A reminder in her words still says what it is about: one of its words is in it."""
    words = {w for w in re.findall(r"[a-z]+", plain.lower()) if len(w) > 3
             and w not in ("reminder", "asking", "again", "done", "everyone")}
    return not words or any(w in reply.lower() for w in words)


def speak_up(session: Session, registry, plain: str, person: Optional[Person], mode: str,
             facts: Optional[str] = None) -> str:
    """Her words for something she says on her own (a reminder, the morning summary), or the plain
    ones when anything fails. Nobody spoke, so her bond with them doesn't change."""
    settings = get_settings()
    if not settings.personality or not plain.strip():
        return plain
    bond = bonds.bond_of(session, person.id if person else None)
    mood = bonds.mood_of(session)
    talk = "summary" if mode == "household" else mode
    prompt = build_prompt(session, person=person, bond=bond, mood=mood, said=SPEAKING_UP[mode], tone=None,
                          plain=plain, asks=False, plays_along=False, spoken_in=None, talk=talk, facts=facts)
    model = settings.personality_model or choices.chosen(session, choices.COMMAND_MODEL)
    try:
        provider = registry.provider(model)
        answer, call = _pool.submit(run_structured, provider, [], prompt, SCHEMA, Said).result(
            timeout=SPEAK_UP_SECONDS)
    except FutureTimeout:
        log.warning("persona: no %s within %.0f s; the plain words", mode, SPEAK_UP_SECONDS)
        return plain
    except (ProviderError, ExtractionFailedError, KeyError, ValueError) as exc:
        log.warning("persona: %s; the plain words", exc)
        return plain
    note_call(session, "persona", call)
    session.commit()
    problem = keeps_facts(plain, answer.reply, [], False, talk)
    if problem is None and mode in ("reminder", "nudge") and not _kept_the_point(plain, answer.reply):
        problem = "dropped what it is about"
    log.info("persona %s model=%s latency_ms=%d used=%s", mode, call.model_id, call.latency_ms, problem is None)
    return plain if problem else answer.reply.strip()
