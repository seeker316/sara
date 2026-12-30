"""Stock operations: add a purchase, record use, correct what's left, mark finished."""

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional

from sqlmodel import Session, col, select

from app.db.models import (
    Person,
    Product,
    ShoppingItem,
    StockEvent,
    StockEventKind,
    StockLot,
    as_utc,
    utcnow,
)
from app.inventory.units import UnitError, convert_to
from app.people import called


class StockError(ValueError):
    pass


ANY_OWNER = object()  # use_product: any person's stock (the default)


def add_lot(
    session: Session,
    product: Product,
    amount: float,
    unit: str,
    *,
    store_id: Optional[int] = None,
    purchased_at: Optional[datetime] = None,
    expires_on: Optional[date] = None,
    person_id: Optional[int] = None,
    note: Optional[str] = None,
    owner_id: Optional[int] = None,
    commit: bool = True,
) -> StockLot:
    """New stock. Without a printed expiry date, the product's shelf life sets one.
    Buying a product also ticks off its open shopping-list entry. `person_id` is who did it;
    `owner_id`, for a personal product, whose it is (the user, not necessarily the buyer)."""
    quantity = convert_to(amount, unit, product.base_unit)
    if quantity <= 0:
        raise UnitError("Quantity must be more than zero")
    now = utcnow()
    bought = as_utc(purchased_at) or now
    if expires_on is None and product.shelf_life_days is not None:
        expires_on = bought.astimezone().date() + timedelta(days=product.shelf_life_days)
    lot = StockLot(
        product_id=product.id,
        store_id=store_id,
        quantity=quantity,
        remaining=quantity,
        remaining_at=now,
        purchased_at=bought,
        expires_on=expires_on,
        owner_id=owner_id if product.personal else None,
    )
    session.add(lot)
    session.flush()
    session.add(
        StockEvent(lot_id=lot.id, kind=StockEventKind.purchase, amount=quantity,
                   person_id=person_id, note=note, at=now)
    )
    for entry in open_entries_for(session, product, lot.owner_id):
        entry.done_at = now
        session.add(entry)
    if commit:
        session.commit()
        session.refresh(lot)
    return lot


def open_entries_for(session: Session, product: Product, owner_id: Optional[int]) -> list[ShoppingItem]:
    """The open shopping-list entries that buying this product (for `owner_id`) ticks off. For a
    personal product only that person's entries and those for nobody in particular; for a shared
    product all of them."""
    entries = session.exec(select(ShoppingItem).where(
        ShoppingItem.product_id == product.id, col(ShoppingItem.done_at).is_(None))).all()
    if not product.personal:
        return list(entries)
    return [e for e in entries if e.for_id is None or e.for_id == owner_id]


def shopping_label(entry: ShoppingItem, whose: Optional[Person]) -> str:
    """How an entry is shown and said: "Juice (2 L, for Prateek)"."""
    details = [d for d in (entry.quantity_note, f"for {called(whose)}" if whose else None) if d]
    return entry.name + (f" ({', '.join(details)})" if details else "")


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


@dataclass
class UseResult:
    used: float  # base units actually taken from stock
    short: float  # base units asked for but not in stock (stock may simply be under-counted)
    lots: list[StockLot] = field(default_factory=list)


def use_product(
    session: Session,
    product: Product,
    amount: float,
    unit: str,
    *,
    person_id: Optional[int] = None,
    note: Optional[str] = None,
    owner_id: object = ANY_OWNER,
    commit: bool = True,
) -> UseResult:
    """Use some of a product without picking a lot: whatever expires first goes first,
    then the oldest purchase. For a personal product, `owner_id` limits it to that person's stock
    (None: the stock nobody has claimed yet)."""
    wanted = convert_to(amount, unit, product.base_unit)
    if wanted <= 0:
        raise UnitError("Amount must be more than zero")
    query = select(StockLot).where(StockLot.product_id == product.id, col(StockLot.finished_at).is_(None))
    if product.personal and owner_id is not ANY_OWNER:
        query = query.where(col(StockLot.owner_id).is_(None) if owner_id is None else StockLot.owner_id == owner_id)
    lots = session.exec(
        query.order_by(col(StockLot.expires_on).is_(None), StockLot.expires_on, StockLot.purchased_at, StockLot.id)
    ).all()
    if not lots:
        raise StockError(f"No {product.name} in stock")
    now, left, touched = utcnow(), wanted, []
    for lot in lots:
        if left <= 0:
            break
        take = min(left, lot.remaining)
        _apply_remaining(lot, lot.remaining - take, now)
        session.add(StockEvent(lot_id=lot.id, kind=StockEventKind.use, amount=take,
                               person_id=person_id, note=note, at=now))
        session.add(lot)
        touched.append(lot)
        left -= take
    if commit:
        session.commit()
        for lot in touched:
            session.refresh(lot)
    else:
        session.flush()
    return UseResult(used=wanted - max(left, 0.0), short=max(left, 0.0), lots=touched)


def remove_stock(
    session: Session,
    product: Product,
    lots: list[StockLot],
    amount: Optional[float] = None,
    *,
    person_id: Optional[int] = None,
    note: Optional[str] = None,
    commit: bool = True,
) -> float:
    """Take stock away without it being used: added by mistake, thrown away, given away.
    `amount` in base units (None: all of these lots), newest stock first. The lots shrink as if
    that much was never bought, so the rate SARA learns isn't thrown off. Returns how much went."""
    left = sum(lot.remaining for lot in lots) if amount is None else amount
    if left <= 0:
        raise StockError("Amount must be more than zero")
    now, removed = utcnow(), 0.0
    for lot in sorted(lots, key=lambda x: (as_utc(x.purchased_at), x.id or 0), reverse=True):
        if left <= 1e-9:
            break
        take = min(left, lot.remaining)
        if take <= 0:
            continue
        lot.quantity -= take
        lot.remaining -= take
        if lot.remaining <= 1e-9:
            lot.remaining, lot.finished_at = 0.0, now
        session.add(StockEvent(lot_id=lot.id, kind=StockEventKind.remove, amount=take,
                               person_id=person_id, note=note, at=now))
        session.add(lot)
        left -= take
        removed += take
    if commit:
        session.commit()
    else:
        session.flush()
    return removed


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
    commit: bool = True,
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
    _save(session, lot, commit)
    return lot


def finish(
    session: Session,
    lot: StockLot,
    *,
    person_id: Optional[int] = None,
    note: Optional[str] = None,
    commit: bool = True,
) -> StockLot:
    _require_active(lot)
    now = utcnow()
    _apply_remaining(lot, 0.0, now)
    session.add(StockEvent(lot_id=lot.id, kind=StockEventKind.finish,
                           person_id=person_id, note=note, at=now))
    session.add(lot)
    _save(session, lot, commit)
    return lot


def finish_one(
    session: Session,
    lot: StockLot,
    unit: float,
    *,
    person_id: Optional[int] = None,
    note: Optional[str] = None,
    commit: bool = True,
) -> StockLot:
    """One piece or pack of a lot has run out ("the soap is finished" when 3 were bought
    together); the rest stays. `unit` is one piece or pack in base units. A lot with one (or
    less) left is finished whole."""
    _require_active(lot)
    packs = math.ceil(lot.remaining / unit - 1e-9) if unit > 0 else 1
    if packs <= 1:
        return finish(session, lot, person_id=person_id, note=note, commit=commit)
    now = utcnow()
    before = lot.remaining
    _apply_remaining(lot, (packs - 1) * unit, now)
    session.add(StockEvent(lot_id=lot.id, kind=StockEventKind.finish, amount=before - lot.remaining,
                           person_id=person_id, note=note, at=now))
    session.add(lot)
    _save(session, lot, commit)
    return lot


def _save(session: Session, lot: StockLot, commit: bool) -> None:
    """Commit now, or only flush so the caller can commit (or roll back) several changes as one."""
    if commit:
        session.commit()
        session.refresh(lot)
    else:
        session.flush()


@dataclass
class InventoryLine:
    product: Product
    remaining: float
    active_lots: int
    oldest_purchase: datetime
    next_expiry: Optional[date] = None
    on_shopping_list: bool = False


def inventory_summary(session: Session) -> list[InventoryLine]:
    """Products currently in stock, with total remaining (last confirmed amounts)."""
    rows = session.exec(
        select(StockLot, Product)
        .join(Product, StockLot.product_id == Product.id)
        .where(col(StockLot.finished_at).is_(None))
        .order_by(Product.name)
    ).all()
    listed = set(session.exec(select(ShoppingItem.product_id).where(
        col(ShoppingItem.done_at).is_(None), col(ShoppingItem.product_id).is_not(None))).all())
    lines: dict[int, InventoryLine] = {}
    for lot, product in rows:
        line = lines.get(product.id)
        if line is None:
            line = lines[product.id] = InventoryLine(product, 0.0, 0, lot.purchased_at,
                                                     on_shopping_list=product.id in listed)
        line.remaining += lot.remaining
        line.active_lots += 1
        line.oldest_purchase = min(line.oldest_purchase, lot.purchased_at)
        if lot.expires_on and (line.next_expiry is None or lot.expires_on < line.next_expiry):
            line.next_expiry = lot.expires_on
    return list(lines.values())


def stock_by_owner(session: Session) -> dict[int, dict[Optional[int], float]]:
    """Personal products in stock: product id -> {owner id (None = nobody yet): remaining}."""
    rows = session.exec(
        select(StockLot.product_id, StockLot.owner_id, StockLot.remaining)
        .join(Product, StockLot.product_id == Product.id)
        .where(col(StockLot.finished_at).is_(None), Product.personal == True)  # noqa: E712
    ).all()
    owners: dict[int, dict[Optional[int], float]] = {}
    for product_id, owner_id, remaining in rows:
        per = owners.setdefault(product_id, {})
        per[owner_id] = per.get(owner_id, 0.0) + remaining
    return owners


def expiring_lots(session: Session, within_days: int, today: Optional[date] = None) -> list[tuple[StockLot, Product]]:
    """Stock that expires within the given days (or already has), soonest first."""
    today = today or date.today()
    return list(session.exec(
        select(StockLot, Product)
        .join(Product, StockLot.product_id == Product.id)
        .where(col(StockLot.finished_at).is_(None), col(StockLot.expires_on).is_not(None),
               col(StockLot.expires_on) <= today + timedelta(days=within_days))
        .order_by(StockLot.expires_on, Product.name)
    ).all())
