"""Finding what's already known: catalog products for draft lines, and stores for bill names."""

import re
from typing import Optional

from sqlalchemy import func
from sqlmodel import Session, col, select

from app.db.models import Product, ProductAlias, Store, StoreAlias


def norm(text: Optional[str]) -> str:
    return " ".join((text or "").lower().split())


def find_product(session: Session, name: str, brand: Optional[str] = None, barcode: Optional[str] = None,
                 variant: Optional[str] = None, bill_text: Optional[str] = None) -> Optional[Product]:
    """The catalog product an item most likely is, or None. Conservative: no guessing between two."""
    if barcode:
        product = session.exec(select(Product).where(Product.barcode == barcode)).first()
        if product:
            return product
    candidates = {norm(x) for x in (f"{brand or ''} {name}", name, variant, f"{brand or ''} {variant or ''}",
                                    bill_text) if norm(x)}
    alias = session.exec(select(ProductAlias).where(col(ProductAlias.alias).in_(candidates))).first()
    if alias:
        return session.get(Product, alias.product_id)
    same_name = session.exec(select(Product).where(func.lower(Product.name) == norm(name))).all()
    if brand:
        same_name = [p for p in same_name if p.brand is None or norm(p.brand) == norm(brand)]
    return same_name[0] if len(same_name) == 1 else None


def learn_alias(session: Session, product: Product, text: Optional[str]) -> None:
    """Remember how a bill prints a product, so the next bill matches it directly."""
    alias = norm(text)
    if not alias or alias == norm(product.name):
        return
    if session.exec(select(ProductAlias).where(ProductAlias.alias == alias)).first() is None:
        session.add(ProductAlias(product_id=product.id, alias=alias))


# ---------- stores ----------

_COMPANY_WORDS = {"pvt", "private", "ltd", "limited", "llp", "inc", "co", "company", "india", "the", "and"}
# Placeholder stores ("Supermarket", "Local shop") only match a bill by their exact name.
_GENERIC = {"supermarket", "super market", "local shop", "shop", "store", "mart", "kirana", "market"}


def store_key(name: Optional[str]) -> str:
    """'Avenue Supermarts Ltd.' -> 'avenue supermarts': lowercase, no punctuation or company words."""
    words = re.findall(r"[a-z0-9]+", (name or "").lower())
    return " ".join(w for w in words if w not in _COMPANY_WORDS)


def find_store(session: Session, *names: Optional[str]) -> Optional[Store]:
    """The saved store a bill's names refer to: same name, a learned alias, or one name containing
    the other ("Swiggy Instamart" for "Instamart"). None when unsure."""
    keys = [k for k in (store_key(n) for n in names) if k]
    if not keys:
        return None
    stores = session.exec(select(Store)).all()
    by_key = {store_key(s.name): s for s in stores}
    for key in keys:
        if key in by_key:
            return by_key[key]
    alias = session.exec(select(StoreAlias).where(col(StoreAlias.alias).in_(keys))).first()
    if alias:
        return session.get(Store, alias.store_id)
    for key in keys:
        hits = [s for k, s in by_key.items()
                if k not in _GENERIC and key not in _GENERIC and min(len(k), len(key)) >= 4
                and (f" {k} " in f" {key} " or f" {key} " in f" {k} ")]
        if len(hits) == 1:
            return hits[0]
    return None


def learn_store_alias(session: Session, store: Store, *names: Optional[str]) -> None:
    """Remember the names a bill used for a store (e.g. its company name)."""
    for key in {store_key(n) for n in names if n}:
        if not key or key == store_key(store.name):
            continue
        if session.exec(select(StoreAlias).where(StoreAlias.alias == key)).first() is None:
            session.add(StoreAlias(store_id=store.id, alias=key))
