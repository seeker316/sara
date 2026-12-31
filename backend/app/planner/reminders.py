"""Reminders: times, how they are said, and what happens to them once they are due.

Times are kept in UTC and worked out in local time (the box's time zone, Asia/Kolkata on the
Jetson). A repeating reminder has one row: once said (or done), its due time moves on to the next
day it repeats on. One not said within MISSED_AFTER is missed, and told to them the next time they
talk to SARA ("You missed a reminder: call mom (6 pm)."); a repeating one just moves on.

Important ones (medicine, bills) are asked about again NAG_AFTER after being said, up to
MAX_NAGS times, until someone says it's done; then, if still not done, they count as missed.
During quiet hours (a setting, 23:00 to 07:00 by default) only reminders set for that very time
are said.
"""

import calendar
import re
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import and_, or_
from sqlmodel import Session, col, select

from app import people
from app.db.models import Person, Reminder, Setting, as_utc, utcnow

SIMPLE_REPEATS = ("none", "daily", "weekdays", "weekly", "monthly", "yearly")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
OPEN, SAID, DONE, MISSED, CANCELLED = "open", "said", "done", "missed", "cancelled"
MISSED_AFTER = timedelta(hours=2)
NAG_AFTER = timedelta(minutes=20)
MAX_NAGS = 2
SNOOZE = timedelta(minutes=10)
QUIET_GRACE = timedelta(minutes=5)  # in quiet hours, a reminder set for then is said only this close to its time
DEFAULT_HOUR = 9  # a day said without a time ("tomorrow")
QUIET_FROM, QUIET_UNTIL = "quiet_from", "quiet_until"  # Setting keys ("" = off)
DEFAULTS = {QUIET_FROM: "23:00", QUIET_UNTIL: "07:00"}


def now() -> datetime:
    """Local time now (tests set it)."""
    return datetime.now().astimezone()


def local(value: datetime) -> datetime:
    return as_utc(value).astimezone(now().tzinfo)


# ---------- times ----------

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


def minutes_of(clock: Optional[str]) -> Optional[int]:
    clock = clock_of(clock)
    return None if clock is None else int(clock[:2]) * 60 + int(clock[3:])


# ---------- repeats ----------

def valid_repeat(said: Optional[str]) -> Optional[str]:
    """One of SIMPLE_REPEATS, or days of the week as "mon,thu" (in week order); None otherwise."""
    text = (said or "").strip().lower()
    if text in SIMPLE_REPEATS:
        return text
    days = [d.strip()[:3] for d in re.split(r"[,\s/]+|\band\b", text) if d.strip()]
    if days and all(d in DAYS for d in days):
        return ",".join(d for d in DAYS if d in days)
    return None


def _days(repeat: str) -> Optional[set[int]]:
    if repeat == "weekdays":
        return {0, 1, 2, 3, 4}
    if "," in repeat or repeat in DAYS:
        return {DAYS.index(d) for d in repeat.split(",")}
    return None


def _on_day(value: datetime, year: int, month: int, day: int) -> datetime:
    """That date at the same time; a day the month doesn't have is its last (the 31st in June)."""
    return value.replace(year=year, month=month, day=min(day, calendar.monthrange(year, month)[1]))


def on_a_repeat_day(value: datetime, repeat: str) -> datetime:
    """The first time on a day it repeats on: weekday reminders never fall on a weekend."""
    days = _days(repeat)
    while days is not None and value.weekday() not in days:
        value += timedelta(days=1)
    return value


def following(value: datetime, repeat: str, anchor_day: Optional[int] = None) -> datetime:
    """The next time a repeating reminder is due after `value` (local). `anchor_day`: for monthly
    and yearly ones, the day it was set for, so the 31st comes back after a short month."""
    day = anchor_day or value.day
    if repeat == "monthly":
        year, month = (value.year + 1, 1) if value.month == 12 else (value.year, value.month + 1)
        return _on_day(value, year, month, day)
    if repeat == "yearly":
        return _on_day(value, value.year + 1, value.month, day)
    if repeat == "weekly":
        return value + timedelta(days=7)
    return on_a_repeat_day(value + timedelta(days=1), repeat)


# ---------- words ----------

def time_words(value: datetime) -> str:
    """'6 pm', '6:30 am'."""
    hour = value.hour % 12 or 12
    minute = f":{value.minute:02d}" if value.minute else ""
    return f"{hour}{minute} {'am' if value.hour < 12 else 'pm'}"


def _ordinal(day: int) -> str:
    end = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{end}"


def _and(items: list[str]) -> str:
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else items[0]


def when_words(due: datetime, repeat: str = "none", at: Optional[datetime] = None,
               anchor_day: Optional[int] = None) -> str:
    """'at 6 pm today', 'at 7 am tomorrow', 'at 9 am on Monday', 'at 9 am on 5 January',
    'every weekday at 9 am', 'every month on the 5th at 9 am', 'every Monday and Thursday at 7 pm'."""
    at = at or now()
    value = local(due)
    clock = time_words(value)
    day = anchor_day or value.day
    if repeat == "daily":
        return f"every day at {clock}"
    if repeat == "weekdays":
        return f"every weekday at {clock}"
    if repeat == "weekly":
        return f"every {value:%A} at {clock}"
    if repeat == "monthly":
        return f"every month on the {_ordinal(day)} at {clock}"
    if repeat == "yearly":
        return f"every year on {day} {value:%B} at {clock}"
    days = _days(repeat)
    if days is not None:
        names = [calendar.day_name[d] for d in sorted(days)]
        return f"every {_and(names)} at {clock}"
    days_away = (value.date() - at.date()).days
    if days_away == 0:
        return f"at {clock} today"
    if days_away == 1:
        return f"at {clock} tomorrow"
    if 1 < days_away < 7:
        return f"at {clock} on {value:%A}"
    return f"at {clock} on {value.day} {value:%B}"


def words_for(reminder: Reminder, at: Optional[datetime] = None) -> str:
    return when_words(reminder.due_at, reminder.repeat, at, reminder.anchor_day)


def for_whom(session: Session, reminder: Reminder) -> Optional[Person]:
    return session.get(Person, reminder.person_id) if reminder.person_id is not None else None


def plain_words(session: Session, reminder: Reminder) -> str:
    """What is said if her own words fail: "Raj, reminder: call mom." (asking again: "Raj, is
    call mom done yet?")."""
    person = for_whom(session, reminder)
    who = people.first_name(person) if person else "Everyone"
    if reminder.status == SAID:
        return f"{who}, asking again: {reminder.text}. Is it done?"
    return f"{who}, reminder: {reminder.text}."


# ---------- which are open ----------

def _waiting():
    """Said but not done yet (an important one that will be asked about again)."""
    return and_(Reminder.status == SAID, col(Reminder.nag_at).is_not(None))


def open_reminders(session: Session, person_id: Optional[int] = None, everyone: bool = True) -> list[Reminder]:
    """Reminders still to come or waiting to be done, soonest first: all of them (person_id
    None), or one person's (and everyone's, unless everyone=False)."""
    query = select(Reminder).where(or_(Reminder.status == OPEN, _waiting()))
    if person_id is not None:
        mine = Reminder.person_id == person_id
        query = query.where(or_(mine, col(Reminder.person_id).is_(None)) if everyone else mine)
    return list(session.exec(query.order_by(Reminder.due_at)).all())


def move_on(reminder: Reminder, at: datetime) -> None:
    """After a repeating reminder is said, done or missed: due again the next day it repeats on
    that is still to come."""
    value = local(reminder.due_at)
    while value <= at:
        value = following(value, reminder.repeat, reminder.anchor_day)
    reminder.due_at = as_utc(value)
    reminder.status, reminder.words, reminder.nags, reminder.nag_at = OPEN, None, 0, None


def done(session: Session, reminder: Reminder, at: Optional[datetime] = None) -> None:
    """Done: a one-off is finished, a repeating one comes back next time. Not committed."""
    if reminder.repeat != "none":
        move_on(reminder, max(at or now(), local(reminder.due_at)))
    else:
        reminder.status, reminder.nag_at = DONE, None
    session.add(reminder)


def _gave_up(session: Session, reminder: Reminder, at: datetime) -> None:
    """Asked as often as it is asked and still not done: missed (told on their next talk). A
    repeating one leaves a missed copy for that and moves on."""
    if reminder.repeat != "none":
        session.add(Reminder(person_id=reminder.person_id, text=reminder.text, due_at=reminder.due_at,
                             status=MISSED, important=True, created_by=reminder.created_by))
        move_on(reminder, at)
    else:
        reminder.status, reminder.nag_at = MISSED, None
    session.add(reminder)


def sweep(session: Session, at: Optional[datetime] = None) -> int:
    """Mark reminders not said in time as missed (repeating ones move on), and important ones
    left waiting much too long as missed. Returns how many."""
    at = at or now()
    late = session.exec(select(Reminder).where(Reminder.status == OPEN,
                                               col(Reminder.due_at) < as_utc(at - MISSED_AFTER))).all()
    for reminder in late:
        if reminder.repeat != "none":
            move_on(reminder, at)
        else:
            reminder.status = MISSED
        session.add(reminder)
    stale = session.exec(select(Reminder).where(_waiting(),
                                                col(Reminder.nag_at) < as_utc(at - MISSED_AFTER))).all()
    for reminder in stale:
        _gave_up(session, reminder, at)
    if late or stale:
        session.commit()
    return len(late) + len(stale)


# ---------- quiet hours ----------

def quiet_hours(session: Session) -> tuple[Optional[str], Optional[str]]:
    def value(key: str) -> Optional[str]:
        row = session.get(Setting, key)
        return clock_of(row.value if row is not None else DEFAULTS[key])
    return value(QUIET_FROM), value(QUIET_UNTIL)


def is_quiet(session: Session, at: datetime) -> bool:
    start, end = (minutes_of(v) for v in quiet_hours(session))
    if start is None or end is None or start == end:
        return False
    minute = at.hour * 60 + at.minute
    return start <= minute < end if start < end else minute >= start or minute < end


def set_quiet_hours(session: Session, start: Optional[str], end: Optional[str]) -> None:
    for key, value in ((QUIET_FROM, start), (QUIET_UNTIL, end)):
        row = session.get(Setting, key) or Setting(key=key, value="")
        row.value, row.updated_at = clock_of(value) or "", utcnow()
        session.add(row)
    session.commit()


# ---------- due now, said, asked again ----------

def due(session: Session, at: Optional[datetime] = None) -> list[Reminder]:
    """Reminders to say now: due ones, and important ones to ask about again. In quiet hours,
    only those set for this very time."""
    at = at or now()
    sweep(session, at)
    query = select(Reminder).where(or_(and_(Reminder.status == OPEN, col(Reminder.due_at) <= as_utc(at)),
                                       and_(_waiting(), col(Reminder.nag_at) <= as_utc(at))))
    items = list(session.exec(query.order_by(Reminder.due_at)).all())
    for reminder in [r for r in items if asked_enough(r)]:  # asked enough and still not done: missed
        _gave_up(session, reminder, at)
        items.remove(reminder)
    session.commit()
    if is_quiet(session, at):
        items = [r for r in items if r.status == OPEN and is_quiet(session, local(r.due_at))
                 and local(r.due_at) >= at - QUIET_GRACE]
    return items


def said(session: Session, reminder: Reminder, at: Optional[datetime] = None) -> None:
    """The HMI said it. A one-off is done with, a repeating one is due again next time; an
    important one waits to be asked about again (up to MAX_NAGS times) until it's done."""
    at = at or now()
    reminder.said_at = utcnow()
    if reminder.status == SAID:  # it was asked about again: wait for a "done" once more
        reminder.nags, reminder.nag_at, reminder.words = reminder.nags + 1, as_utc(at + NAG_AFTER), None
    elif reminder.important:
        reminder.status, reminder.nag_at, reminder.words = SAID, as_utc(at + NAG_AFTER), None
    elif reminder.repeat != "none":
        move_on(reminder, at)
    else:
        reminder.status = SAID
    session.add(reminder)
    session.commit()


def asked_enough(reminder: Reminder) -> bool:
    """Asked about MAX_NAGS times already: the next due time ends it (missed)."""
    return reminder.status == SAID and reminder.nags >= MAX_NAGS


def snooze(session: Session, reminder: Reminder, until: datetime) -> Optional[Reminder]:
    """Put off a reminder: a one-off (or the one asked about) moves to `until`; for a repeating
    one, a one-off copy is made for `until` and the repeat goes on as usual. Returns the copy.
    Not committed."""
    if reminder.repeat != "none":
        copy = Reminder(person_id=reminder.person_id, text=reminder.text, due_at=as_utc(until),
                        important=reminder.important, created_by=reminder.created_by)
        session.add(copy)
        if reminder.status == SAID:
            move_on(reminder, max(now(), local(reminder.due_at)))
            session.add(reminder)
        return copy
    reminder.due_at, reminder.status, reminder.words = as_utc(until), OPEN, None
    reminder.nags, reminder.nag_at, reminder.told_at = 0, None, None
    session.add(reminder)
    return None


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
    return f"You missed {what}: {_and(items)}."
