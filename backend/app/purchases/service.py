"""Recording purchases.

A bill-level discount (or tax added on top) is shared over the priced lines in proportion to
their line totals, so each line's `paid` is what it really cost and its price per gram, ml or
piece compares fairly with other stores. Delivery and similar charges stay on the purchase:
they belong to the order, not to any one product.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlmodel import Session

from app.db.models import BaseUnit, Product, Purchase, PurchaseLine, StockLot


@dataclass
class PurchaseEntry:
    description: str
    product: Optional[Product] = None
    lot: Optional[StockLot] = None
    quantity: Optional[float] = None  # base units
    base_unit: Optional[BaseUnit] = None
    line_total: Optional[float] = None
    category: Optional[str] = None
    added_to_stock: bool = True


def share_out(line_totals: list[Optional[float]], discount: float, tax: float) -> list[Optional[float]]:
    """What each line really cost after the bill-level discount and tax: share_out([100, 300], 40, 0)
    -> [90, 270]. Lines without a price stay None."""
    priced = sum(t for t in line_totals if t is not None)
    factor = (priced - discount + tax) / priced if priced > 0 else 1.0
    return [round(t * factor, 2) if t is not None else None for t in line_totals]


def record_purchase(
    session: Session,
    entries: list[PurchaseEntry],
    *,
    purchased_at: datetime,
    store_id: Optional[int] = None,
    person_id: Optional[int] = None,
    draft_id: Optional[int] = None,
    source: str = "bill",
    bill_number: Optional[str] = None,
    discount: float = 0,
    tax: float = 0,
    charges: Optional[list[dict]] = None,
    total: Optional[float] = None,
    note: Optional[str] = None,
) -> Purchase:
    """Save a purchase and its lines (no commit). Without a printed total, the total is worked out."""
    charges = charges or []
    charges_sum = round(sum(c["amount"] for c in charges), 2)
    totals = [e.line_total for e in entries]
    items_total = round(sum(t for t in totals if t is not None), 2) if any(t is not None for t in totals) else None
    if total is None and items_total is not None:
        total = round(items_total - discount + tax + charges_sum, 2)
    purchase = Purchase(
        store_id=store_id, person_id=person_id, draft_id=draft_id, purchased_at=purchased_at, source=source,
        bill_number=bill_number, items_total=items_total, discount=discount, tax=tax, charges=charges_sum,
        charges_detail=json.dumps(charges) if charges else None, total=total, note=note,
    )
    session.add(purchase)
    session.flush()
    for entry, paid in zip(entries, share_out(totals, discount, tax)):
        unit_price = None
        if paid is not None and entry.quantity:
            unit_price = paid / entry.quantity
        session.add(PurchaseLine(
            purchase_id=purchase.id, product_id=entry.product.id if entry.product else None,
            lot_id=entry.lot.id if entry.lot else None, description=entry.description[:200],
            category=entry.category, quantity=entry.quantity, base_unit=entry.base_unit,
            line_total=entry.line_total, paid=paid, unit_price=unit_price, added_to_stock=entry.added_to_stock,
        ))
    return purchase
