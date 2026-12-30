"""Reminders: times, how they are said, and what happens to them once they are due.

Times are kept in UTC and worked out in local time (the box's time zone, Asia/Kolkata on the
Jetson). A repeating reminder has one row: once said (or done), its due time moves on to the next
day it repeats on. One not said within MISSED_AFTER is missed, and told to them the next time they
talk to SARA ("You missed a reminder: call mom (6 pm today)."); a repeating one just moves on.
"""

import re
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import or_
from sqlmodel import Session, col, select

from app import people
from app.db.models import Person, Reminder, as_utc, utcnow

REPEATS = ("none", "daily", "weekdays", "weekly")
OPEN, SAID, DONE, MISSED, CANCELLED = "open", "said", "done", "missed", "cancelled"
MISSED_AFTER = timedelta(hours=2)
DEFAULT_HOUR = 9  # a day said without a time ("tomorrow")


def now() -> datetime:
    """Local time now (tests set it)."""
    return datetime.now().astimezone()


def local(value: datetime) -> datetime:
    return as_utc(value).astimezone(now().tzinfo)


def parse_when(said: Optional[str], at: Optional[datetime] = None) -> Optional[datetime]:
    """'2027-01-01T18:00' (local), '2027-01-01' (at 9 am) or '18:00' (the next time it comes
    round) as a local time; None when it can't be read."""
    at = at or now()
    text = " ".join((said or "").split())
    if not text:
        return None
    clock = re.fullmatch(r"(\d{1,2})[:.](\d{2})(?::\d{2})?", text)
    if clock:
        hour, minute = int(clock.group(1)), int(clock.group(2))
        if hour > 23 or minute > 59:
            return None
        value = at.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return value if value > at else value + timedelta(days=1)
    try:
        value = datetime.fromisoformat(text.replace(" ", "T"))
    except ValueError:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        value = value.replace(hour=DEFAULT_HOUR)
    if value.tzinfo is None:
        value = value.replace(tzinfo=at.tzinfo)
    return value.astimezone(at.tzinfo).replace(second=0, microsecond=0)


def clock_of(said: Optional[str]) -> Optional[str]:
    """Just the time of day, "07:30", from '07:30', '7.30' or '2027-01-01T07:30'."""
    text = " ".join((said or "").split())
    found = re.search(r"(\d{1,2})[:.](\d{2})", text)
    if not found or int(found.group(1)) > 23 or int(found.group(2)) > 59:
        return None
    return f"{int(found.group(1)):02d}:{found.group(2)}"


def on_a_repeat_day(value: datetime, repeat: str) -> datetime:
    """Weekday reminders never fall on a weekend: moved to Monday."""
    while repeat == "weekdays" and value.weekday() >= 5:
        value += timedelta(days=1)
    return value


def following(value: datetime, repeat: str) -> datetime:
    """The next time a repeating reminder is due after `value` (local)."""
    step = timedelta(days=7 if repeat == "weekly" else 1)
    return on_a_repeat_day(value + step, repeat)


def time_words(value: datetime) -> str:
    """'6 pm', '6:30 am'."""
    hour = value.hour % 12 or 12
    minute = f":{value.minute:02d}" if value.minute else ""
    return f"{hour}{minute} {'am' if value.hour < 12 else 'pm'}"


def when_words(due: datetime, repeat: str = "none", at: Optional[datetime] = None) -> str:
    """'at 6 pm today', 'at 7 am tomorrow', 'at 9 am on Monday', 'at 9 am on 5 January',
    'every weekday at 9 am'."""
    at = at or now()
    value = local(due)
    clock = time_words(value)
    if repeat == "daily":
        return f"every day at {clock}"
    if repeat == "weekdays":
        return f"every weekday at {clock}"
    if repeat == "weekly":
        return f"every {value:%A} at {clock}"
    days = (value.date() - at.date()).days
    if days == 0:
        return f"at {clock} today"
    if days == 1:
        return f"at {clock} tomorrow"
    if 1 < days < 7:
        return f"at {clock} on {value:%A}"
    return f"at {clock} on {value.day} {value:%B}"


def for_whom(session: Session, reminder: Reminder) -> Optional[Person]:
    return session.get(Person, reminder.person_id) if reminder.person_id is not None else None


def plain_words(session: Session, reminder: Reminder) -> str:
    """What is said if her own words fail: "Raj, reminder: call mom." """
    person = for_whom(session, reminder)
    who = people.first_name(person) if person else "Everyone"
    return f"{who}, reminder: {reminder.text}."


def open_reminders(session: Session, person_id: Optional[int] = None, everyone: bool = True) -> list[Reminder]:
    """Open reminders, soonest first: all of them (person_id None), or one person's (and
    everyone's, unless everyone=False)."""
    query = select(Reminder).where(Reminder.status == OPEN)
    if person_id is not None:
        mine = Reminder.person_id == person_id
        query = query.where(or_(mine, col(Reminder.person_id).is_(None)) if everyone else mine)
    return list(session.exec(query.order_by(Reminder.due_at)).all())


def move_on(reminder: Reminder, at: datetime) -> None:
    """After a repeating reminder is said, done or missed: due again the next day it repeats on
    that is still to come."""
    value = local(reminder.due_at)
    while value <= at:
        value = following(value, reminder.repeat)
    reminder.due_at = as_utc(value)
    reminder.status, reminder.words = OPEN, None


def sweep(session: Session, at: Optional[datetime] = None) -> int:
    """Mark reminders not said in time as missed (repeating ones move on). Returns how many."""
    at = at or now()
    late = session.exec(select(Reminder).where(Reminder.status == OPEN,
                                               col(Reminder.due_at) < as_utc(at - MISSED_AFTER))).all()
    for reminder in late:
        if reminder.repeat != "none":
            move_on(reminder, at)
        else:
            reminder.status = MISSED
        session.add(reminder)
    if late:
        session.commit()
    return len(late)


def said(session: Session, reminder: Reminder, at: Optional[datetime] = None) -> None:
    """The HMI said it: done with it, or (repeating) due again next time."""
    at = at or now()
    reminder.said_at = utcnow()
    if reminder.repeat != "none":
        move_on(reminder, at)
    else:
        reminder.status = SAID
    session.add(reminder)
    session.commit()


def missed_note(session: Session, person_id: Optional[int], at: Optional[datetime] = None) -> Optional[str]:
    """For whoever is talking to SARA: the reminders of theirs (and everyone's) that were missed
    and not told yet, as one line, marked told. None when there are none."""
    sweep(session, at)
    query = select(Reminder).where(Reminder.status == MISSED, col(Reminder.told_at).is_(None))
    query = query.where(or_(Reminder.person_id == person_id, col(Reminder.person_id).is_(None))
                        if person_id is not None else col(Reminder.person_id).is_(None))
    missed = list(session.exec(query.order_by(Reminder.due_at)).all())
    if not missed:
        return None
    at = at or now()
    items = [f"{r.text} ({time_words(local(r.due_at))}"
             + (" yesterday" if (at.date() - local(r.due_at).date()).days == 1 else
                "" if local(r.due_at).date() == at.date() else f" on {local(r.due_at):%A}") + ")"
             for r in missed]
    for reminder in missed:
        reminder.told_at = utcnow()
        session.add(reminder)
    session.commit()
    what = "a reminder" if len(items) == 1 else f"{len(items)} reminders"
    listed = items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]
    return f"You missed {what}: {listed}."
