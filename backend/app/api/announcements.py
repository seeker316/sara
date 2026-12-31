"""What SARA should say on her own now: reminders that are due (and important ones asked about
again), the household's morning summary, and a person's own summary when their first talk this
morning was a command. The HMI polls GET /announcements (every 30 s, like /alerts), shows and
plays each one, then tells SARA with POST /announcements/{id}/said, so it is said once.

Her words for each are made the first time it is asked for, then kept, so polling costs nothing.
What was said goes into the conversation, so "baad mein" or "ho gaya" right after it is
understood. Quiet hours (GET/PUT /home) hold everything back except reminders set for then."""

import json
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
from app.db.models import Person, Reminder, VoiceCommand
from app.db.session import get_session
from app.persona import voice as persona
from app.planner import reminders as plan
from app.planner import summary

router = APIRouter(prefix="/announcements", tags=["announcements"])
SOURCE = "announcement"  # VoiceCommand.source of what SARA said on her own


class Announcement(BaseModel):
    id: str  # "r12" (a reminder), "m3-2026-12-31" (person 3's summary), "h-2026-12-31" (the household's)
    kind: str  # reminder, summary or household
    person_id: Optional[int]  # None: for everyone
    person: Optional[str]  # their first name
    text: str  # what SARA says
    details: Optional[str] = None  # a fuller list for the screen (the summary's lines); not spoken
    speech_url: Optional[str] = None  # GET it for `text` spoken (audio/wav)
    # true for reminders: keep the mic open for a moment after playing it ("baad mein", "ho gaya")
    listening: bool = False


def _language(session: Session, person: Optional[Person]) -> Optional[str]:
    """What they usually talk to her in, so it is said in that (their last command's language)."""
    if person is None:
        return None
    return session.exec(select(VoiceCommand.language).where(VoiceCommand.person_id == person.id,
                                                            VoiceCommand.source != SOURCE,
                                                            col(VoiceCommand.language).is_not(None))
                        .order_by(col(VoiceCommand.id).desc())).first()


def _reminder(session: Session, registry: ModelRegistry, reminder: Reminder) -> Announcement:
    person = plan.for_whom(session, reminder)
    if reminder.words is None:
        mode = "nudge" if reminder.status == plan.SAID else "reminder"
        reminder.words = persona.speak_up(session, registry, plan.plain_words(session, reminder), person, mode)
        session.add(reminder)
        session.commit()
    return Announcement(id=f"r{reminder.id}", kind="reminder", person_id=reminder.person_id,
                        person=people.first_name(person) if person else None, text=reminder.words,
                        speech_url=speech_url(session, registry, reminder.words, _language(session, person)),
                        listening=True)


def _summary(session: Session, registry: ModelRegistry, person: Person, on: date) -> Announcement:
    words = summary.cached(person, on)
    if words is None:
        lines = summary.facts(session, person, registry=registry)
        details = "\n".join(lines)
        text = persona.speak_up(session, registry, summary.plain(person, lines), person, "summary", details)
        words = summary.keep(session, person, on, text, details)
    return Announcement(id=f"m{person.id}-{on.isoformat()}", kind="summary", person_id=person.id,
                        person=people.first_name(person), text=words["text"], details=words["details"],
                        speech_url=speech_url(session, registry, words["text"], _language(session, person)))


def _household(session: Session, registry: ModelRegistry, on: date) -> Announcement:
    words = summary.household_words(session)
    if words.get("on") != on.isoformat():
        lines = summary.facts(session, None, registry=registry)
        details = "\n".join(lines)
        text = persona.speak_up(session, registry, summary.plain(None, lines), None, "household", details)
        words = summary.keep_household(session, on, text, details)
    return Announcement(id=f"h-{on.isoformat()}", kind="household", person_id=None, person=None,
                        text=words["text"], details=words["details"],
                        speech_url=speech_url(session, registry, words["text"]))


def due_now(session: Session, registry: ModelRegistry) -> list[Announcement]:
    at = plan.now()
    items = [_reminder(session, registry, r) for r in plan.due(session, at)]
    if plan.is_quiet(session, at):
        return items
    if summary.household_due(session, at):
        items.append(_household(session, registry, at.date()))
    for person in session.exec(select(Person).where(Person.morning_queued_on == at.date())
                               .order_by(Person.id)).all():
        if summary.queued(person, at):
            items.append(_summary(session, registry, person, at.date()))
    return items


def log_said(session: Session, text: str, person_id: Optional[int], announcement_id: str) -> None:
    """What SARA said on her own, in the conversation (her history, the command model's recent
    exchanges), so the answer to it is understood. Never undone or finished as a question."""
    session.add(VoiceCommand(source=SOURCE, text="(SARA spoke up on her own)", reply=text, person_id=person_id,
                             status="done", actions=json.dumps([{"kind": "announce", "note": announcement_id}])))
    session.commit()


@router.get("", response_model=list[Announcement])
async def announcements(session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry)):
    """What to say now, oldest first; empty most of the time."""
    return await run_in_threadpool(due_now, session, registry)


@router.post("/{announcement_id}/said", status_code=204)
def said(announcement_id: str, session: Session = Depends(get_session)):
    """It was shown and played: it isn't given again (a repeating reminder moves on to next time;
    an important one is asked about again later unless it's done)."""
    reminder = re.fullmatch(r"r(\d+)", announcement_id)
    morning = re.fullmatch(r"m(\d+)-(\d{4}-\d{2}-\d{2})", announcement_id)
    household = re.fullmatch(r"h-(\d{4}-\d{2}-\d{2})", announcement_id)
    if reminder:
        row = session.get(Reminder, int(reminder.group(1)))
        if row is None:
            raise HTTPException(404, "No such reminder")
        if row in plan.due(session):  # not twice (a repeating one would skip a day)
            words = row.words or plan.plain_words(session, row)
            plan.said(session, row)
            log_said(session, words, row.person_id, announcement_id)
        return
    if morning:
        person = session.get(Person, int(morning.group(1)))
        if person is None:
            raise HTTPException(404, "Person not found")
        on = date.fromisoformat(morning.group(2))
        if person.morning_said_on != on:
            words = summary.cached(person, on)
            summary.said_today(session, person, on)
            if words:
                log_said(session, words["text"], person.id, announcement_id)
        return
    if household:
        on = household.group(1)
        words = summary.household_words(session)
        if words.get("on") == on and not words.get("said"):
            summary.keep_household(session, date.fromisoformat(on), words["text"], words["details"], said=True)
            log_said(session, words["text"], None, announcement_id)
        return
    raise HTTPException(404, "No such announcement")
