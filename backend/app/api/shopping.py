"""The shopping list: one list for the household. Each entry can say whose it is (`for_id`,
"Juice (for Prateek)"); adding new stock of a product ticks its entry off by itself (for a
personal product, only that person's entry and entries for everyone)."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.api.schemas import ShoppingCreate, ShoppingRead
from app.db.models import Person, Product, ShoppingItem, utcnow
from app.db.session import get_session
from app.inventory.service import shopping_label

router = APIRouter(prefix="/shopping", tags=["shopping"])


def _get(session: Session, entry_id: int) -> ShoppingItem:
    entry = session.get(ShoppingItem, entry_id)
    if entry is None:
        raise HTTPException(404, "No such shopping entry")
    return entry


def _read(session: Session, entry: ShoppingItem) -> ShoppingRead:
    whose: Optional[Person] = session.get(Person, entry.for_id) if entry.for_id is not None else None
    return ShoppingRead.model_validate(entry).model_copy(
        update={"for_name": whose.name if whose else None, "label": shopping_label(entry, whose)})


@router.get("", response_model=list[ShoppingRead])
def list_shopping(include_done: bool = False, for_id: Optional[int] = None,
                  session: Session = Depends(get_session)):
    """The list. `for_id`: only that person's entries and those for everyone."""
    query = select(ShoppingItem)
    if not include_done:
        query = query.where(col(ShoppingItem.done_at).is_(None))
    if for_id is not None:
        query = query.where((ShoppingItem.for_id == for_id) | col(ShoppingItem.for_id).is_(None))
    entries = session.exec(query.order_by(col(ShoppingItem.done_at).is_not(None), func.lower(ShoppingItem.name)))
    return [_read(session, e) for e in entries.all()]


@router.post("", response_model=ShoppingRead, status_code=201)
def add_shopping(body: ShoppingCreate, response: Response, session: Session = Depends(get_session)):
    """Add a product (by id) or free text, for someone (`for_id`) or everyone. A product already on
    the list is not added twice (a personal product: once per person)."""
    for person_id in (body.person_id, body.for_id):
        if person_id is not None and session.get(Person, person_id) is None:
            raise HTTPException(404, "Person not found")
    if body.product_id is not None:
        product = session.get(Product, body.product_id)
        if product is None:
            raise HTTPException(404, "Product not found")
        query = select(ShoppingItem).where(ShoppingItem.product_id == product.id, col(ShoppingItem.done_at).is_(None))
        if product.personal and body.for_id is not None:
            query = query.where((ShoppingItem.for_id == body.for_id) | col(ShoppingItem.for_id).is_(None))
        existing = session.exec(query).first()
        if existing:
            response.status_code = 200
            return _read(session, existing)
        name = product.name if not product.brand else f"{product.brand} {product.name}"
    elif body.name and body.name.strip():
        name = " ".join(body.name.split())
    else:
        raise HTTPException(422, "Give a product_id or a name")
    entry = ShoppingItem(product_id=body.product_id, name=name, quantity_note=body.quantity_note,
                         added_by=body.person_id, for_id=body.for_id)
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return _read(session, entry)


@router.post("/{entry_id}/done", response_model=ShoppingRead)
def tick_off(entry_id: int, session: Session = Depends(get_session)):
    entry = _get(session, entry_id)
    if entry.done_at is None:
        entry.done_at = utcnow()
        session.add(entry)
        session.commit()
        session.refresh(entry)
    return _read(session, entry)


@router.delete("/{entry_id}", status_code=204)
def remove(entry_id: int, session: Session = Depends(get_session)):
    session.delete(_get(session, entry_id))
    session.commit()
