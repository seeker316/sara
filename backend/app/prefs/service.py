"""Saving likes and dislikes, diet rules, wanted qualities and budget styles.

A preference is about one product, a brand or a category; by one person or by everyone (person
empty). How they count when choosing is in app.prefs.score; what SARA learns by itself is in
app.prefs.learn.

    liking  -2 hate   -1 don't like   1 like   2 love
"""

from datetime import timedelta
from typing import Optional

from sqlmodel import Session, col, select

from app.db.models import (CategoryStyle, DietRule, Person, Preference, Product, QualityWant, StockLot,
                           TasteQuestion, as_utc, utcnow)
from app.prefs.score import LIKINGS
from app.prefs.traits import DIETS, ingredient
from app.shops.registry import STYLES

__all__ = ["LIKINGS", "PreferenceError", "save_preference", "save_rule", "save_quality", "save_style",
           "normal_rule", "maybe_ask", "open_question", "answer_question"]


class PreferenceError(ValueError):
    pass


def _check_person(session: Session, person_id: Optional[int]) -> None:
    if person_id is not None and session.get(Person, person_id) is None:
        raise PreferenceError("No such person")


def save_preference(session: Session, *, liking: int, person_id: Optional[int] = None,
                    product_id: Optional[int] = None, brand: Optional[str] = None, category: Optional[str] = None,
                    note: Optional[str] = None, replaces_product_id: Optional[int] = None,
                    replaces_brand: Optional[str] = None, source: str = "manual"
                    ) -> tuple[Preference, list[Preference]]:
    """Add a preference, replacing the same person's earlier one about the same thing. Returns
    it and the ones it replaced (deleted, not committed)."""
    brand = " ".join((brand or "").split()) or None
    replaces_brand = " ".join((replaces_brand or "").split()) or None
    category = (category or "").strip().lower() or None
    if liking not in LIKINGS:
        raise PreferenceError("liking must be -2, -1, 1 or 2")
    if sum(x is not None for x in (product_id, brand, category)) != 1:
        raise PreferenceError("Say what it is about: one of product_id, brand or category")
    _check_person(session, person_id)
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
                      note=(note or "").strip() or None, replaces_product_id=replaces_product_id,
                      replaces_brand=replaces_brand, source=source)
    session.add(pref)
    session.flush()
    return pref, replaced


def normal_rule(rule: str) -> str:
    """"Vegetarian", "veg" -> "vegetarian"; "no peanuts", "avoid:groundnuts" -> "avoid:peanuts"."""
    text = " ".join((rule or "").lower().replace("_", " ").split())
    aliases = {"veg": "vegetarian", "vegetarian": "vegetarian", "pure veg": "vegetarian", "vegan": "vegan",
               "eggless": "eggless", "no egg": "eggless", "no eggs": "eggless", "jain": "jain"}
    if text in aliases:
        return aliases[text]
    for prefix in ("avoid:", "avoid ", "no ", "allergic to ", "allergy:"):
        if text.startswith(prefix):
            what = ingredient(text[len(prefix):])
            if what in ("egg",):
                return "eggless"
            if what:
                return f"avoid:{what}"
    if text and text not in DIETS:
        return f"avoid:{ingredient(text)}"
    if text in DIETS:
        return text
    raise PreferenceError("Say what the rule is: vegetarian, vegan, eggless, jain or avoid:<ingredient>")


def save_rule(session: Session, *, rule: str, person_id: Optional[int] = None, strict: bool = False,
              note: Optional[str] = None, source: str = "manual") -> tuple[DietRule, list[DietRule]]:
    """Add a diet rule, replacing the same person's earlier one (returned, deleted, not committed)."""
    rule = normal_rule(rule)
    _check_person(session, person_id)
    replaced = [r for r in session.exec(select(DietRule).where(DietRule.rule == rule)).all()
                if r.person_id == person_id]
    for old in replaced:
        session.delete(old)
    row = DietRule(person_id=person_id, rule=rule, strict=strict, note=(note or "").strip() or None, source=source)
    session.add(row)
    session.flush()
    return row, replaced


def save_quality(session: Session, *, quality: str, want: int = 1, person_id: Optional[int] = None,
                 category: Optional[str] = None, source: str = "manual") -> tuple[QualityWant, list[QualityWant]]:
    quality = " ".join((quality or "").lower().replace("-", " ").split())
    if not quality:
        raise PreferenceError("Say which quality: low sugar, organic, full cream...")
    if want not in (1, -1):
        raise PreferenceError("want must be 1 (look for it) or -1 (avoid it)")
    category = (category or "").strip().lower() or None
    _check_person(session, person_id)
    replaced = [q for q in session.exec(select(QualityWant).where(QualityWant.quality == quality)).all()
                if q.person_id == person_id and q.category == category]
    for old in replaced:
        session.delete(old)
    row = QualityWant(person_id=person_id, category=category, quality=quality, want=want, source=source)
    session.add(row)
    session.flush()
    return row, replaced


def save_style(session: Session, *, category: str, style: str, person_id: Optional[int] = None,
               source: str = "manual") -> tuple[CategoryStyle, list[CategoryStyle]]:
    style = (style or "").strip().lower()
    category = (category or "").strip().lower()
    if style not in STYLES:
        raise PreferenceError(f"style must be one of {', '.join(STYLES)}")
    if not category:
        raise PreferenceError("Say which category")
    _check_person(session, person_id)
    replaced = [s for s in session.exec(select(CategoryStyle).where(CategoryStyle.category == category)).all()
                if s.person_id == person_id]
    for old in replaced:
        session.delete(old)
    row = CategoryStyle(person_id=person_id, category=category, style=style, source=source)
    session.add(row)
    session.flush()
    return row, replaced


# ---------- "How did you like it?" ----------

def maybe_ask(session: Session, product: Product, person_id: Optional[int]) -> Optional[TasteQuestion]:
    """After the first pack of a new product is finished: ask once how it was. New means tried
    instead of something else: a branded product, when another product of its category was bought
    before it (so plain milk, or everything on SARA's first day, isn't asked about). Not asked
    when someone already said what they think of it or its brand. Not committed."""
    if not product.brand or not product.category:
        return None
    lots = session.exec(select(StockLot).where(StockLot.product_id == product.id)).all()
    if len(lots) != 1 or lots[0].finished_at is None:
        return None
    before = session.exec(select(StockLot, Product).where(StockLot.product_id == Product.id,
                                                          Product.id != product.id,
                                                          Product.category == product.category)).all()
    if not any(as_utc(lot.purchased_at) <= as_utc(lots[0].purchased_at) for lot, _ in before):
        return None
    if session.exec(select(TasteQuestion).where(TasteQuestion.product_id == product.id)).first():
        return None
    for pref in session.exec(select(Preference)).all():
        if pref.product_id == product.id or (pref.brand and product.brand and pref.brand.lower() == product.brand.lower()):
            return None
    question = TasteQuestion(product_id=product.id, person_id=person_id)
    session.add(question)
    session.flush()
    return question


def open_question(session: Session, max_age_seconds: Optional[float] = None,
                  person_id: Optional[int] = None) -> Optional[TasteQuestion]:
    """The newest unanswered question (asked in the last max_age_seconds, if given)."""
    query = select(TasteQuestion).where(col(TasteQuestion.answered_at).is_(None)).order_by(
        col(TasteQuestion.id).desc())
    if max_age_seconds is not None:
        query = query.where(TasteQuestion.asked_at >= utcnow() - timedelta(seconds=max_age_seconds))
    for question in session.exec(query).all():
        if person_id is None or question.person_id in (None, person_id):
            return question
    return None


def answer_question(session: Session, question: TasteQuestion, pref: Preference) -> None:
    question.answered_at = utcnow()
    question.preference_id = pref.id
    session.add(question)
