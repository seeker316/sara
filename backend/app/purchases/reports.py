"""Spending reports: how much went where, for a week, a month, a year or any date range.

Days are local days (the server's time zone, Asia/Kolkata on the Jetson). Store and person totals
use what was paid for each purchase; category and product totals use each line's share, plus
one "Delivery & fees" row for charges, so they add up to the same total.
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Optional

from pydantic import BaseModel
from sqlmodel import Session, col, select

from app.db.models import Person, Product, Purchase, PurchaseLine, Store, as_utc

PERIODS = ("week", "month", "last_month", "year", "all")
FEES = "Delivery & fees"


class SpendRow(BaseModel):
    id: Optional[int] = None  # store, person or product id, when there is one
    name: str
    amount: float
    share: float  # of the total, 0 to 1
    purchases: Optional[int] = None


class DayTotal(BaseModel):
    day: date
    amount: float


class SpendingReport(BaseModel):
    start: date
    end: date  # inclusive
    total: float
    purchases: int
    discount: float  # bill-level savings
    charges: float  # delivery, handling, tips
    by_store: list[SpendRow]
    by_category: list[SpendRow]
    by_person: list[SpendRow]
    top_products: list[SpendRow]
    by_day: list[DayTotal]
    without_amount: int  # purchases with no prices at all (not counted in the totals)


def period_range(period: str, today: Optional[date] = None) -> tuple[date, date]:
    today = today or date.today()
    if period == "week":  # Monday to today
        return today - timedelta(days=today.weekday()), today
    if period == "month":
        return today.replace(day=1), today
    if period == "last_month":
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if period == "year":
        return today.replace(month=1, day=1), today
    if period == "all":
        return date(2000, 1, 1), today
    raise ValueError(f"Unknown period '{period}'; use one of {', '.join(PERIODS)}")


def start_of(day: date) -> datetime:
    return as_utc(datetime.combine(day, time.min))


def _rows(amounts: dict, names: dict, total: float, counts: Optional[dict] = None, limit: Optional[int] = None) -> list[SpendRow]:
    rows = [SpendRow(id=key if isinstance(key, int) else None, name=names.get(key, str(key)),
                     amount=round(amount, 2), share=round(amount / total, 4) if total else 0.0,
                     purchases=counts.get(key) if counts else None)
            for key, amount in amounts.items() if round(amount, 2)]
    rows.sort(key=lambda r: (-r.amount, r.name))
    return rows[:limit] if limit else rows


def spending(session: Session, start: date, end: date, top: int = 10) -> SpendingReport:
    purchases = session.exec(select(Purchase).where(Purchase.purchased_at >= start_of(start),
                                                    Purchase.purchased_at < start_of(end + timedelta(days=1)))
                             .order_by(Purchase.purchased_at)).all()
    counted = [p for p in purchases if p.total is not None]
    total = round(sum(p.total for p in counted), 2)

    stores = {s.id: s.name for s in session.exec(select(Store)).all()}
    people = {p.id: p.name for p in session.exec(select(Person)).all()}
    by_store, store_counts = defaultdict(float), defaultdict(int)
    by_person, by_day = defaultdict(float), defaultdict(float)
    for purchase in counted:
        store = purchase.store_id if purchase.store_id is not None else "Unknown store"
        by_store[store] += purchase.total
        store_counts[store] += 1
        by_person[purchase.person_id if purchase.person_id is not None else "Not set"] += purchase.total
        by_day[purchase.purchased_at.astimezone().date()] += purchase.total

    lines = session.exec(select(PurchaseLine).where(col(PurchaseLine.purchase_id).in_([p.id for p in counted]))).all() \
        if counted else []
    products = {p.id: p.name for p in session.exec(
        select(Product).where(col(Product.id).in_({line.product_id for line in lines if line.product_id}))).all()}
    by_category, by_product = defaultdict(float), defaultdict(float)
    for line in lines:
        amount = line.paid if line.paid is not None else line.line_total
        if amount is None:
            continue
        by_category[line.category or "other"] += amount
        by_product[line.product_id if line.product_id is not None else line.description] += amount
    charges = round(sum(p.charges for p in counted), 2)
    if charges:
        by_category[FEES] += charges

    return SpendingReport(
        start=start, end=end, total=total, purchases=len(counted),
        discount=round(sum(p.discount for p in counted), 2), charges=charges,
        by_store=_rows(by_store, stores, total, store_counts),
        by_category=_rows(by_category, {}, total),
        by_person=_rows(by_person, people, total),
        top_products=_rows(by_product, products, total, limit=top),
        by_day=[DayTotal(day=day, amount=round(amount, 2)) for day, amount in sorted(by_day.items())],
        without_amount=len(purchases) - len(counted),
    )
