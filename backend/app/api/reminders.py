"""Reminders on the screen (app.planner): list, add, mark done or cancel, delete. Saying them
("remind me to call mom at 6") does the same by voice; the HMI says them when they're due
(GET /announcements)."""

from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlmodel import Session, col, select

from app import people
from app.db.models import Person, Reminder, as_utc
from app.db.session import get_session
from app.planner import reminders as plan

router = APIRouter(prefix="/reminders", tags=["reminders"])


class ReminderRead(BaseModel):
    id: int
    person_id: Optional[int]  # None: for everyone
    person: Optional[str]  # their first name
    text: str  # "call mom"
    due_at: datetime  # the next time it is due
    when: str  # "at 6 pm today", "every weekday at 9 am"
    repeat: str  # none, daily, weekdays, weekly, monthly, yearly, or days of the week: "mon,thu"
    important: bool  # asked about again until it's done
    status: str  # open, said (important: waiting to be done), done, missed, cancelled
    said_at: Optional[datetime]
    created_at: datetime


def _repeat(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    found = plan.valid_repeat(value)
    if found is None:
        raise ValueError("repeat: none, daily, weekdays, weekly, monthly, yearly, or days like \"mon,thu\"")
    return found


class ReminderCreate(BaseModel):
    text: str = Field(min_length=1, max_length=200, examples=["call mom"])
    person_id: Optional[int] = Field(None, description="Whom to remind; empty = everyone")
    due_at: datetime = Field(description="When; without a time zone it is local time")
    repeat: str = Field("none", examples=["none", "daily", "weekdays", "weekly", "monthly", "yearly", "mon,thu"])
    important: bool = Field(False, description="Ask again until it's marked done (medicine, bills)")

    @field_validator("repeat")
    @classmethod
    def _check_repeat(cls, value: Optional[str]) -> Optional[str]:
        return _repeat(value)


class ReminderUpdate(BaseModel):
    status: Optional[Literal["done", "cancelled", "open"]] = None
    text: Optional[str] = Field(None, min_length=1, max_length=200)
    due_at: Optional[datetime] = None
    repeat: Optional[str] = None
    important: Optional[bool] = None

    @field_validator("repeat")
    @classmethod
    def _check_repeat(cls, value: Optional[str]) -> Optional[str]:
        return _repeat(value)


def read(session: Session, reminder: Reminder) -> ReminderRead:
    person = plan.for_whom(session, reminder)
    return ReminderRead(id=reminder.id, person_id=reminder.person_id,
                        person=people.first_name(person) if person else None, text=reminder.text,
                        due_at=reminder.due_at, when=plan.words_for(reminder),
                        repeat=reminder.repeat, important=reminder.important, status=reminder.status, said_at=reminder.said_at,
                        created_at=reminder.created_at)


def _get(session: Session, reminder_id: int) -> Reminder:
    reminder = session.get(Reminder, reminder_id)
    if reminder is None:
        raise HTTPException(404, "No such reminder")
    return reminder


def _due(value: datetime) -> datetime:
    """A local time when none is given; it must still be to come."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=plan.now().tzinfo)
    if value <= plan.now():
        raise HTTPException(422, "That time has passed")
    return as_utc(value)


@router.get("", response_model=list[ReminderRead])
def list_reminders(person: Optional[int] = Query(None, description="A person's id: theirs and everyone's"),
                   all: bool = Query(False, description="Also the ones said, done, missed or cancelled (newest 100)"),
                   session: Session = Depends(get_session)):
    """Open reminders, soonest first."""
    plan.sweep(session)
    if person is not None and session.get(Person, person) is None:
        raise HTTPException(404, "Person not found")
    if not all:
        return [read(session, r) for r in plan.open_reminders(session, person)]
    query = select(Reminder)
    if person is not None:
        query = query.where((Reminder.person_id == person) | col(Reminder.person_id).is_(None))
    return [read(session, r) for r in session.exec(query.order_by(col(Reminder.due_at).desc()).limit(100)).all()]


@router.post("", response_model=ReminderRead, status_code=201)
def add_reminder(body: ReminderCreate, session: Session = Depends(get_session)):
    if body.person_id is not None and session.get(Person, body.person_id) is None:
        raise HTTPException(422, "No such person")
    due = plan.on_a_repeat_day(plan.local(_due(body.due_at)), body.repeat)
    reminder = Reminder(person_id=body.person_id, text=" ".join(body.text.split()), due_at=as_utc(due),
                        repeat=body.repeat, important=body.important,
                        anchor_day=due.day if body.repeat in ("monthly", "yearly") else None)
    session.add(reminder)
    session.commit()
    session.refresh(reminder)
    return read(session, reminder)


@router.patch("/{reminder_id}", response_model=ReminderRead)
def update_reminder(reminder_id: int, body: ReminderUpdate, session: Session = Depends(get_session)):
    """Done (a repeating one moves on to next time), cancelled, or changed."""
    reminder = _get(session, reminder_id)
    if body.text is not None:
        reminder.text, reminder.words = " ".join(body.text.split()), None
    if body.important is not None:
        reminder.important = body.important
    if body.repeat is not None:
        reminder.repeat = body.repeat
    if body.due_at is not None:
        reminder.due_at, reminder.words, reminder.told_at = _due(body.due_at), None, None
        reminder.status, reminder.nags, reminder.nag_at = plan.OPEN, 0, None
    if body.repeat is not None or body.due_at is not None:
        due = plan.on_a_repeat_day(plan.local(reminder.due_at), reminder.repeat)
        reminder.due_at = as_utc(due)
        reminder.anchor_day = due.day if reminder.repeat in ("monthly", "yearly") else None
    if body.status == "done":
        plan.done(session, reminder)
    elif body.status is not None:
        reminder.status, reminder.nag_at = body.status, None
    session.add(reminder)
    session.commit()
    session.refresh(reminder)
    return read(session, reminder)


@router.delete("/{reminder_id}", status_code=204)
def delete_reminder(reminder_id: int, session: Session = Depends(get_session)):
    session.delete(_get(session, reminder_id))
    session.commit()
