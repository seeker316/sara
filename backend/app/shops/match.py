"""Which of an app's products stands for one of ours, and how many packs.

The rule tried by hand on Zepto: keep products whose name has every word asked for, prefer the
fewest extra words ("Onion" before "Onion Combo"), then the lowest cost for the amount. A
product someone picked before (ShopChoice) wins when it comes up again. Brands are told apart:
the same brand is the product itself, another brand is a substitute that the planner weighs
against your preferences and public ratings.
"""

import json
import re
from dataclasses import dataclass
from datetime import timedelta
from difflib import SequenceMatcher
from typing import Optional

from sqlmodel import Session, col, select

from app.db.models import BaseUnit, OfferCache, Product, ShopChoice, utcnow
from app.shops.base import Offer, ShopApp, ShopError
from app.shops.packs import amount_in, packs_for

_SKIP = {"combo", "pack", "of", "and", "with", "the", "fresh", "pc", "pcs", "kg", "g", "ml", "l", "ltr", "x"}


def words(text: Optional[str]) -> list[str]:
    return [w for w in re.findall(r"[a-z]+", (text or "").lower()) if len(w) >= 2]


def _close(a: str, b: str) -> bool:
    if a == b or (min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a))):
        return True  # "egg" / "eggs", "tomato" / "tomatoes"
    return len(a) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.8


def query_for(product: Optional[Product], text: str) -> str:
    """What to search for: the brand and the name."""
    if product is None:
        return " ".join(text.split())
    if product.brand and product.brand.lower() not in product.name.lower():
        return f"{product.brand} {product.name}"
    return product.name


@dataclass
class Candidate:
    offer: Offer
    packs: int
    cost: float  # rupees for all packs
    per_unit: Optional[float]  # rupees per base unit
    same_brand: bool  # the brand we know (or no brand to compare)
    extra_words: int
    sure: bool  # the amount could be worked out, and every word matched
    chosen_before: bool = False
    missing_word: Optional[str] = None  # a word of the name it lacks (a close match, not the same)


def candidates(offers: list[Offer], product: Optional[Product], text: str, needed: Optional[float],
               unit: Optional[BaseUnit], choice: Optional[ShopChoice] = None) -> list[Candidate]:
    """The app's products that fit, best first."""
    name_words = words(product.name if product else text)
    brand_words = words(product.brand) if product and product.brand else []

    def missing(offer: Offer) -> list[str]:
        offer_words = words(offer.name) + words(offer.brand)
        return [w for w in name_words if not any(_close(w, o) for o in offer_words)]

    # every word of the name; failing that, all but one describing word ("instant noodles" finds
    # "Maggi Masala Noodles"), never the last word, which says what it is
    fits = [o for o in offers if name_words and not missing(o)]
    loose = not fits and len(name_words) >= 2
    if loose:
        fits = [o for o in offers if len(missing(o)) == 1 and missing(o)[0] != name_words[-1]]
    found = []
    for offer in fits:
        offer_words = words(offer.name) + words(offer.brand)
        same_brand = not brand_words or all(any(_close(w, o) for o in offer_words) for w in brand_words)
        known = name_words + brand_words + words(offer.brand)  # another brand's name is not "extra"
        extra = len([o for o in words(offer.name) if not any(_close(o, w) for w in known) and o not in _SKIP])
        if "combo" in offer.name.lower() and "combo" not in text.lower():
            extra += 3
        per_pack = amount_in(offer.pack, unit) if unit else None
        if unit is not None and per_pack is None and offer.quantity is not None and offer.base_unit != unit:
            continue  # measured differently (ml offered for something weighed): can't compare
        packs = packs_for(needed, per_pack)
        found.append(Candidate(offer=offer, packs=packs, cost=round(offer.price * packs, 2),
                               per_unit=offer.price / per_pack if per_pack else None, same_brand=same_brand,
                               extra_words=extra, sure=per_pack is not None or needed is None,
                               chosen_before=choice is not None and choice.offer_key == offer.key,
                               missing_word=missing(offer)[0] if loose else None))
    return sorted(found, key=lambda c: (not c.chosen_before, not c.same_brand, c.extra_words,
                                        c.per_unit if c.per_unit is not None else float("inf"), c.cost))


def choice_for(session: Session, app_id: str, product: Optional[Product]) -> Optional[ShopChoice]:
    if product is None:
        return None
    return session.exec(select(ShopChoice).where(ShopChoice.app_id == app_id, ShopChoice.product_id == product.id)
                        .order_by(col(ShopChoice.created_at).desc())).first()


def remember_choice(session: Session, app_id: str, product: Product, offer: Offer,
                    person_id: Optional[int] = None) -> ShopChoice:
    row = choice_for(session, app_id, product) or ShopChoice(app_id=app_id, product_id=product.id, offer_key="",
                                                             name="")
    row.offer_key, row.name, row.pack, row.person_id, row.created_at = offer.key, offer.name, offer.pack, person_id, utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def search(session: Session, app: ShopApp, queries: list[str], max_age_minutes: float,
           refresh: bool = False) -> dict[str, list[Offer]]:
    """The app's offers for each text, reusing searches newer than max_age_minutes."""
    since = utcnow() - timedelta(minutes=max_age_minutes)
    found: dict[str, list[Offer]] = {}
    missing = []
    for query in dict.fromkeys(queries):
        row = None if refresh else session.exec(
            select(OfferCache).where(OfferCache.app_id == app.id, OfferCache.query == query,
                                     OfferCache.fetched_at >= since)
            .order_by(col(OfferCache.fetched_at).desc())).first()
        if row is None:
            missing.append(query)
        else:
            found[query] = [Offer.model_validate(o) for o in json.loads(row.offers)]
    if missing:
        fresh = app.search(missing)
        for query in missing:
            offers = fresh.get(query, [])
            found[query] = offers
            session.add(OfferCache(app_id=app.id, query=query, offers=json.dumps([o.model_dump() for o in offers])))
        old = session.exec(select(OfferCache).where(OfferCache.fetched_at < utcnow() - timedelta(days=2))).all()
        for row in old:
            session.delete(row)
        session.commit()
    return found


def find_offer(session: Session, app: ShopApp, key: str) -> Offer:
    """An offer seen in a recent search, by the app's product id."""
    rows = session.exec(select(OfferCache).where(OfferCache.app_id == app.id)
                        .order_by(col(OfferCache.fetched_at).desc()).limit(200)).all()
    for row in rows:
        for offer in json.loads(row.offers):
            if offer["key"] == key:
                return Offer.model_validate(offer)
    raise ShopError(f"Product '{key}' was not in a recent {app.name} search: search again")
