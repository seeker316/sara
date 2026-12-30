from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, col, select

from app.api.schemas import (
    ExpiringLot,
    FinishRequest,
    InventoryItem,
    LotCreate,
    OwnerStock,
    LotRead,
    RemainingRequest,
    UseRequest,
    UseResultRead,
)
from app.commands.understand import display_name
from app.db.models import Person, Product, StockLot, Store
from app.config import get_settings
from app.db.session import get_session
from app.inventory import service
from app.inventory.units import format_quantity
from app.prefs.service import maybe_ask

router = APIRouter(prefix="/inventory", tags=["inventory"])


def _ask_if_finished(session: Session, product: Product, lots: list[StockLot],
                     person_id: Optional[int]) -> Optional[str]:
    """When this emptied the first pack of something new (a tap on "Finished", or "−" down to
    zero): ask once how it was. The question waits in GET /preferences/questions."""
    emptied = [lot for lot in lots if lot.finished_at is not None]
    if not emptied or not get_settings().ask_after_trying:
        return None
    question = maybe_ask(session, product, emptied[0].owner_id or person_id)
    if question is None:
        return None
    session.commit()
    return f"How did you like the new {display_name(product)}?"


def lot_read(lot: StockLot, product: Product) -> LotRead:
    data = LotRead.model_validate(lot)
    data.remaining_display = format_quantity(lot.remaining, product.base_unit)
    return data


def _get_lot(session: Session, lot_id: int) -> tuple[StockLot, Product]:
    lot = session.get(StockLot, lot_id)
    if lot is None:
        raise HTTPException(404, "Stock item not found")
    return lot, session.get(Product, lot.product_id)


def _check_refs(session: Session, person_id: Optional[int] = None, store_id: Optional[int] = None) -> None:
    if person_id is not None and session.get(Person, person_id) is None:
        raise HTTPException(404, "Person not found")
    if store_id is not None and session.get(Store, store_id) is None:
        raise HTTPException(404, "Store not found")


@router.get("", response_model=list[InventoryItem])
def get_inventory(session: Session = Depends(get_session)):
    """What's in stock now, one line per product. Personal products also list each person's stock."""
    by_owner = service.stock_by_owner(session)
    names = {p.id: p.name for p in session.exec(select(Person)).all()}

    def owners(product: Product) -> list[OwnerStock]:
        per = by_owner.get(product.id, {})
        return sorted((OwnerStock(owner_id=owner_id, owner=names.get(owner_id), remaining=amount,
                                  remaining_display=format_quantity(amount, product.base_unit))
                       for owner_id, amount in per.items()), key=lambda o: (o.owner is None, o.owner or ""))

    return [
        InventoryItem(
            product_id=line.product.id,
            name=line.product.name,
            brand=line.product.brand,
            category=line.product.category,
            base_unit=line.product.base_unit,
            remaining=line.remaining,
            remaining_display=format_quantity(line.remaining, line.product.base_unit),
            active_lots=line.active_lots,
            oldest_purchase=line.oldest_purchase,
            next_expiry=line.next_expiry,
            on_shopping_list=line.on_shopping_list,
            personal=line.product.personal,
            owners=owners(line.product) if line.product.personal else [],
        )
        for line in service.inventory_summary(session)
    ]


@router.get("/expiring", response_model=list[ExpiringLot])
def get_expiring(days: int = Query(5, ge=0, le=365), session: Session = Depends(get_session)):
    """Use these first: stock expiring within `days` (or already expired), soonest first."""
    today = date.today()
    return [
        ExpiringLot(lot_id=lot.id, product_id=product.id, name=product.name, brand=product.brand,
                    remaining_display=format_quantity(lot.remaining, product.base_unit),
                    expires_on=lot.expires_on, days_left=(lot.expires_on - today).days)
        for lot, product in service.expiring_lots(session, days, today)
    ]


@router.post("/products/{product_id}/use", response_model=UseResultRead)
def use_product(product_id: int, body: UseRequest, session: Session = Depends(get_session)):
    """Use some of a product; whatever expires first is taken first. Handy for a "−" button."""
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(404, "Product not found")
    _check_refs(session, body.person_id)
    _check_refs(session, body.owner_id)
    result = service.use_product(session, product, body.amount, body.unit,
                                 person_id=body.person_id, note=body.note,
                                 owner_id=service.ANY_OWNER if body.owner_id is None else body.owner_id)
    question = _ask_if_finished(session, product, result.lots, body.person_id)
    return UseResultRead(used=result.used, used_display=format_quantity(result.used, product.base_unit),
                         short=result.short, lots=[lot_read(lot, product) for lot in result.lots],
                         question=question)


@router.get("/lots", response_model=list[LotRead])
def list_lots(
    product_id: Optional[int] = None,
    active: bool = True,
    session: Session = Depends(get_session),
):
    query = select(StockLot, Product).join(Product, StockLot.product_id == Product.id)
    if product_id is not None:
        query = query.where(StockLot.product_id == product_id)
    if active:
        query = query.where(col(StockLot.finished_at).is_(None))
    rows = session.exec(query.order_by(col(StockLot.purchased_at).desc())).all()
    return [lot_read(lot, product) for lot, product in rows]


@router.post("/lots", response_model=LotRead, status_code=201)
def add_stock(body: LotCreate, session: Session = Depends(get_session)):
    """Record a purchase (manual for now; photo intake comes in step 3)."""
    product = session.get(Product, body.product_id)
    if product is None:
        raise HTTPException(404, "Product not found")
    _check_refs(session, body.person_id, body.store_id)
    _check_refs(session, body.owner_id)
    if body.owner_id is not None and not product.personal:
        raise HTTPException(422, f"{product.name} is shared; mark it personal to give stock an owner")
    lot = service.add_lot(
        session, product, body.amount, body.unit,
        store_id=body.store_id, purchased_at=body.purchased_at, expires_on=body.expires_on,
        person_id=body.person_id, owner_id=body.owner_id, note=body.note,
    )
    return lot_read(lot, product)


@router.post("/lots/{lot_id}/use", response_model=LotRead)
def use_stock(lot_id: int, body: UseRequest, session: Session = Depends(get_session)):
    lot, product = _get_lot(session, lot_id)
    _check_refs(session, body.person_id)
    lot = service.record_use(session, lot, product, body.amount, body.unit,
                             person_id=body.person_id, note=body.note)
    _ask_if_finished(session, product, [lot], body.person_id)
    return lot_read(lot, product)


@router.post("/lots/{lot_id}/remaining", response_model=LotRead)
def correct_remaining(lot_id: int, body: RemainingRequest, session: Session = Depends(get_session)):
    """Say how much is left: {"fraction": 0.5} for half, or an amount with a unit."""
    lot, product = _get_lot(session, lot_id)
    _check_refs(session, body.person_id)
    lot = service.set_remaining(session, lot, product, fraction=body.fraction, amount=body.amount,
                                unit=body.unit, person_id=body.person_id, note=body.note)
    _ask_if_finished(session, product, [lot], body.person_id)
    return lot_read(lot, product)


@router.post("/lots/{lot_id}/finish", response_model=LotRead)
def finish_stock(lot_id: int, body: FinishRequest, session: Session = Depends(get_session)):
    lot, product = _get_lot(session, lot_id)
    _check_refs(session, body.person_id)
    lot = service.finish(session, lot, person_id=body.person_id, note=body.note)
    _ask_if_finished(session, product, [lot], body.person_id)
    return lot_read(lot, product)
