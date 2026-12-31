"""People's names, and what SARA remembers of someone whose profile was deleted.

A person has a first and a last name; `Person.name` is the full name, unique. People added before
last names were asked have only a first name, and SARA asks them for the rest (app.profile.chat).

Deleting a profile doesn't make SARA forget them: her bond with them, the facts she learnt and
their voice recordings move to a `FormerPerson`. A new profile with the same full name may be
them: SARA asks, and on a yes `reconnect` moves it all back. (With voice recognition, the kept
recordings will also have to agree.)
"""

from datetime import datetime
from typing import Optional

from sqlmodel import Session, col, func, select

from app.db.models import Bond, FormerPerson, Person, PersonFact, Voiceprint, VoiceSample, utcnow


def _cap(word: str) -> str:
    return word[:1].upper() + word[1:]


def tidy(name: str) -> str:
    """ "raj  sharma" -> "Raj Sharma" (words already capitalised, like "McDonald", stay)."""
    return " ".join(_cap(w) for w in name.split())


def split_name(full: str) -> tuple[str, Optional[str]]:
    """ "Raj Kumar Sharma" -> ("Raj", "Kumar Sharma"); one word: (it, None)."""
    words = tidy(full).split()
    if not words:
        return "", None
    return words[0], " ".join(words[1:]) or None


def full_name(first: str, last: Optional[str]) -> str:
    return " ".join(p for p in (tidy(first), tidy(last or "")) if p)


def set_name(person: Person, first: str, last: Optional[str]) -> None:
    person.first_name, person.last_name = tidy(first), tidy(last) if last and last.strip() else None
    person.name = full_name(person.first_name, person.last_name)


def first_name(person: Person) -> str:
    """What SARA calls them."""
    return person.first_name or split_name(person.name)[0]


def called(person: Person) -> str:
    """How SARA says their name: the first name, or the full name when someone else shares it."""
    from sqlalchemy.orm import object_session
    first = first_name(person)
    session = object_session(person)
    if session is None or not person.last_name:
        return first if session is None else person.name
    others = session.exec(select(Person).where(Person.id != person.id)).all()
    return person.name if any(first_name(o).lower() == first.lower() for o in others) else first


def named(session: Session, name: str, but: Optional[int] = None) -> Optional[Person]:
    """The person with this full name, case ignored."""
    query = select(Person).where(func.lower(Person.name) == " ".join(name.split()).lower())
    if but is not None:
        query = query.where(Person.id != but)
    return session.exec(query).first()


def matching(session: Session, said: str) -> list[Person]:
    """Who `said` can mean: the full name, else everyone with that first name (more than one:
    ask which)."""
    key = " ".join(said.split()).lower()
    if not key:
        return []
    exact = named(session, key)
    if exact is not None:
        return [exact]
    people = session.exec(select(Person).order_by(Person.name)).all()
    return [p for p in people if first_name(p).lower() == key]


def which(people: list[Person]) -> str:
    """ "Which Raj: Raj Sharma or Raj Kumar?" """
    names = [p.name for p in people]
    either = ", ".join(names[:-1]) + " or " + names[-1] if len(names) > 1 else names[0]
    return f"Which {first_name(people[0])}: {either}?"


# ---------- remembering someone after their profile is deleted ----------

def remember(session: Session, person: Person) -> Optional[FormerPerson]:
    """Keep SARA's memory of `person` (being deleted): her bond, the facts she learnt and their
    voice recordings move to a new FormerPerson. None when there's nothing to remember. Not
    committed."""
    bonds = session.exec(select(Bond).where(Bond.person_id == person.id)).all()
    facts = session.exec(select(PersonFact).where(PersonFact.person_id == person.id)).all()
    samples = session.exec(select(VoiceSample).where(VoiceSample.person_id == person.id)).all()
    voiceprints = session.exec(select(Voiceprint).where(Voiceprint.person_id == person.id)).all()
    if not facts and not samples and not any(b.talks for b in bonds):
        return None
    former = FormerPerson(name=person.name, first_name=first_name(person), last_name=person.last_name)
    session.add(former)
    session.flush()
    for row in [*bonds, *facts, *samples, *voiceprints]:
        row.person_id, row.former_id = None, former.id
        if hasattr(row, "chat_id"):
            row.chat_id = None  # their chats go
        session.add(row)
    session.flush()
    return former


def former_match(session: Session, person: Person) -> Optional[FormerPerson]:
    """Someone deleted before who had this full name (the most recent), if they haven't already
    said whether that's them."""
    if not person.last_name or person.former_answered_at is not None:
        return None
    return session.exec(select(FormerPerson).where(func.lower(FormerPerson.name) == person.name.lower())
                        .order_by(col(FormerPerson.deleted_at).desc())).first()


def reconnect(session: Session, person: Person, former: FormerPerson, now: Optional[datetime] = None) -> None:
    """They are who SARA remembers: everything kept moves back to `person`. Their bond keeps
    what's happened since (it's added to the old one). Not committed."""
    now = now or utcnow()
    old = session.exec(select(Bond).where(Bond.former_id == former.id)).first()
    new = session.exec(select(Bond).where(Bond.person_id == person.id)).first()
    if old is not None:
        if new is not None:
            for name in ("warmth", "trust", "play", "flirt", "annoyed"):
                setattr(old, name, max(-100.0, min(100.0, getattr(old, name) + getattr(new, name))))
            old.talks += new.talks
            old.style = new.style or old.style
            old.last_talk_at = new.last_talk_at or old.last_talk_at
            session.delete(new)
            session.flush()
        old.person_id, old.former_id, old.returned_at = person.id, None, now
        session.add(old)
    for table in (PersonFact, VoiceSample, Voiceprint):
        for row in session.exec(select(table).where(table.former_id == former.id)).all():
            row.person_id, row.former_id = person.id, None
            session.add(row)
    for bond in session.exec(select(Bond).where(Bond.former_id == former.id)).all():
        session.delete(bond)  # any other (there's one per person)
    session.flush()
    session.delete(former)
    person.former_answered_at = now
    session.add(person)
    session.flush()
