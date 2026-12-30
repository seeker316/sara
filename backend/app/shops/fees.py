"""What an order costs on top of the items: delivery, packaging, handling, small-cart fees.

The rules come from shops.yaml, corrected by the last bill each app showed (AppBill): Zepto
writing "Delivery Fee: FREE (was ₹35)" teaches that delivery is ₹35 when not free. For a store
with no rules and no bills (Blinkit, from your own bills), the charges of past orders are used.
"""

import json
import statistics
from datetime import timedelta
from typing import Optional

from sqlmodel import Session, col, select

from app.db.models import AppBill, Purchase, Store, utcnow
from app.shops.base import Fee
from app.shops.registry import FeeRules


def estimate(rules: FeeRules, items_total: float, usual_charges: Optional[float] = None) -> list[Fee]:
    """The fees an order of this size would have."""
    fees: list[Fee] = []
    if rules.delivery_fee is not None:
        free = rules.free_delivery_from is not None and items_total >= rules.free_delivery_from
        fees.append(Fee(name="Delivery Fee", amount=0 if free else rules.delivery_fee,
                        was=rules.delivery_fee if free else None))
    if rules.packaging_fee:
        fees.append(Fee(name="Packaging Fee", amount=rules.packaging_fee))
    if rules.handling_fee:
        fees.append(Fee(name="Handling Fee", amount=rules.handling_fee))
    if rules.small_cart_fee and rules.small_cart_below and items_total < rules.small_cart_below:
        fees.append(Fee(name="Small Cart Fee", amount=rules.small_cart_fee))
    if not fees and usual_charges:
        fees.append(Fee(name="Usual charges (past orders)", amount=usual_charges))
    return fees


def known(rules: FeeRules) -> bool:
    return any(value is not None for value in rules.model_dump().values())


def learned(session: Session, rules: FeeRules, app_id: Optional[str], max_age_days: int = 60) -> FeeRules:
    """The rules, corrected by the app's last bill."""
    if app_id is None:
        return rules
    bill = session.exec(select(AppBill).where(AppBill.app_id == app_id,
                                              AppBill.created_at >= utcnow() - timedelta(days=max_age_days))
                        .order_by(col(AppBill.created_at).desc())).first()
    if bill is None:
        return rules
    rules = rules.model_copy()
    for fee in json.loads(bill.fees):
        name, amount, was = fee["name"].lower(), fee.get("amount") or 0, fee.get("was")
        if "deliver" in name:
            if was:
                rules.delivery_fee = was
                if rules.free_delivery_from and bill.items_total and rules.free_delivery_from > bill.items_total:
                    rules.free_delivery_from = bill.items_total  # free from even lower than we thought
            elif amount:
                rules.delivery_fee = amount
                if rules.free_delivery_from and bill.items_total and rules.free_delivery_from <= bill.items_total:
                    rules.free_delivery_from = None  # not free at this size after all
        elif "packag" in name:
            rules.packaging_fee = amount
        elif "handling" in name:
            rules.handling_fee = amount
        elif "small" in name and amount:
            rules.small_cart_fee = amount
            if not rules.small_cart_below or (bill.items_total and rules.small_cart_below <= bill.items_total):
                rules.small_cart_below = (bill.items_total or 0) + 1
    return rules


def usual_charges(session: Session, store: Store, max_age_days: int = 180) -> Optional[float]:
    """The middle of what past orders at this store charged on top of the items."""
    rows = session.exec(select(Purchase.charges).where(Purchase.store_id == store.id,
                                                       Purchase.purchased_at >= utcnow() - timedelta(days=max_age_days),
                                                       Purchase.source == "bill")).all()
    charges = [c for c in rows if c is not None]
    return round(statistics.median(charges), 2) if charges else None
