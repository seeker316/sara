"""Where prices come from. Each source answers "what did these products cost, where, when?".

Today: your own purchases and prices you noted by hand. A live app-price source can be added
later as another PriceSource, if a permitted and reliable one turns up (the delivery apps have
no public price APIs).
"""

from abc import ABC, abstractmethod
from datetime import datetime

from pydantic import BaseModel
from sqlmodel import Session, col, select

from app.db.models import BaseUnit, PriceNote, Product, Purchase, PurchaseLine, Store


class PriceQuote(BaseModel):
    product_id: int
    store_id: int
    store_name: str
    unit_price: float  # per base unit (g, ml or piece)
    base_unit: BaseUnit
    price: float  # what was paid
    quantity: float  # base units it bought
    observed_at: datetime
    source: str  # purchase, note, ...


class PriceSource(ABC):
    name: str

    @abstractmethod
    def quotes(self, session: Session, product_ids: list[int]) -> list[PriceQuote]:
        """Every known price of these products."""


class PurchaseHistory(PriceSource):
    name = "purchase"

    def quotes(self, session: Session, product_ids: list[int]) -> list[PriceQuote]:
        rows = session.exec(
            select(PurchaseLine, Purchase, Store)
            .join(Purchase, PurchaseLine.purchase_id == Purchase.id)
            .join(Store, Purchase.store_id == Store.id)
            .where(col(PurchaseLine.product_id).in_(product_ids), col(PurchaseLine.unit_price).is_not(None))
        ).all()
        return [PriceQuote(product_id=line.product_id, store_id=store.id, store_name=store.name,
                           unit_price=line.unit_price, base_unit=line.base_unit, price=line.paid,
                           quantity=line.quantity, observed_at=purchase.purchased_at, source=self.name)
                for line, purchase, store in rows if line.base_unit is not None]


class NotedPrices(PriceSource):
    name = "note"

    def quotes(self, session: Session, product_ids: list[int]) -> list[PriceQuote]:
        rows = session.exec(
            select(PriceNote, Store, Product)
            .join(Store, PriceNote.store_id == Store.id)
            .join(Product, PriceNote.product_id == Product.id)
            .where(col(PriceNote.product_id).in_(product_ids))
        ).all()
        return [PriceQuote(product_id=note.product_id, store_id=store.id, store_name=store.name,
                           unit_price=note.unit_price, base_unit=product.base_unit, price=note.price,
                           quantity=note.quantity, observed_at=note.observed_at, source=self.name)
                for note, store, product in rows]


def get_price_sources() -> list[PriceSource]:
    """FastAPI dependency: the price sources in use."""
    return [PurchaseHistory(), NotedPrices()]
