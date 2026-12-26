"""Purchases, spending reports and prices (where to buy)."""

import json
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app.ai.schema import BillCharge
from app.config import get_settings
from app.db.models import (
    BaseUnit, Draft, DraftItem, Person, PriceNote, Product, Purchase, PurchaseLine, Store, as_utc, utcnow,
)
from app.dataset.archive import Archive
from app.db.session import get_session
from app.ingest import drafts as draft_service
from app.inventory.units import UnitError, format_quantity, format_unit_price, normalize
from app.prices.compare import WhereToBuy, where_to_buy
from app.prices.sources import PriceQuote, PriceSource, get_price_sources
from app.purchases.reports import PERIODS, SpendingReport, period_range, spending, start_of

router = APIRouter(tags=["purchases"])


# ---------- shapes ----------

class PurchaseLineRead(BaseModel):
    id: int
    product_id: Optional[int]
    product_name: Optional[str]
    lot_id: Optional[int]
    description: str
    category: Optional[str]
    quantity: Optional[float]
    base_unit: Optional[BaseUnit]
    quantity_display: Optional[str]
    line_total: Optional[float]
    paid: Optional[float]
    unit_price: Optional[float]
    unit_price_display: Optional[str]
    added_to_stock: bool


class PurchaseRead(BaseModel):
    id: int
    store_id: Optional[int]
    store_name: Optional[str]
    person_id: Optional[int]
    draft_id: Optional[int]
    purchased_at: datetime
    source: str
    bill_number: Optional[str]
    items_total: Optional[float]
    discount: float
    tax: float
    charges: float
    charges_detail: list[BillCharge]
    total: Optional[float]
    note: Optional[str]
    lines: list[PurchaseLineRead]


class ManualLine(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    product_id: Optional[int] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    count: Optional[float] = Field(default=None, ge=0, description="Packs or pieces")
    count_kind: Optional[str] = Field(default=None, pattern="^(piece|package)$")
    package_size: Optional[float] = Field(default=None, ge=0)
    package_unit: Optional[str] = None
    amount: Optional[float] = Field(default=None, ge=0, description="Loose amount, with unit: 0.5 kg, 6 pcs")
    unit: Optional[str] = None
    price: Optional[float] = Field(default=None, ge=0, description="What the line cost in total")
    add_to_stock: bool = True


class ManualPurchase(BaseModel):
    """A purchase without a bill photo, e.g. Rs 40 of coriander from the vendor."""
    store_id: Optional[int] = None
    store_name: Optional[str] = Field(default=None, max_length=80, description="New or known store, by name")
    person_id: Optional[int] = None
    purchased_at: Optional[datetime] = None
    lines: list[ManualLine] = Field(min_length=1)
    discount: float = Field(default=0, ge=0)
    charges: list[BillCharge] = Field(default_factory=list)
    total: Optional[float] = Field(default=None, ge=0, description="Empty = worked out from the lines")
    note: Optional[str] = None


class PriceNoteCreate(BaseModel):
    product_id: int
    store_id: int
    price: float = Field(gt=0)
    amount: float = Field(gt=0, description="How much the price is for, with unit")
    unit: str = Field(description="g, kg, ml, l, pcs ...")
    observed_at: Optional[datetime] = None
    note: Optional[str] = None


# ---------- helpers ----------

def purchase_read(session: Session, purchase: Purchase) -> PurchaseRead:
    lines = session.exec(select(PurchaseLine).where(PurchaseLine.purchase_id == purchase.id)
                         .order_by(PurchaseLine.id)).all()
    names = {p.id: p.name for p in session.exec(
        select(Product).where(col(Product.id).in_({line.product_id for line in lines if line.product_id}))).all()}
    store = session.get(Store, purchase.store_id) if purchase.store_id else None
    return PurchaseRead(
        **purchase.model_dump(exclude={"charges_detail", "created_at"}),
        store_name=store.name if store else None,
        charges_detail=json.loads(purchase.charges_detail) if purchase.charges_detail else [],
        lines=[PurchaseLineRead(
            **line.model_dump(exclude={"purchase_id"}), product_name=names.get(line.product_id),
            quantity_display=format_quantity(line.quantity, line.base_unit) if line.quantity and line.base_unit else None,
            unit_price_display=format_unit_price(line.unit_price, line.base_unit)
            if line.unit_price is not None and line.base_unit else None,
        ) for line in lines],
    )


def _day_range(period: Optional[str], start: Optional[date], end: Optional[date]) -> tuple[date, date]:
    if start or end:
        return start or date(2000, 1, 1), end or date.today()
    try:
        return period_range(period or "month")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _product(session: Session, product_id: int) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(404, "Product not found")
    return product


# ---------- purchases ----------

@router.get("/purchases", response_model=list[PurchaseRead])
def list_purchases(start: Optional[date] = None, end: Optional[date] = None, store_id: Optional[int] = None,
                   limit: int = Query(50, ge=1, le=500), session: Session = Depends(get_session)):
    """Purchases, newest first. start/end are local dates (both included)."""
    query = select(Purchase)
    if start:
        query = query.where(Purchase.purchased_at >= start_of(start))
    if end:
        query = query.where(Purchase.purchased_at < start_of(end + timedelta(days=1)))
    if store_id is not None:
        query = query.where(Purchase.store_id == store_id)
    purchases = session.exec(query.order_by(col(Purchase.purchased_at).desc()).limit(limit)).all()
    return [purchase_read(session, p) for p in purchases]


@router.get("/purchases/{purchase_id}", response_model=PurchaseRead)
def get_purchase(purchase_id: int, session: Session = Depends(get_session)):
    purchase = session.get(Purchase, purchase_id)
    if purchase is None:
        raise HTTPException(404, "Purchase not found")
    return purchase_read(session, purchase)


@router.post("/purchases", response_model=PurchaseRead, status_code=201)
def create_purchase(body: ManualPurchase, session: Session = Depends(get_session)):
    """Record spending typed in by hand. Lines with an amount go into stock too (add_to_stock)."""
    if body.store_id is not None and session.get(Store, body.store_id) is None:
        raise HTTPException(404, "Store not found")
    if body.person_id is not None and session.get(Person, body.person_id) is None:
        raise HTTPException(404, "Person not found")
    draft = Draft(source="manual", store_id=body.store_id, person_id=body.person_id,
                  purchased_at=as_utc(body.purchased_at), notes=body.note,
                  bill_store_name=body.store_name.strip() if body.store_name and body.store_id is None else None,
                  bill_store_kind="local_shop" if body.store_name else None,
                  bill_discount=body.discount or None, bill_total=body.total,
                  bill_charges=json.dumps([c.model_dump() for c in body.charges]) if body.charges else None)
    session.add(draft)
    session.flush()
    for position, line in enumerate(body.lines, start=1):
        if line.product_id is not None and session.get(Product, line.product_id) is None:
            session.rollback()
            raise HTTPException(404, f"Product {line.product_id} not found")
        item = DraftItem(draft_id=draft.id, position=position, origin="user", name=line.name.strip(),
                         brand=line.brand, category=line.category, product_id=line.product_id, price=line.price,
                         count=line.count, count_kind=line.count_kind, package_size=line.package_size,
                         package_unit=line.package_unit, add_to_stock=line.add_to_stock)
        if line.amount is not None:
            try:
                base = normalize(line.amount, line.unit or "pcs")[1]
            except UnitError as exc:
                session.rollback()
                raise HTTPException(422, f"'{line.name}': {exc}") from exc
            if base == BaseUnit.pcs:
                item.count, item.count_kind = line.amount, item.count_kind or "piece"
            else:
                item.estimated_weight, item.weight_unit = line.amount, line.unit
        elif line.add_to_stock and line.count is None:
            item.add_to_stock = False  # no amount given: count the money, leave the stock alone
        session.add(item)
    try:
        settings = get_settings()
        confirmed = draft_service.confirm_draft(session, draft, Archive(settings.dataset_dir), settings.data_dir)
    except draft_service.DraftError as exc:
        raise HTTPException(422, str(exc)) from exc
    return purchase_read(session, confirmed.purchase)


# ---------- spending ----------

@router.get("/spending", response_model=SpendingReport)
def get_spending(period: Optional[str] = Query(None, description=f"One of {', '.join(PERIODS)}; default month"),
                 start: Optional[date] = None, end: Optional[date] = None,
                 top: int = Query(10, ge=1, le=100), session: Session = Depends(get_session)):
    """Spending by store, category, person and day. Give a period, or start/end dates."""
    first, last = _day_range(period, start, end)
    if first > last:
        raise HTTPException(422, "start is after end")
    return spending(session, first, last, top=top)


# ---------- prices ----------

@router.get("/products/{product_id}/prices", response_model=list[PriceQuote])
def product_prices(product_id: int, session: Session = Depends(get_session),
                   sources: list[PriceSource] = Depends(get_price_sources)):
    """Every price seen for a product (bought or noted), newest first."""
    _product(session, product_id)
    quotes = [q for source in sources for q in source.quotes(session, [product_id])]
    return sorted(quotes, key=lambda q: as_utc(q.observed_at), reverse=True)


@router.get("/products/{product_id}/where-to-buy", response_model=WhereToBuy)
def product_where_to_buy(product_id: int, session: Session = Depends(get_session),
                         sources: list[PriceSource] = Depends(get_price_sources)):
    """Stores ranked by price per kg, litre or piece (recent prices count more, old ones are left
    out), and cheaper products of the same kind."""
    settings = get_settings()
    return where_to_buy(session, _product(session, product_id), sources,
                        half_life_days=settings.price_half_life_days, max_age_days=settings.price_max_age_days)


@router.post("/prices", response_model=PriceQuote, status_code=201)
def note_price(body: PriceNoteCreate, session: Session = Depends(get_session)):
    """Note a price seen without buying (a shelf label, an app), for where-to-buy."""
    product = _product(session, body.product_id)
    store = session.get(Store, body.store_id)
    if store is None:
        raise HTTPException(404, "Store not found")
    try:
        quantity, base = normalize(body.amount, body.unit)
    except UnitError as exc:
        raise HTTPException(422, str(exc)) from exc
    if base != product.base_unit:
        raise HTTPException(422, f"{product.name} is measured in {product.base_unit.value}, not '{body.unit}'")
    note = PriceNote(product_id=product.id, store_id=store.id, price=body.price, quantity=quantity,
                     unit_price=body.price / quantity, observed_at=as_utc(body.observed_at) or utcnow(), note=body.note)
    session.add(note)
    session.commit()
    session.refresh(note)
    return PriceQuote(product_id=product.id, store_id=store.id, store_name=store.name, unit_price=note.unit_price,
                      base_unit=product.base_unit, price=note.price, quantity=note.quantity,
                      observed_at=note.observed_at, source="note")
