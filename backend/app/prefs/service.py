"""Likes and dislikes, and what they mean for choosing a product.

A preference is about one product, a brand, or a category; by one person or by everyone. When
choosing for someone, their own preferences and everyone's count. When choosing for the whole
home, everyone's and each person's count: a product someone hates is not bought for all.

    liking  -2 hate   -1 don't like   1 like   2 love
"""

import re
from dataclasses import dataclass, field
from typing import Optional

from sqlmodel import Session, select

from app.db.models import Person, Preference, Product

LIKINGS = {-2: "hates", -1: "doesn't like", 1: "likes", 2: "loves"}


def _words(text: Optional[str]) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 1}


@dataclass
class Opinion:
    liking: Optional[float] = None  # the strongest that applies (product over brand over category)
    blocked: bool = False  # someone it's for dislikes it: don't pick it
    why: list[str] = field(default_factory=list)  # "Prateek doesn't like Colgate"


def _who(session: Session, person_id: Optional[int]) -> str:
    if person_id is None:
        return "Everyone"
    person = session.get(Person, person_id)
    return person.name if person else "Someone"


def _about(session: Session, pref: Preference) -> str:
    if pref.product_id:
        product = session.get(Product, pref.product_id)
        if product:
            return f"{product.brand} {product.name}" if product.brand else product.name
    return pref.brand or pref.category or "it"


def relevant(session: Session, person_id: Optional[int]) -> list[Preference]:
    """Preferences that count when buying for this person (None: for the whole home)."""
    rows = session.exec(select(Preference)).all()
    if person_id is None:
        return list(rows)
    return [p for p in rows if p.person_id in (None, person_id)]


def judge(session: Session, prefs: list[Preference], *, product: Optional[Product] = None,
          brand: Optional[str] = None, name: Optional[str] = None, category: Optional[str] = None) -> Opinion:
    """What the preferences say about buying this: one of our products, or an app's product
    known only by its brand and name."""
    brand = brand or (product.brand if product else None)
    category = category or (product.category if product else None)
    said = _words(name) | _words(product.name if product else None) | _words(brand)
    levels: dict[int, list[Preference]] = {0: [], 1: [], 2: []}  # 0 product, 1 brand, 2 category
    for pref in prefs:
        if pref.product_id is not None:
            target = session.get(Product, pref.product_id)
            if target is None:
                continue
            same = product is not None and target.id == product.id
            # an app's product that names the same brand and every word of ours
            looks_same = product is None and bool(said) and _words(target.name) <= said and (
                not target.brand or _words(target.brand) <= said)
            if same or looks_same:
                levels[0].append(pref)
        elif pref.brand:
            if (brand and pref.brand.lower() == brand.lower()) or (_words(pref.brand) and _words(pref.brand) <= said):
                levels[1].append(pref)
        elif pref.category and category and pref.category.lower() == category.lower():
            levels[2].append(pref)
    opinion = Opinion()
    for level in (0, 1, 2):
        found = levels[level]
        if not found:
            continue
        if opinion.liking is None:
            opinion.liking = min(p.liking for p in found) if any(p.liking < 0 for p in found) \
                else max(p.liking for p in found)
        for pref in found:
            if pref.liking < 0 and level < 2:
                opinion.blocked = True
            opinion.why.append(f"{_who(session, pref.person_id)} {LIKINGS.get(pref.liking, 'rated')} "
                               f"{_about(session, pref)}" + (f" ({pref.note})" if pref.note else ""))
    return opinion


class PreferenceError(ValueError):
    pass


def save_preference(session: Session, *, liking: int, person_id: Optional[int] = None,
                    product_id: Optional[int] = None, brand: Optional[str] = None, category: Optional[str] = None,
                    note: Optional[str] = None, replaces_product_id: Optional[int] = None,
                    source: str = "manual") -> tuple[Preference, list[Preference]]:
    """Add a preference, replacing the same person's earlier one about the same thing. Returns
    it and the ones it replaced (deleted, not committed)."""
    brand = " ".join((brand or "").split()) or None
    category = (category or "").strip().lower() or None
    if liking not in LIKINGS:
        raise PreferenceError("liking must be -2, -1, 1 or 2")
    if sum(x is not None for x in (product_id, brand, category)) != 1:
        raise PreferenceError("Say what it is about: one of product_id, brand or category")
    if person_id is not None and session.get(Person, person_id) is None:
        raise PreferenceError("No such person")
    for wanted in (product_id, replaces_product_id):
        if wanted is not None and session.get(Product, wanted) is None:
            raise PreferenceError("No such product")
    same_person = [p for p in session.exec(select(Preference)).all() if p.person_id == person_id]
    replaced = [old for old in same_person
                if (product_id and old.product_id == product_id)
                or (brand and old.brand and old.brand.lower() == brand.lower())
                or (category and old.category == category)]
    for old in replaced:
        session.delete(old)
    pref = Preference(person_id=person_id, product_id=product_id, brand=brand, category=category, liking=liking,
                      note=(note or "").strip() or None, replaces_product_id=replaces_product_id, source=source)
    session.add(pref)
    session.flush()
    return pref, replaced
