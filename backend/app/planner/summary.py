"""The morning summary: someone's day in a few lines, collected without a model (weather,
reminders, their routine, what of theirs is running low, what expires), then said her way in
one personality call. Each line is plain and correct; she picks what matters today."""

import json
from datetime import date, datetime, timedelta
from typing import Optional

from sqlmodel import Session, col, select

from app import people
from app.commands.understand import display_name
from app.config import get_settings
from app.db.models import Person, PersonFact, Setting, utcnow
from app.inventory.service import expiring_lots
from app.planner import reminders
from app.predict.service import OUT, days_text, forecast, needs_attention

ROUTINE_TOPICS = ("work", "routine", "health")
HOME_LOW = 3  # the household's things running low, most urgent first
UNTIL_HOUR = 12  # a morning summary not said by noon is skipped (they can still ask "what's my day?")


def _weather(session: Session) -> Optional[str]:
    from app.lookup import Unavailable
    from app.lookup import weather
    if not get_settings().lookups:
        return None
    try:
        return weather.report(weather.home_place(session), 0)
    except (weather.NotFound, Unavailable):
        return None


def _low(item) -> str:
    state = ("may be out" if item.in_stock else "out") if item.status == OUT else days_text(item.days_left)
    return f"{display_name(item.product)} ({state})"


def _names(items: list[str]) -> str:
    return ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else items[0]


def facts(session: Session, person: Optional[Person], at: Optional[datetime] = None) -> list[str]:
    """Their day as plain lines; for nobody in particular, the household's (nothing personal:
    only reminders for everyone, and shared things)."""
    at = at or reminders.now()
    lines = []
    sky = _weather(session)
    if sky:
        lines.append(f"Weather: {sky}")
    end = at.replace(hour=23, minute=59, second=59)
    today = [r for r in (reminders.open_reminders(session, person.id) if person is not None else
                         [r for r in reminders.open_reminders(session) if r.person_id is None])
             if reminders.local(r.due_at) <= end]
    if today:
        def item(r) -> str:
            whose = for_someone(session, r, person)
            return f"{r.text} {reminders.when_words(r.due_at, at=at).replace(' today', '')}{whose}"
        lines.append(f"Reminders today: {_names([item(r) for r in today])}.")
    if person is not None:
        known = session.exec(select(PersonFact).where(PersonFact.person_id == person.id,
                                                      col(PersonFact.topic).in_(ROUTINE_TOPICS))
                             .order_by(col(PersonFact.id).desc()).limit(4)).all()
        if known:
            lines.append(f"Your routine: {'; '.join(f.fact for f in known)} (today is {at:%A}).")
    low = needs_attention(forecast(session, default_lead_days=get_settings().alert_days))
    if person is not None:
        theirs = [_low(f) for f in low if f.owner_id == person.id]
        if theirs:
            lines.append(f"Your own things running low: {_names(theirs)}.")
    home = [_low(f) for f in low if f.owner_id is None][:HOME_LOW]
    if home:
        lines.append(f"Running low at home: {_names(home)}.")
    soon, seen = [], set()
    for lot, product in expiring_lots(session, 1, today=at.date()):
        if product.id in seen or (lot.owner_id is not None and (person is None or lot.owner_id != person.id)):
            continue
        seen.add(product.id)
        when = "already expired" if lot.expires_on < at.date() else (
            "today" if lot.expires_on == at.date() else "tomorrow")
        soon.append(f"{display_name(product)} ({when})")
    if soon:
        lines.append(f"Expiring: {_names(soon)}.")
    if len(lines) <= 1:
        lines.append("Nothing else planned today.")
    return lines


def for_someone(session: Session, reminder, person: Optional[Person]) -> str:
    """' (for everyone)' or ' (Raj)' when the reminder isn't just theirs."""
    if reminder.person_id is None:
        return " (for everyone)" if person is not None else ""
    if person is not None and reminder.person_id == person.id:
        return ""
    whose = session.get(Person, reminder.person_id)
    return f" ({people.first_name(whose)})" if whose else ""


def plain(person: Optional[Person], lines: list[str], at: Optional[datetime] = None) -> str:
    """What is said when her own words fail."""
    morning = (at or reminders.now()).hour < UNTIL_HOUR
    who = people.first_name(person) if person else "everyone"
    hello = f"Good morning, {who}." if morning else ("Here's your day." if person else "Here's the day.")
    return " ".join([hello] + [line.removeprefix("Weather: ") for line in lines])


def morning_due(person: Person, at: Optional[datetime] = None) -> bool:
    """Whether their morning summary can be given now (on their first talk of the morning): after
    their time, before noon, once a day."""
    at = at or reminders.now()
    clock = reminders.clock_of(person.morning_at)
    if clock is None or person.morning_said_on == at.date() or at.hour >= UNTIL_HOUR:
        return False
    hour, minute = map(int, clock.split(":"))
    return (at.hour, at.minute) >= (hour, minute)


def cached(person: Person, on: date) -> Optional[dict]:
    """Today's summary, if it was made already."""
    try:
        words = json.loads(person.morning_words or "null")
    except ValueError:
        return None
    return words if isinstance(words, dict) and words.get("on") == on.isoformat() else None


def keep(session: Session, person: Person, on: date, text: str, details: str) -> dict:
    words = {"on": on.isoformat(), "text": text, "details": details}
    person.morning_words = json.dumps(words)
    session.add(person)
    session.commit()
    return words


def said_today(session: Session, person: Person, on: date) -> None:
    person.morning_said_on = on
    session.add(person)
    session.commit()



def queued(person: Person, at: Optional[datetime] = None) -> bool:
    """Their summary waits in GET /announcements: their first talk this morning was a command."""
    at = at or reminders.now()
    return person.morning_queued_on == at.date() and person.morning_said_on != at.date() and at.hour < UNTIL_HOUR


# ---------- the household summary, once a day at a set time ----------

SUMMARY_AT, HOUSEHOLD_WORDS = "summary_at", "household_words"  # Setting keys
DEFAULT_SUMMARY_AT = "08:00"
HOUSEHOLD_WINDOW = timedelta(hours=2)  # not said by then (the screen was off): skipped that day


def summary_at(session: Session) -> Optional[str]:
    row = session.get(Setting, SUMMARY_AT)
    return reminders.clock_of(row.value if row is not None else DEFAULT_SUMMARY_AT)


def set_summary_at(session: Session, value: Optional[str]) -> None:
    row = session.get(Setting, SUMMARY_AT) or Setting(key=SUMMARY_AT, value="")
    row.value, row.updated_at = reminders.clock_of(value) or "", utcnow()
    session.add(row)
    session.commit()


def household_words(session: Session) -> dict:
    row = session.get(Setting, HOUSEHOLD_WORDS)
    try:
        words = json.loads(row.value) if row is not None else {}
    except ValueError:
        words = {}
    return words if isinstance(words, dict) else {}


def household_due(session: Session, at: Optional[datetime] = None) -> bool:
    """Its time has come today (within HOUSEHOLD_WINDOW), and it wasn't said yet today."""
    at = at or reminders.now()
    clock = summary_at(session)
    if clock is None:
        return False
    start = at.replace(hour=int(clock[:2]), minute=int(clock[3:]), second=0, microsecond=0)
    words = household_words(session)
    said = words.get("on") == at.date().isoformat() and words.get("said")
    return start <= at < start + HOUSEHOLD_WINDOW and not said


def keep_household(session: Session, on: date, text: str, details: str, said: bool = False) -> dict:
    words = {"on": on.isoformat(), "text": text, "details": details, "said": said}
    row = session.get(Setting, HOUSEHOLD_WORDS) or Setting(key=HOUSEHOLD_WORDS, value="")
    row.value, row.updated_at = json.dumps(words), utcnow()
    session.add(row)
    session.commit()
    return words
