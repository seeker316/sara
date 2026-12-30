"""What SARA works out about tastes by itself, from what people do rather than say.

- Bought again and again: a brand bought in 3 or more separate purchases, and the one bought most
  in its category, is liked a little (+0.5, up to +1.5 for 7 or more).
- Switched away: a brand bought once, after which the category was bought twice from other
  brands and never this one again, is "not keen" (-0.5).
- Swapped the planner's pick (TasteSignal): the chosen product up, the dropped one down.
- "A is better than B" (Preference.replaces_*): B counts -1.

All of it fades (SARA_LEARNED_HALF_LIFE_DAYS) and is worked out when read, from the purchases
and signals themselves, so it can't drift from them. Learned tastes never block a product: only
what someone said can, and that wins over anything learned about the same thing.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlmodel import Session, select

from app.db.models import Preference, Product, Purchase, PurchaseLine, StockLot, TasteSignal, as_utc, utcnow

LOOK_BACK_DAYS = 365
REPEAT_FROM = 3  # separate purchases
SWITCHED_AFTER = 2  # purchases of other brands since


@dataclass
class Learned:
    person_id: Optional[int]  # None: the home
    product_id: Optional[int]
    brand: Optional[str]
    category: Optional[str]
    score: float  # faded
    why: str  # "usually bought (4 times)"
    kind: str  # bought, switched, swapped, compared


def fade(at: datetime, now: datetime, half_life_days: float) -> float:
    age = max((now - as_utc(at)).total_seconds() / 86400, 0)
    return 0.5 ** (age / half_life_days) if half_life_days > 0 else 1.0


def said_fade(at: datetime, now: datetime, half_life_days: float) -> float:
    """What someone said keeps at least half its weight, however old."""
    return 0.5 + 0.5 * fade(at, now, half_life_days)


def _from_purchases(session: Session, now: datetime, half_life: float) -> list[Learned]:
    since = now - timedelta(days=LOOK_BACK_DAYS)
    rows = session.exec(select(PurchaseLine, Purchase, Product)
                        .where(PurchaseLine.purchase_id == Purchase.id, PurchaseLine.product_id == Product.id)).all()
    # (owner, category) -> brand -> list of purchase times (one per purchase)
    bought: dict[tuple, dict[str, dict[int, datetime]]] = defaultdict(lambda: defaultdict(dict))
    brand_names: dict[str, str] = {}
    for line, purchase, product in rows:
        if not product.brand or not product.category or as_utc(purchase.purchased_at) < since:
            continue
        owner = None
        if product.personal and line.lot_id:
            lot = session.get(StockLot, line.lot_id)
            owner = lot.owner_id if lot else None
        key = product.brand.lower()
        brand_names.setdefault(key, product.brand)
        bought[(owner, product.category.lower())][key][purchase.id] = as_utc(purchase.purchased_at)
    learned = []
    for (owner, category), brands in bought.items():
        counts = {b: len(p) for b, p in brands.items()}
        most = max(counts.values())
        for brand, purchases in brands.items():
            times = sorted(purchases.values())
            count = counts[brand]
            if count >= REPEAT_FROM and count == most:
                score = min(1.5, 0.5 + 0.25 * (count - REPEAT_FROM))
                learned.append(Learned(owner, None, brand_names[brand], category,
                                       score * fade(times[-1], now, half_life),
                                       f"usually bought ({count} times)", "bought"))
            elif count == 1:
                later = sorted(t for other, p in brands.items() if other != brand for t in p.values() if t > times[0])
                if len(later) >= SWITCHED_AFTER:
                    learned.append(Learned(owner, None, brand_names[brand], category,
                                           -0.5 * fade(later[-1], now, half_life),
                                           "tried once, then other brands", "switched"))
    return learned


def _from_signals(session: Session, now: datetime, half_life: float) -> list[Learned]:
    total: dict[tuple, float] = defaultdict(float)
    spelled: dict[str, str] = {}
    for signal in session.exec(select(TasteSignal)).all():
        brand = (signal.brand or "").lower() or None
        if brand:
            spelled.setdefault(brand, signal.brand)
        key = (signal.person_id, signal.product_id, brand, (signal.category or "").lower() or None)
        total[key] += signal.delta * fade(signal.created_at, now, half_life)
    return [Learned(person, product, spelled.get(brand) if brand else None, category, max(-1.5, min(1.5, score)),
                    "picked instead of my choice" if score > 0 else "swapped for something else", "swapped")
            for (person, product, brand, category), score in total.items() if abs(score) >= 0.05]


def _from_comparisons(session: Session, now: datetime, half_life: float) -> list[Learned]:
    learned = []
    for pref in session.exec(select(Preference)).all():
        if not (pref.replaces_product_id or pref.replaces_brand):
            continue
        better = pref.brand
        if pref.product_id and (product := session.get(Product, pref.product_id)):
            better = f"{product.brand} {product.name}" if product.brand else product.name
        worse = session.get(Product, pref.replaces_product_id) if pref.replaces_product_id else None
        category = pref.category or (worse.category if worse else None)
        learned.append(Learned(pref.person_id, worse.id if worse else None,
                               None if worse else pref.replaces_brand, (category or "").lower() or None,
                               -1.0 * said_fade(pref.created_at, now, half_life),
                               f"{better or 'another one'} is better", "compared"))
    return learned


def learned_tastes(session: Session, *, now: Optional[datetime] = None, half_life_days: float = 120,
                   said_half_life_days: float = 365) -> list[Learned]:
    now = now or utcnow()
    return (_from_purchases(session, now, half_life_days) + _from_signals(session, now, half_life_days)
            + _from_comparisons(session, now, said_half_life_days))


def record_swap(session: Session, *, person_id: Optional[int], chosen_brand: Optional[str],
                dropped_brand: Optional[str], category: Optional[str], product_id: Optional[int] = None) -> None:
    """Someone replaced the planner's pick: the chosen brand up, the dropped one down (not committed)."""
    if chosen_brand and dropped_brand and chosen_brand.lower() == dropped_brand.lower():
        return
    if chosen_brand:
        session.add(TasteSignal(person_id=person_id, brand=chosen_brand, category=category, delta=0.5,
                                source="choice"))
    if dropped_brand:
        session.add(TasteSignal(person_id=person_id, brand=dropped_brand, category=category, delta=-0.5,
                                source="choice"))
    if not chosen_brand and not dropped_brand and product_id:
        session.add(TasteSignal(person_id=person_id, product_id=product_id, category=category, delta=0.5,
                                source="choice"))
