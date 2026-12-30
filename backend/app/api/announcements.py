"""What SARA should say on her own now: reminders that are due and morning summaries. The HMI
polls GET /announcements (every 30 s, like /alerts), shows and plays each one, then tells SARA
with POST /announcements/{id}/said, so it is said once.

Her words for each are made the first time it is asked for, then kept, so polling costs nothing.
A reminder not said within 2 hours is missed and told to them the next time they talk to her;
a morning summary not said by noon is skipped (they can still ask "what's my day?")."""

import re
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlmodel import Session, col, select

from app import people
from app.ai.registry import ModelRegistry, get_registry
from app.api.speech import speech_url
from app.db.models import Person, Reminder, VoiceCommand, as_utc
from app.db.session import get_session
from app.persona import voice as persona
from app.planner import reminders as plan
from app.planner import summary

router = APIRouter(prefix="/announcements", tags=["announcements"])


class Announcement(BaseModel):
    id: str  # "r12" (a reminder) or "m3-2026-12-31" (person 3's morning summary that day)
    kind: str  # reminder or summary
    person_id: Optional[int]  # None: for everyone
    person: Optional[str]  # their first name
    text: str  # what SARA says
    details: Optional[str] = None  # a fuller list for the screen (the summary's lines); not spoken
    speech_url: Optional[str] = None  # GET it for `text` spoken (audio/wav)


def _language(session: Session, person: Optional[Person]) -> Optional[str]:
    """What they usually talk to her in, so it is said in that (their last command's language)."""
    if person is None:
        return None
    return session.exec(select(VoiceCommand.language).where(VoiceCommand.person_id == person.id,
                                                            col(VoiceCommand.language).is_not(None))
                        .order_by(col(VoiceCommand.id).desc())).first()


def _reminder(session: Session, registry: ModelRegistry, reminder: Reminder) -> Announcement:
    person = plan.for_whom(session, reminder)
    if reminder.words is None:
        reminder.words = persona.speak_up(session, registry, plan.plain_words(session, reminder), person,
                                          "reminder")
        session.add(reminder)
        session.commit()
    return Announcement(id=f"r{reminder.id}", kind="reminder", person_id=reminder.person_id,
                        person=people.first_name(person) if person else None, text=reminder.words,
                        speech_url=speech_url(session, registry, reminder.words, _language(session, person)))


def _summary(session: Session, registry: ModelRegistry, person: Person, on: date) -> Announcement:
    words = summary.cached(person, on)
    if words is None:
        lines = summary.facts(session, person)
        details = "\n".join(lines)
        text = persona.speak_up(session, registry, summary.plain(person, lines), person, "summary", details)
        words = summary.keep(session, person, on, text, details)
    return Announcement(id=f"m{person.id}-{on.isoformat()}", kind="summary", person_id=person.id,
                        person=people.first_name(person), text=words["text"], details=words["details"],
                        speech_url=speech_url(session, registry, words["text"], _language(session, person)))


def due_now(session: Session, registry: ModelRegistry) -> list[Announcement]:
    at = plan.now()
    plan.sweep(session, at)
    items = [_reminder(session, registry, r) for r in session.exec(
        select(Reminder).where(Reminder.status == plan.OPEN, col(Reminder.due_at) <= as_utc(at))
        .order_by(Reminder.due_at)).all()]
    for person in session.exec(select(Person).where(col(Person.morning_at).is_not(None))
                               .order_by(Person.id)).all():
        if summary.morning_due(person, at):
            items.append(_summary(session, registry, person, at.date()))
    return items


@router.get("", response_model=list[Announcement])
async def announcements(session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry)):
    """What to say now, oldest first; empty most of the time."""
    return await run_in_threadpool(due_now, session, registry)


@router.post("/{announcement_id}/said", status_code=204)
def said(announcement_id: str, session: Session = Depends(get_session)):
    """It was shown and played: it isn't given again (a repeating reminder moves on to next time)."""
    reminder = re.fullmatch(r"r(\d+)", announcement_id)
    morning = re.fullmatch(r"m(\d+)-(\d{4}-\d{2}-\d{2})", announcement_id)
    if reminder:
        row = session.get(Reminder, int(reminder.group(1)))
        if row is None:
            raise HTTPException(404, "No such reminder")
        if row.status == plan.OPEN and as_utc(row.due_at) <= as_utc(plan.now()):  # not twice for a repeating one
            plan.said(session, row)
        return
    if morning:
        person = session.get(Person, int(morning.group(1)))
        if person is None:
            raise HTTPException(404, "Person not found")
        summary.said_today(session, person, date.fromisoformat(morning.group(2)))
        return
    raise HTTPException(404, "No such announcement")

