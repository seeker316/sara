"""Short text about the household for prompts and replies, built from sara.db when needed.

`preference_lines` is what SARA knows about tastes, as a few short lines within a size budget,
the strongest and newest first:

    Raj: vegetarian; allergic to peanuts.
    About Raj: studies engineering; plays badminton on Sundays.
    Raj loves Amul Butter; doesn't like Harvest Gold (too dry).
    Prateek prefers Colgate Strong over Pepsodent (Dec 2026).
    Home: the cheapest household & cleaning, the best beverages.
    Home usually buys Amul (dairy).

It is derived on read, so it can't drift from the data. Later prompts (meal planning, SARA's
personality) use it too; a cached context.db can come when the household's data grows.
"""

from typing import Optional

from sqlmodel import Session, select

from app.config import get_settings
from app.db.models import CategoryStyle, DietRule, Person, PersonFact, Preference, Product, QualityWant
from app.prefs.learn import learned_tastes
from app.prefs.score import LIKINGS, rule_text
from app.people import called

_YOU_VERBS = {"hates": "hate", "doesn't like": "don't like", "likes": "like", "loves": "love"}


def _product_name(session: Session, product_id: Optional[int]) -> Optional[str]:
    product = session.get(Product, product_id) if product_id else None
    if product is None:
        return None
    return f"{product.brand} {product.name}" if product.brand else product.name


def preference_lines(session: Session, person_id: Optional[int] = None, *, max_chars: int = 600,
                     sign: Optional[int] = None, speaker_id: Optional[int] = None) -> list[str]:
    """`person_id`: that person and the home; None: everyone. `sign`: 1 only likes, -1 only
    dislikes and rules. `speaker_id`: said as "you"."""
    people = {p.id: called(p) for p in session.exec(select(Person).order_by(Person.id)).all()}
    subjects: list[Optional[int]] = ([person_id] if person_id is not None else list(people)) + [None]

    def who(pid: Optional[int]) -> str:
        if pid is not None and pid == speaker_id:
            return "You"
        return people.get(pid, "Someone") if pid is not None else "Home"

    lines: list[str] = []
    prefs = sorted(session.exec(select(Preference)).all(), key=lambda p: (-abs(p.liking), -p.created_at.timestamp()))
    rules = list(session.exec(select(DietRule)).all())
    qualities = list(session.exec(select(QualityWant)).all())
    styles = list(session.exec(select(CategoryStyle)).all())
    facts = list(session.exec(select(PersonFact).order_by(PersonFact.id)).all())
    settings = get_settings()
    learned = sorted(learned_tastes(session, half_life_days=settings.learned_half_life_days,
                                    said_half_life_days=settings.preference_half_life_days),
                     key=lambda item: -abs(item.score))
    for pid in subjects:
        name = who(pid)
        you = name == "You"
        mine = [r for r in rules if r.person_id == pid]
        if mine and sign != 1:
            lines.append(f"{name}: " + "; ".join(rule_text(r) + (" (strict)" if r.strict and not r.rule.startswith("avoid:")
                                                                  else "") for r in mine) + ".")
        about = [f.fact for f in facts if f.person_id == pid]
        if about and pid is not None and sign is None:
            lines.append(f"About {'you' if you else name}: " + "; ".join(about) + ".")
        parts, nobody = [], []
        for pref in (p for p in prefs if p.person_id == pid):
            if sign is not None and (pref.liking > 0) != (sign > 0):
                continue
            about = _product_name(session, pref.product_id) or pref.brand or pref.category
            verb = LIKINGS[pref.liking]
            verb = _YOU_VERBS[verb] if you else verb
            old = _product_name(session, pref.replaces_product_id) or pref.replaces_brand
            note = f" ({pref.note})" if pref.note else ""
            if old and pref.liking > 0:
                text = f"{'prefer' if you else 'prefers'} {about} over {old} ({pref.created_at:%b %Y})"
            elif pid is None and pref.liking == -1:
                nobody.append(f"{about}{note}")  # "nobody here likes", not "everyone doesn't like"
                continue
            else:
                text = f"{verb} {about}{note}"
            parts.append(text)
        if parts:
            lines.append(f"{'Everyone' if pid is None else name} " + "; ".join(parts) + ".")
        if nobody:
            lines.append("Nobody here likes " + "; ".join(nobody) + ".")
        wants = [q for q in qualities if q.person_id == pid and (sign is None or (q.want > 0) == (sign > 0))]
        if wants:
            look, avoid = ("look for", "avoid") if you else ("looks for", "avoids")
            lines.append(f"{'Everyone' if pid is None else name} " + "; ".join(
                f"{look if q.want > 0 else avoid} {q.quality}" + (f" ({q.category})" if q.category else "")
                for q in wants) + ".")
        spend = [s for s in styles if s.person_id == pid and s.style != "balanced"]
        if spend and sign is None:
            lines.append(f"{name}: " + ", ".join(f"the {s.style} {s.category}" for s in spend) + ".")
        for item in [i for i in learned if i.person_id == pid][:3]:
            if sign is not None and (item.score > 0) != (sign > 0):
                continue
            about = item.brand or _product_name(session, item.product_id) or "it"
            where = f" ({item.category})" if item.category else ""
            if item.kind == "bought":
                lines.append(f"{name} usually {'buy' if you else 'buys'} {about}{where}.")
            elif item.kind == "switched":
                lines.append(f"{name} tried {about}{where} once and went for other brands since.")
    kept, size = [], 0
    for line in dict.fromkeys(lines):
        if size + len(line) + 1 > max_chars:
            break
        kept.append(line)
        size += len(line) + 1
    return kept
