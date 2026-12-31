"""When SARA isn't sure whose voice it was and it matters ("remind me", "my soap", "what's my
day?"), she asks: "Sorry, I couldn't quite tell who that was. Prateek or Raj?". The command keeps
what is waiting (`VoiceCommand.asked_who`); the answer, a name, a button or a voice she is sure
of, has it done as them (app.api.voice)."""

import json
import re
from datetime import timedelta
from typing import Optional

from sqlmodel import Session, col, select

from app import people
from app.commands.act import DONE, Outcome, yes_or_no
from app.commands.understand import Action, ActionKind
from app.config import get_settings
from app.db.models import Person, VoiceCommand, utcnow
from app.voiceid.match import VoiceMatch


def _names(persons: list[Person]) -> str:
    names = [people.first_name(p) for p in persons]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def question(persons: list[Person]) -> str:
    if len(persons) == 1:
        return f"Sorry, I couldn't quite tell who that was. Was that you, {people.first_name(persons[0])}?"
    if not persons:
        return "Sorry, who is it then? Say your name."
    return f"Sorry, I couldn't quite tell who that was. {_names(persons)}?"


def _morning_for(persons: list[Person]) -> bool:
    from app.planner import summary
    return any(summary.morning_due(p) for p in persons)


def ask(session: Session, outcome: Optional[Outcome], persons: list[Person]) -> Optional[Outcome]:
    """Turn the reply into a who-question when what was asked depends on who spoke (or it's their
    first good morning): the rest of what was said is done already, and the actions that need
    the speaker wait on the command until someone answers."""
    if outcome is None or not persons or outcome.command.status != DONE or getattr(outcome, "chat_id", None):
        return outcome
    waiting = [d.needs_speaker for d in outcome.done if d.needs_speaker is not None]
    if not waiting and outcome.talk == "greeting" and _morning_for(persons):
        waiting = [Action(kind=ActionKind.talk, note="greeting")]  # her good morning is theirs
    if not waiting:
        return outcome
    others = [d.message for d in outcome.done if d.needs_speaker is None and d.message and d.talk is None]
    reply = " ".join([*others, question(persons)])
    command = outcome.command
    command.asked_who = json.dumps({"candidates": [p.id for p in persons],
                                    "actions": [a.model_dump(mode="json") for a in waiting]})
    command.reply = reply
    session.add(command)
    session.commit()
    outcome.reply, outcome.talk, outcome.spoken, outcome.facts, outcome.details = reply, None, None, None, None
    if len(persons) == 2:  # the HMI's two buttons say the names
        outcome.yes_means, outcome.no_means = people.first_name(persons[0]), people.first_name(persons[1])
    elif len(persons) > 2:
        outcome.details = "\n".join(p.name for p in persons)
    return outcome


def waiting(session: Session) -> Optional[VoiceCommand]:
    """The command waiting to hear who said it: the last one, if it asked and not long ago."""
    row = session.exec(select(VoiceCommand).where(VoiceCommand.source != "announcement")
                       .order_by(col(VoiceCommand.id).desc()).limit(1)).first()
    if row is None or not row.asked_who:
        return None
    since = utcnow() - timedelta(seconds=get_settings().voice_confirm_seconds)
    created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=since.tzinfo)
    return row if created >= since else None


def candidates(session: Session, row: VoiceCommand) -> list[Person]:
    found = [session.get(Person, pid) for pid in json.loads(row.asked_who or "{}").get("candidates", [])]
    return [p for p in found if p is not None]


def actions(row: VoiceCommand) -> list[Action]:
    return [Action.model_validate(a) for a in json.loads(row.asked_who or "{}").get("actions", [])]


def answered_by(session: Session, row: VoiceCommand, text: str, english: Optional[str],
                voice: Optional[VoiceMatch] = None) -> Optional[Person]:
    """Who the answer says it was: a name ("Prateek", "main Raj hoon"), a "yes" to "was that you,
    Raj?", or a voice SARA is sure of. None when it isn't an answer."""
    words = set(re.findall(r"\w+", f"{text} {english or ''}".lower()))
    everyone = session.exec(select(Person)).all()
    named = [p for p in everyone if people.first_name(p).lower() in words]
    if len(named) > 1:  # two first names said: the full name decides, else the ones asked about
        said = f" {text} {english or ''} ".lower()
        named = [p for p in named if p.name.lower() in said] or \
            [p for p in named if p.id in {c.id for c in candidates(session, row)}]
    if len(named) == 1:
        return named[0]
    if voice is not None and voice.confident and voice.person_id is not None:
        return session.get(Person, voice.person_id)
    asked = candidates(session, row)
    if len(asked) == 1 and (yes_or_no(text) is True or (english and yes_or_no(english) is True)):
        return asked[0]
    return None


def said_no(row: VoiceCommand, session: Session, text: str, english: Optional[str]) -> bool:
    """"No" to "was that you, Raj?"."""
    return len(candidates(session, row)) == 1 and (yes_or_no(text) is False or
                                                   bool(english and yes_or_no(english) is False))


def answered(session: Session, row: VoiceCommand) -> None:
    """Nothing waits on it any more. Not committed."""
    row.asked_who = None
    session.add(row)
