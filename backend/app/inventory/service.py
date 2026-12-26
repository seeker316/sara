"""Stock operations: add a purchase, record use, correct what's left, mark finished."""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlmodel import Session, select

from app.db.models import (
    Product,
    StockEvent,
    StockEventKind,
    StockLot,
    as_utc,
    utcnow,
)
from app.inventory.units import UnitError, convert_to


class StockError(ValueError):
    pass


def add_lot(
    session: Session,
    product: Product,
    amount: float,
    unit: str,
    *,
    store_id: Optional[int] = None,
    purchased_at: Optional[datetime] = None,
    person_id: Optional[int] = None,
    note: Optional[str] = None,
) -> StockLot:
    quantity = convert_to(amount, unit, product.base_unit)
    if quantity <= 0:
        raise UnitError("Quantity must be more than zero")
    now = utcnow()
    lot = StockLot(
        product_id=product.id,
        store_id=store_id,
        quantity=quantity,
        remaining=quantity,
        remaining_at=now,
        purchased_at=as_utc(purchased_at) or now,
    )
    session.add(lot)
    session.flush()
    session.add(
        StockEvent(lot_id=lot.id, kind=StockEventKind.purchase, amount=quantity,
                   person_id=person_id, note=note, at=now)
    )
    session.commit()
    session.refresh(lot)
    return lot


def _require_active(lot: StockLot) -> None:
    if lot.finished_at is not None:
        raise StockError("This item is already marked as finished")


def _apply_remaining(lot: StockLot, new_remaining: float, now: datetime) -> None:
    lot.remaining = max(0.0, min(new_remaining, lot.quantity))
    lot.remaining_at = now
    if lot.remaining < lot.quantity and lot.opened_at is None:
        lot.opened_at = now
    if lot.remaining == 0:
        lot.finished_at = now


def record_use(
    session: Session,
    lot: StockLot,
    product: Product,
    amount: float,
    unit: str,
    *,
    person_id: Optional[int] = None,
    note: Optional[str] = None,
) -> StockLot:
    _require_active(lot)
    used = convert_to(amount, unit, product.base_unit)
    now = utcnow()
    _apply_remaining(lot, lot.remaining - used, now)
    session.add(StockEvent(lot_id=lot.id, kind=StockEventKind.use, amount=used,
                           person_id=person_id, note=note, at=now))
    session.add(lot)
    session.commit()
    session.refresh(lot)
    return lot


def set_remaining(
    session: Session,
    lot: StockLot,
    product: Product,
    *,
    fraction: Optional[float] = None,
    amount: Optional[float] = None,
    unit: Optional[str] = None,
    person_id: Optional[int] = None,
    note: Optional[str] = None,
) -> StockLot:
    """Correct what's left, either as a fraction of the pack (0.5 = half) or an amount."""
    _require_active(lot)
    if (fraction is None) == (amount is None):
        raise StockError("Give either a fraction (e.g. 0.5) or an amount with a unit")
    if fraction is not None:
        if not 0 <= fraction <= 1:
            raise StockError("Fraction must be between 0 and 1")
        new_remaining = lot.quantity * fraction
    else:
        if unit is None:
            raise StockError("An amount needs a unit")
        new_remaining = convert_to(amount, unit, product.base_unit)
    now = utcnow()
    _apply_remaining(lot, new_remaining, now)
    session.add(StockEvent(lot_id=lot.id, kind=StockEventKind.set_remaining,
                           amount=lot.remaining, person_id=person_id, note=note, at=now))
    session.add(lot)
    session.commit()
    session.refresh(lot)
    return lot


def finish(
    session: Session,
    lot: StockLot,
    *,
    person_id: Optional[int] = None,
    note: Optional[str] = None,
) -> StockLot:
    _require_active(lot)
    now = utcnow()
    _apply_remaining(lot, 0.0, now)
    session.add(StockEvent(lot_id=lot.id, kind=StockEventKind.finish,
                           person_id=person_id, note=note, at=now))
    session.add(lot)
    session.commit()
    session.refresh(lot)
    return lot


@dataclass
class InventoryLine:
    product: Product
    remaining: float
    active_lots: int
    oldest_purchase: datetime


def inventory_summary(session: Session) -> list[InventoryLine]:
    """Products currently in stock, with total remaining (last confirmed amounts)."""
    rows = session.exec(
        select(StockLot, Product)
        .join(Product, StockLot.product_id == Product.id)
        .where(StockLot.finished_at.is_(None))
        .order_by(Product.name)
    ).all()
    lines: dict[int, InventoryLine] = {}
    for lot, product in rows:
        line = lines.get(product.id)
        if line is None:
            lines[product.id] = InventoryLine(product, lot.remaining, 1, lot.purchased_at)
        else:
            line.remaining += lot.remaining
            line.active_lots += 1
            line.oldest_purchase = min(line.oldest_purchase, lot.purchased_at)
    return list(lines.values())
