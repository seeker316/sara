"""Tastes: likes and dislikes, diet rules and allergies, wanted qualities, how to spend per
category, and "how did you like it?" questions.

The shopping planner never picks something that breaks a diet rule or that someone it's for
hates; it prefers what they like over a slightly cheaper product (app.prefs.score). SARA also
learns by itself from what is bought and swapped (include_learned=true shows it)."""

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlmodel import Session, col, select

from app.config import get_settings
from app.context.builder import preference_lines
from app.people import called
from app.db.models import (CategoryStyle, DietRule, Person, Preference, Product, QualityWant, TasteQuestion,
                           utcnow)
from app.db.session import get_session
from app.prefs.learn import learned_tastes
from app.prefs.score import LIKINGS, rule_text
from app.prefs.service import (PreferenceError, answer_question, save_preference, save_quality, save_rule,
                               save_style)

router = APIRouter(prefix="/preferences", tags=["preferences"])


def _error(exc: PreferenceError) -> HTTPException:
    return HTTPException(404 if str(exc).startswith("No such") else 422, str(exc))


def _name(session: Session, person_id: Optional[int]) -> Optional[str]:
    """How SARA says their name in these texts (first name, unless two share it)."""
    person = session.get(Person, person_id) if person_id is not None else None
    return called(person) if person else None


# ---------- likes and dislikes ----------

class PreferenceCreate(BaseModel):
    person_id: Optional[int] = Field(None, description="Whose it is; empty: everyone's")
    product_id: Optional[int] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    liking: int = Field(description="-2 hate, -1 don't like, 1 like, 2 love")
    note: Optional[str] = None
    replaces_product_id: Optional[int] = Field(None, description="'The new one is better than this one'")
    replaces_brand: Optional[str] = Field(None, description="'Better than this brand'")
    question_id: Optional[int] = Field(None, description="The 'how did you like it?' question this answers")

    @field_validator("liking")
    @classmethod
    def _liking(cls, value: int) -> int:
        if value not in LIKINGS:
            raise ValueError("liking must be -2, -1, 1 or 2")
        return value


class PreferenceRead(BaseModel):
    id: Optional[int]  # None for what SARA learned (not stored as such)
    person_id: Optional[int]
    person_name: Optional[str]
    product_id: Optional[int]
    product_name: Optional[str]
    brand: Optional[str]
    category: Optional[str]
    liking: float
    note: Optional[str]
    replaces_product_id: Optional[int] = None
    replaces_brand: Optional[str] = None
    source: str
    learned: bool = False
    text: str  # "Prateek doesn't like Colgate Strong (too minty)"
    created_at: Optional[datetime] = None


def _product_name(product: Optional[Product]) -> Optional[str]:
    if product is None:
        return None
    return f"{product.brand} {product.name}" if product.brand else product.name


def describe(session: Session, pref: Preference) -> PreferenceRead:
    person_name = _name(session, pref.person_id)
    product_name = _product_name(session.get(Product, pref.product_id) if pref.product_id else None)
    about = product_name or pref.brand or pref.category or "it"
    text = f"{person_name or 'Everyone'} {LIKINGS[pref.liking]} {about}"
    old = _product_name(session.get(Product, pref.replaces_product_id)) if pref.replaces_product_id else None
    if old or pref.replaces_brand:
        text += f", over {old or pref.replaces_brand}"
    if pref.note:
        text += f" ({pref.note})"
    return PreferenceRead(id=pref.id, person_id=pref.person_id, person_name=person_name,
                          product_id=pref.product_id, product_name=product_name, brand=pref.brand,
                          category=pref.category, liking=pref.liking, note=pref.note,
                          replaces_product_id=pref.replaces_product_id, replaces_brand=pref.replaces_brand,
                          source=pref.source, text=text, created_at=pref.created_at)


@router.get("", response_model=list[PreferenceRead])
def list_preferences(person_id: Optional[int] = None, product_id: Optional[int] = None,
                     include_learned: bool = False, session: Session = Depends(get_session)):
    """What was said, newest first; with include_learned, also what SARA worked out by itself
    (bought again and again, swapped, "better than"), strongest first."""
    query = select(Preference).order_by(col(Preference.created_at).desc())
    if person_id is not None:
        query = query.where(Preference.person_id == person_id)
    if product_id is not None:
        query = query.where(Preference.product_id == product_id)
    rows = [describe(session, p) for p in session.exec(query).all()]
    if include_learned:
        settings = get_settings()
        for item in sorted(learned_tastes(session, half_life_days=settings.learned_half_life_days,
                                          said_half_life_days=settings.preference_half_life_days),
                           key=lambda i: -abs(i.score)):
            if person_id is not None and item.person_id != person_id:
                continue
            if product_id is not None and item.product_id != product_id:
                continue
            product_name = _product_name(session.get(Product, item.product_id)) if item.product_id else None
            about = product_name or item.brand or "it"
            who = _name(session, item.person_id) or "Home"
            rows.append(PreferenceRead(id=None, person_id=item.person_id, person_name=_name(session, item.person_id),
                                       product_id=item.product_id, product_name=product_name, brand=item.brand,
                                       category=item.category, liking=round(item.score, 2), note=item.why,
                                       source=item.kind, learned=True, text=f"{who}: {about} {item.why}"))
    return rows


@router.post("", response_model=PreferenceRead, status_code=201)
def add_preference(body: PreferenceCreate, session: Session = Depends(get_session)):
    """Add one, replacing the same person's earlier preference about the same thing. With
    question_id: the answer to "how did you like it?" (the product comes from the question)."""
    fields = body.model_dump(exclude={"question_id"})
    question = None
    if body.question_id is not None:
        question = session.get(TasteQuestion, body.question_id)
        if question is None:
            raise HTTPException(404, "No such question")
        if not (body.product_id or body.brand or body.category):
            fields["product_id"] = question.product_id
        if body.person_id is None:
            fields["person_id"] = question.person_id
    try:
        pref, _ = save_preference(session, source="asked" if question else "manual", **fields)
    except PreferenceError as exc:
        raise _error(exc) from exc
    if question is not None:
        answer_question(session, question, pref)
    session.commit()
    session.refresh(pref)
    return describe(session, pref)


@router.delete("/{preference_id}", status_code=204)
def delete_preference(preference_id: int, session: Session = Depends(get_session)):
    pref = session.get(Preference, preference_id)
    if pref is None:
        raise HTTPException(404, "No such preference")
    for question in session.exec(select(TasteQuestion).where(TasteQuestion.preference_id == pref.id)).all():
        question.preference_id = None
        session.add(question)
    session.delete(pref)
    session.commit()
    return Response(status_code=204)


# ---------- diet rules and allergies ----------

class RuleCreate(BaseModel):
    person_id: Optional[int] = Field(None, description="Whose rule; empty: the whole home")
    rule: str = Field(description="vegetarian, vegan, eggless, jain, or avoid:<ingredient> (avoid:peanuts)")
    strict: bool = Field(False, description="An allergy: leave out anything that can't be confirmed safe")
    note: Optional[str] = None


class RuleRead(BaseModel):
    id: int
    person_id: Optional[int]
    person_name: Optional[str]
    rule: str
    strict: bool
    note: Optional[str]
    text: str  # "Raj: allergic to peanuts"
    created_at: datetime


def _rule_read(session: Session, row: DietRule) -> RuleRead:
    name = _name(session, row.person_id)
    return RuleRead(id=row.id, person_id=row.person_id, person_name=name, rule=row.rule, strict=row.strict,
                    note=row.note, text=f"{name or 'Everyone'}: {rule_text(row)}", created_at=row.created_at)


@router.get("/rules", response_model=list[RuleRead])
def list_rules(person_id: Optional[int] = None, session: Session = Depends(get_session)):
    rows = session.exec(select(DietRule).order_by(DietRule.created_at)).all()
    return [_rule_read(session, r) for r in rows if person_id is None or r.person_id == person_id]


@router.post("/rules", response_model=RuleRead, status_code=201)
def add_rule(body: RuleCreate, session: Session = Depends(get_session)):
    try:
        row, _ = save_rule(session, **body.model_dump())
    except PreferenceError as exc:
        raise _error(exc) from exc
    session.commit()
    session.refresh(row)
    return _rule_read(session, row)


@router.delete("/rules/{rule_id}", status_code=204)
def delete_rule(rule_id: int, session: Session = Depends(get_session)):
    return _delete(session, DietRule, rule_id, "No such rule")


# ---------- qualities ----------

class QualityCreate(BaseModel):
    person_id: Optional[int] = None
    quality: str = Field(description="low sugar, organic, full cream, ...")
    want: int = Field(1, description="1 look for it, -1 avoid it")
    category: Optional[str] = Field(None, description="Only for this category; empty: anything")


class QualityRead(BaseModel):
    id: int
    person_id: Optional[int]
    person_name: Optional[str]
    quality: str
    want: int
    category: Optional[str]
    created_at: datetime


def _quality_read(session: Session, row: QualityWant) -> QualityRead:
    return QualityRead(id=row.id, person_id=row.person_id, person_name=_name(session, row.person_id),
                       quality=row.quality, want=row.want, category=row.category, created_at=row.created_at)


@router.get("/qualities", response_model=list[QualityRead])
def list_qualities(person_id: Optional[int] = None, session: Session = Depends(get_session)):
    rows = session.exec(select(QualityWant).order_by(QualityWant.created_at)).all()
    return [_quality_read(session, r) for r in rows if person_id is None or r.person_id == person_id]


@router.post("/qualities", response_model=QualityRead, status_code=201)
def add_quality(body: QualityCreate, session: Session = Depends(get_session)):
    try:
        row, _ = save_quality(session, **body.model_dump())
    except PreferenceError as exc:
        raise _error(exc) from exc
    session.commit()
    session.refresh(row)
    return _quality_read(session, row)


@router.delete("/qualities/{quality_id}", status_code=204)
def delete_quality(quality_id: int, session: Session = Depends(get_session)):
    return _delete(session, QualityWant, quality_id, "No such quality")


# ---------- how to spend ----------

class StyleSet(BaseModel):
    person_id: Optional[int] = None
    category: str
    style: str = Field(description="cheapest, balanced or best")


class StyleRead(BaseModel):
    id: int
    person_id: Optional[int]
    person_name: Optional[str]
    category: str
    style: str
    created_at: datetime


def _style_read(session: Session, row: CategoryStyle) -> StyleRead:
    return StyleRead(id=row.id, person_id=row.person_id, person_name=_name(session, row.person_id),
                     category=row.category, style=row.style, created_at=row.created_at)


@router.get("/styles", response_model=list[StyleRead])
def list_styles(session: Session = Depends(get_session)):
    return [_style_read(session, r) for r in session.exec(select(CategoryStyle).order_by(CategoryStyle.category)).all()]


@router.put("/styles", response_model=StyleRead)
def set_style(body: StyleSet, session: Session = Depends(get_session)):
    """How to spend on a category (replaces the earlier one); "balanced" is the default."""
    try:
        row, _ = save_style(session, **body.model_dump())
    except PreferenceError as exc:
        raise _error(exc) from exc
    session.commit()
    session.refresh(row)
    return _style_read(session, row)


@router.delete("/styles/{style_id}", status_code=204)
def delete_style(style_id: int, session: Session = Depends(get_session)):
    return _delete(session, CategoryStyle, style_id, "No such style")


def _delete(session: Session, table, row_id: int, missing: str) -> Response:
    row = session.get(table, row_id)
    if row is None:
        raise HTTPException(404, missing)
    session.delete(row)
    session.commit()
    return Response(status_code=204)


# ---------- "how did you like it?" ----------

class QuestionRead(BaseModel):
    id: int
    product_id: int
    product_name: str
    person_id: Optional[int]
    person_name: Optional[str]
    question: str  # "How did you like the new Colgate Toothpaste?"
    asked_at: datetime


@router.get("/questions", response_model=list[QuestionRead])
def list_questions(person_id: Optional[int] = None, session: Session = Depends(get_session)):
    """Questions not answered yet, newest first, for a card on the screen. Answer with POST
    /preferences and question_id; DELETE to skip one."""
    rows = session.exec(select(TasteQuestion).where(col(TasteQuestion.answered_at).is_(None))
                        .order_by(col(TasteQuestion.id).desc())).all()
    out = []
    for row in rows:
        if person_id is not None and row.person_id not in (None, person_id):
            continue
        name = _product_name(session.get(Product, row.product_id)) or "it"
        out.append(QuestionRead(id=row.id, product_id=row.product_id, product_name=name, person_id=row.person_id,
                                person_name=_name(session, row.person_id),
                                question=f"How did you like the new {name}?", asked_at=row.asked_at))
    return out


@router.delete("/questions/{question_id}", status_code=204)
def skip_question(question_id: int, session: Session = Depends(get_session)):
    """Skip: it won't be asked again."""
    row = session.get(TasteQuestion, question_id)
    if row is None:
        raise HTTPException(404, "No such question")
    row.answered_at = row.answered_at or utcnow()
    session.add(row)
    session.commit()
    return Response(status_code=204)


# ---------- in a few lines ----------

class Summary(BaseModel):
    lines: list[str]
    text: str


@router.get("/summary", response_model=Summary)
def summary(person_id: Optional[int] = None, max_chars: int = 600, session: Session = Depends(get_session)):
    """What SARA knows about tastes in a few short lines (for prompts and the screen):
    that person and the home, or everyone."""
    if person_id is not None and session.get(Person, person_id) is None:
        raise HTTPException(404, "No such person")
    lines = preference_lines(session, person_id, max_chars=max(80, min(max_chars, 4000)))
    return Summary(lines=lines, text="\n".join(lines))

