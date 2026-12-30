"""Another product to buy when something runs low: one the people it's for like more, or one as
liked that costs less. From past prices only (no app is asked)."""

from typing import Optional

from sqlmodel import Session, select

from app.db.models import Product
from app.prefs.score import Tastes, taste
from app.prices.compare import WhereToBuy, where_to_buy
from app.prices.sources import PriceSource

MAX_LOOKED_AT = 6


def _label(product: Product) -> str:
    return f"{product.brand} {product.name}" if product.brand else product.name


def suggestion(session: Session, tastes: Tastes, for_id: Optional[int], product: Product, found: WhereToBuy,
               sources: list[PriceSource], *, half_life_days: float = 60, max_age_days: int = 180) -> Optional[str]:
    """"Try Sensodyne instead (Raj loves Sensodyne): ₹1.10/g at Zepto last time." or None."""
    if not product.category:
        return None
    current = taste(tastes, for_id, product=product)
    options: list[tuple[Product, str, str]] = []  # (product, store, price per unit)
    seen = set()
    for sub in found.substitutes:
        other = tastes.product(sub.product_id)
        if other is not None:
            options.append((other, sub.store_name, sub.unit_price_display))
            seen.add(other.id)
    # liked products of the same kind cost more, so they aren't among the cheaper substitutes
    for other in session.exec(select(Product).where(Product.category == product.category,
                                                    Product.base_unit == product.base_unit,
                                                    Product.id != product.id)).all():
        if other.id in seen or len(options) >= MAX_LOOKED_AT:
            continue
        if taste(tastes, for_id, product=other, rules=False).score <= current.score:
            continue
        best = where_to_buy(session, other, sources, half_life_days=half_life_days, max_age_days=max_age_days,
                            max_substitutes=0).cheapest
        if best is not None:
            options.append((other, best.store_name, best.unit_price_display))
    picks = []
    for other, store, price in options:
        opinion = taste(tastes, for_id, product=other)
        if opinion.blocked or opinion.broken_rule or opinion.unsure_rule:
            continue
        cheaper = other.id in seen
        if opinion.score > current.score or current.blocked or current.broken_rule:
            picks.append((-opinion.score, not cheaper, other, store, price, opinion))
        elif cheaper and current.score <= 0 and opinion.score >= current.score:
            picks.append((-opinion.score, False, other, store, price, opinion))
    if not picks:
        return None
    _, _, other, store, price, opinion = min(picks, key=lambda p: (p[0], p[1]))
    if current.broken_rule:
        why = f"{_label(product)} breaks a diet rule: {current.broken_rule}"
    elif opinion.score > current.score and opinion.why:
        why = opinion.why[0]
    else:
        why = "cheaper"
    return f"Try {_label(other)} instead ({why}): {price} at {store} last time."
