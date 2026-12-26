"""Where to buy: rank stores by what a product costs per g, ml or piece there.

Each store's price is a weighted average of the prices seen there, newer ones counting more
(a price `half_life_days` old counts half). Prices older than `max_age_days` are left out:
a store's price from last year says little about today. Substitutes are other products of the same category
measured the same way, so "toothpaste" can suggest another brand when it's cheaper. Your likes
and dislikes (a later step) will filter those suggestions.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Optional

from pydantic import BaseModel
from sqlmodel import Session, select

from app.db.models import BaseUnit, Product, as_utc, utcnow
from app.inventory.units import format_money, format_quantity, format_unit_price
from app.prices.sources import PriceQuote, PriceSource


class StoreOption(BaseModel):
    store_id: int
    store_name: str
    unit_price: float  # weighted, per base unit
    unit_price_display: str  # e.g. "₹56/kg"
    last_price: float
    last_quantity: float
    last_display: str  # e.g. "₹56 for 1 kg"
    last_seen: datetime
    observations: int


class Substitute(BaseModel):
    product_id: int
    name: str
    brand: Optional[str]
    store_id: int
    store_name: str
    unit_price: float
    unit_price_display: str


class WhereToBuy(BaseModel):
    product_id: int
    name: str
    base_unit: BaseUnit
    options: list[StoreOption]  # cheapest first
    cheapest: Optional[StoreOption]
    substitutes: list[Substitute]  # cheaper per unit than the product's best store, cheapest first
    summary: str


def _weight(observed_at: datetime, now: datetime, half_life_days: float) -> float:
    age_days = max((now - as_utc(observed_at)).total_seconds() / 86400, 0)
    return 0.5 ** (age_days / half_life_days) if half_life_days > 0 else 1.0


def rank_stores(quotes: list[PriceQuote], now: Optional[datetime] = None,
                half_life_days: float = 60) -> list[StoreOption]:
    """One option per store, cheapest (weighted) first."""
    now = now or utcnow()
    by_store: dict[int, list[PriceQuote]] = defaultdict(list)
    for quote in quotes:
        by_store[quote.store_id].append(quote)
    options = []
    for store_quotes in by_store.values():
        weights = [_weight(q.observed_at, now, half_life_days) for q in store_quotes]
        total_weight = sum(weights) or 1.0
        unit_price = sum(q.unit_price * w for q, w in zip(store_quotes, weights)) / total_weight
        last = max(store_quotes, key=lambda q: as_utc(q.observed_at))
        options.append(StoreOption(
            store_id=last.store_id, store_name=last.store_name, unit_price=unit_price,
            unit_price_display=format_unit_price(unit_price, last.base_unit), last_price=last.price,
            last_quantity=last.quantity,
            last_display=f"{format_money(last.price)} for {format_quantity(last.quantity, last.base_unit)}",
            last_seen=last.observed_at, observations=len(store_quotes),
        ))
    return sorted(options, key=lambda o: (o.unit_price, o.store_name))


def _quotes(session: Session, sources: list[PriceSource], product_ids: list[int],
            since: datetime) -> list[PriceQuote]:
    if not product_ids:
        return []
    return [quote for source in sources for quote in source.quotes(session, product_ids)
            if as_utc(quote.observed_at) >= since]


def where_to_buy(session: Session, product: Product, sources: list[PriceSource], now: Optional[datetime] = None,
                 half_life_days: float = 60, max_age_days: int = 180, max_substitutes: int = 3) -> WhereToBuy:
    now = now or utcnow()
    since = now - timedelta(days=max_age_days)
    options = rank_stores([q for q in _quotes(session, sources, [product.id], since)
                           if q.base_unit == product.base_unit], now, half_life_days)
    cheapest = options[0] if options else None

    substitutes: list[Substitute] = []
    if product.category:
        others = session.exec(select(Product).where(Product.category == product.category,
                                                    Product.base_unit == product.base_unit,
                                                    Product.id != product.id)).all()
        quotes = _quotes(session, sources, [p.id for p in others], since)
        for other in others:
            ranked = rank_stores([q for q in quotes if q.product_id == other.id], now, half_life_days)
            if ranked and (cheapest is None or ranked[0].unit_price < cheapest.unit_price):
                best = ranked[0]
                substitutes.append(Substitute(
                    product_id=other.id, name=other.name, brand=other.brand, store_id=best.store_id,
                    store_name=best.store_name, unit_price=best.unit_price, unit_price_display=best.unit_price_display,
                ))
        substitutes = sorted(substitutes, key=lambda s: s.unit_price)[:max_substitutes]

    label = f"{product.brand} {product.name}" if product.brand else product.name
    if cheapest is None:
        summary = f"No recent prices for {label}: confirm a bill or note a price"
    else:
        rest = ", ".join(f"{o.store_name} {o.unit_price_display}" for o in options[1:3])
        summary = f"{label}: cheapest at {cheapest.store_name}, {cheapest.unit_price_display}"
        summary += f"; {rest}" if rest else ""
    return WhereToBuy(product_id=product.id, name=product.name, base_unit=product.base_unit, options=options,
                      cheapest=cheapest, substitutes=substitutes, summary=summary)
