"""Likes and dislikes: of a product, a brand or a category, by one person or everyone.

The shopping planner never picks something a person it's for dislikes, and prefers what they
like over a slightly cheaper product."""

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlmodel import Session, col, select

from app.db.models import Person, Preference, Product
from app.db.session import get_session
from app.prefs.service import LIKINGS, PreferenceError, save_preference

router = APIRouter(prefix="/preferences", tags=["preferences"])


class PreferenceCreate(BaseModel):
    person_id: Optional[int] = Field(None, description="Whose it is; empty: everyone's")
    product_id: Optional[int] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    liking: int = Field(description="-2 hate, -1 don't like, 1 like, 2 love")
    note: Optional[str] = None
    replaces_product_id: Optional[int] = Field(None, description="'The new one is better than this one'")

    @field_validator("liking")
    @classmethod
    def _liking(cls, value: int) -> int:
        if value not in LIKINGS:
            raise ValueError("liking must be -2, -1, 1 or 2")
        return value


class PreferenceRead(BaseModel):
    id: int
    person_id: Optional[int]
    person_name: Optional[str]
    product_id: Optional[int]
    product_name: Optional[str]
    brand: Optional[str]
    category: Optional[str]
    liking: int
    note: Optional[str]
    replaces_product_id: Optional[int]
    source: str
    text: str  # "Prateek doesn't like Colgate Strong (too minty)"
    created_at: datetime


def describe(session: Session, pref: Preference) -> PreferenceRead:
    person = session.get(Person, pref.person_id) if pref.person_id else None
    product = session.get(Product, pref.product_id) if pref.product_id else None
    product_name = (f"{product.brand} {product.name}" if product and product.brand else
                    product.name if product else None)
    about = product_name or pref.brand or pref.category or "it"
    text = f"{person.name if person else 'Everyone'} {LIKINGS[pref.liking]} {about}"
    if pref.replaces_product_id and (old := session.get(Product, pref.replaces_product_id)):
        text += f", over {old.name}"
    if pref.note:
        text += f" ({pref.note})"
    return PreferenceRead(id=pref.id, person_id=pref.person_id, person_name=person.name if person else None,
                          product_id=pref.product_id, product_name=product_name, brand=pref.brand,
                          category=pref.category, liking=pref.liking, note=pref.note,
                          replaces_product_id=pref.replaces_product_id, source=pref.source, text=text,
                          created_at=pref.created_at)


@router.get("", response_model=list[PreferenceRead])
def list_preferences(person_id: Optional[int] = None, product_id: Optional[int] = None,
                     session: Session = Depends(get_session)):
    query = select(Preference).order_by(col(Preference.created_at).desc())
    if person_id is not None:
        query = query.where(Preference.person_id == person_id)
    if product_id is not None:
        query = query.where(Preference.product_id == product_id)
    return [describe(session, p) for p in session.exec(query).all()]


@router.post("", response_model=PreferenceRead, status_code=201)
def add_preference(body: PreferenceCreate, session: Session = Depends(get_session)):
    """Add one, replacing the same person's earlier preference about the same thing."""
    try:
        pref, _ = save_preference(session, source="manual", **body.model_dump())
    except PreferenceError as exc:
        raise HTTPException(404 if str(exc).startswith("No such") else 422, str(exc)) from exc
    session.commit()
    session.refresh(pref)
    return describe(session, pref)


@router.delete("/{preference_id}", status_code=204)
def delete_preference(preference_id: int, session: Session = Depends(get_session)):
    pref = session.get(Preference, preference_id)
    if pref is None:
        raise HTTPException(404, "No such preference")
    session.delete(pref)
    session.commit()
    return Response(status_code=204)
