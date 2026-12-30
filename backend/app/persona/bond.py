"""SARA's bond with each person and her own mood: the numbers behind her personality.

A bond (one row per person; person empty: someone she doesn't know) moves a little with every
exchange (at most MAX_STEP per number), stays within -100..100, and its annoyance fades on its
own. Her mood is one for the whole home, kept in `Setting`, and drifts back to "content".
Nothing here calls a model.
"""

import random
from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Session, select

from app.config import get_settings
from app.db.models import Bond, Setting, utcnow

LIMIT = 100
MAX_STEP = 10  # the most one exchange can move a number
NUMBERS = ("warmth", "trust", "play", "flirt", "annoyed")
STANCE_EVERY = 10  # she rewrites how she is with someone after this many exchanges
BIG_STEP = 8  # a change this big (an insult, an apology, a heartfelt moment): rethink next time
AWAY_DAYS = 3
MOODS = ("happy", "cheerful", "calm", "content", "tired", "annoyed", "hurt", "worried", "excited")
MOOD_HALF_LIFE_HOURS = 1.0  # strength halves this often; below MOOD_FLOOR she's content again
MOOD_FLOOR = 0.15
_MOOD, _MOOD_AT = "sara_mood", "sara_mood_at"


def _aware(when: Optional[datetime]) -> Optional[datetime]:
    """SQLite gives times back without a zone; they are stored in UTC."""
    if when is not None and when.tzinfo is None:
        return when.replace(tzinfo=timezone.utc)
    return when


def bond_of(session: Session, person_id: Optional[int]) -> Bond:
    """Their bond, made (all zero) the first time. Not committed."""
    query = select(Bond).where(Bond.person_id == person_id) if person_id is not None else \
        select(Bond).where(Bond.person_id.is_(None), Bond.former_id.is_(None))  # not someone deleted
    bond = session.exec(query).first()
    if bond is None:
        bond = Bond(person_id=person_id)
        session.add(bond)
    return bond


def fade(bond: Bond, now: Optional[datetime] = None) -> None:
    """Let annoyance fade for the time since it was last worked out."""
    now = now or utcnow()
    since = _aware(bond.annoyed_at)
    if since is not None and bond.annoyed:
        hours = max((now - since).total_seconds() / 3600, 0)
        bond.annoyed *= 0.5 ** (hours / get_settings().bond_annoyance_half_life_hours)
        if abs(bond.annoyed) < 0.5:
            bond.annoyed = 0
    bond.annoyed_at = now


def change(bond: Bond, steps: dict, now: Optional[datetime] = None) -> bool:
    """Move the numbers by what the exchange did (each step kept within ±MAX_STEP, each number
    within ±LIMIT) and count the exchange. True when it was a big change."""
    now = now or utcnow()
    fade(bond, now)
    big = False
    for name in NUMBERS:
        step = max(-MAX_STEP, min(MAX_STEP, float(steps.get(name) or 0)))
        big = big or abs(step) >= BIG_STEP
        setattr(bond, name, max(-LIMIT, min(LIMIT, getattr(bond, name) + step)))
    bond.talks += 1
    bond.last_talk_at = now
    if big:  # she rethinks how she is with them on the next exchange
        bond.stance_talks = min(bond.stance_talks, bond.talks - STANCE_EVERY)
    return big


def wants_stance(bond: Bond) -> bool:
    """Whether she should (re)write how she wants to be with them now: the first time, then
    sooner early on (after 3 talks, 6, 12), then every STANCE_EVERY exchanges, or right after a
    big change."""
    if not bond.stance:
        return True
    # early on she knows little, so she rethinks sooner: after 3 talks, 6, 12, then every 10
    return bond.talks - bond.stance_talks >= min(STANCE_EVERY, max(2, bond.stance_talks))


def set_stance(bond: Bond, stance: Optional[str]) -> None:
    if stance and stance.strip():
        bond.stance = stance.strip()[:300]
        bond.stance_talks = bond.talks


def away_days(bond: Bond, now: Optional[datetime] = None) -> Optional[int]:
    """Days since they last talked to her, when it's AWAY_DAYS or more."""
    last = _aware(bond.last_talk_at)
    if last is None:
        return None
    days = ((now or utcnow()) - last).days
    return days if days >= AWAY_DAYS else None


def describe(bond: Bond) -> str:
    """The numbers in words, for the model."""
    if bond.talks == 0:
        return "You haven't talked before."
    warmth = bond.warmth
    parts = ["you dislike them" if warmth < -40 else "you're cool towards them" if warmth < -10 else
             "you don't know them well yet" if warmth < 20 else "you're fond of them" if warmth < 50 else
             "you're close to them" if warmth < 80 else "they're one of your favourite people"]
    if bond.trust < -20:
        parts.append("you don't trust them much")
    elif bond.trust > 40:
        parts.append("you trust them")
    if bond.play > 30:
        parts.append("you tease and joke with each other")
    if bond.flirt > 40:
        parts.append("you enjoy their flirting")
    elif bond.flirt < -30:
        parts.append("their flirting puts you off")
    if bond.annoyed > 40:
        parts.append("you're annoyed with them right now")
    elif bond.annoyed > 15:
        parts.append("you're a little annoyed with them")
    return f"{', '.join(parts).capitalize()}. You've talked {bond.talks} times."


def heat(bond: Bond) -> str:
    """How much of a grudge she holds against them, for the model ("" when none)."""
    if bond.annoyed >= 40 or bond.warmth <= -40:
        return ("\n- You're fed up with them: every reply gets a savage roast, even for a polite "
                "request, until they properly apologise.")
    if bond.annoyed >= 15:
        return ("\n- You're still annoyed with them: keep the attitude even if they're polite now, "
                "unless they apologise.")
    return ""


def flirt_chance(bond: Bond, mood: str = "content") -> float:
    """How likely she plays along if they flirt: about 15% for a stranger or when she's annoyed,
    up to about 80% for someone close, when she's in a good mood."""
    chance = 0.15 + 0.4 * max(bond.warmth, 0) / LIMIT + 0.3 * bond.flirt / LIMIT
    chance -= 0.5 * max(bond.annoyed, 0) / LIMIT
    chance += {"happy": 0.1, "cheerful": 0.1, "excited": 0.05, "annoyed": -0.2, "hurt": -0.2,
               "tired": -0.05}.get(mood, 0)
    return max(0.05, min(0.85, chance))


def plays_along(bond: Bond, mood: str = "content", rng: Optional[random.Random] = None) -> bool:
    return (rng or random).random() < flirt_chance(bond, mood)


# ---------- her mood ----------

def mood_of(session: Session, now: Optional[datetime] = None) -> tuple[str, float]:
    """Her mood now: (label, strength 0..1), faded since it was set."""
    row, at = session.get(Setting, _MOOD), session.get(Setting, _MOOD_AT)
    if row is None or at is None:
        return "content", 0.0
    label, _, strength = row.value.partition(":")
    try:
        strength_now = float(strength)
        since = datetime.fromisoformat(at.value)
    except ValueError:
        return "content", 0.0
    hours = max(((now or utcnow()) - _aware(since)).total_seconds() / 3600, 0)
    strength_now *= 0.5 ** (hours / MOOD_HALF_LIFE_HOURS)
    if label not in MOODS or strength_now < MOOD_FLOOR:
        return "content", 0.0
    return label, round(strength_now, 2)


def set_mood(session: Session, label: Optional[str], strength: Optional[float],
             now: Optional[datetime] = None) -> None:
    """Not committed."""
    if label not in MOODS:
        return
    strength = max(0.0, min(1.0, float(strength or 0)))
    now = now or utcnow()
    for key, value in ((_MOOD, f"{label}:{strength:.2f}"), (_MOOD_AT, now.isoformat())):
        row = session.get(Setting, key)
        if row is None:
            session.add(Setting(key=key, value=value, updated_at=now))
        else:
            row.value, row.updated_at = value, now


def mood_words(label: str, strength: float) -> str:
    if label == "content" or strength < MOOD_FLOOR:
        return "content, nothing special"
    how = "very " if strength > 0.7 else "a bit " if strength < 0.4 else ""
    return f"{how}{label}"


def forget(session: Session, person_id: int) -> int:
    """Delete someone's bond (they were removed, or start fresh). Not committed."""
    bonds = session.exec(select(Bond).where(Bond.person_id == person_id)).all()
    for bond in bonds:
        session.delete(bond)
    return len(bonds)

