"""The shopping list. Adding new stock of a product ticks its entry off by itself."""

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.api.schemas import ShoppingCreate, ShoppingRead
from app.db.models import Person, Product, ShoppingItem, utcnow
from app.db.session import get_session

router = APIRouter(prefix="/shopping", tags=["shopping"])


def _get(session: Session, entry_id: int) -> ShoppingItem:
    entry = session.get(ShoppingItem, entry_id)
    if entry is None:
        raise HTTPException(404, "No such shopping entry")
    return entry


@router.get("", response_model=list[ShoppingRead])
def list_shopping(include_done: bool = False, session: Session = Depends(get_session)):
    query = select(ShoppingItem)
    if not include_done:
        query = query.where(col(ShoppingItem.done_at).is_(None))
    return session.exec(query.order_by(col(ShoppingItem.done_at).is_not(None), func.lower(ShoppingItem.name))).all()


@router.post("", response_model=ShoppingRead, status_code=201)
def add_shopping(body: ShoppingCreate, response: Response, session: Session = Depends(get_session)):
    """Add a product (by id) or free text. A product already on the list is not added twice."""
    if body.person_id is not None and session.get(Person, body.person_id) is None:
        raise HTTPException(404, "Person not found")
    if body.product_id is not None:
        product = session.get(Product, body.product_id)
        if product is None:
            raise HTTPException(404, "Product not found")
        existing = session.exec(select(ShoppingItem).where(
            ShoppingItem.product_id == product.id, col(ShoppingItem.done_at).is_(None))).first()
        if existing:
            response.status_code = 200
            return existing
        name = product.name if not product.brand else f"{product.brand} {product.name}"
    elif body.name and body.name.strip():
        name = " ".join(body.name.split())
    else:
        raise HTTPException(422, "Give a product_id or a name")
    entry = ShoppingItem(product_id=body.product_id, name=name, quantity_note=body.quantity_note,
                         added_by=body.person_id)
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


@router.post("/{entry_id}/done", response_model=ShoppingRead)
def tick_off(entry_id: int, session: Session = Depends(get_session)):
    entry = _get(session, entry_id)
    if entry.done_at is None:
        entry.done_at = utcnow()
        session.add(entry)
        session.commit()
        session.refresh(entry)
    return entry


@router.delete("/{entry_id}", status_code=204)
def remove(entry_id: int, session: Session = Depends(get_session)):
    session.delete(_get(session, entry_id))
    session.commit()
