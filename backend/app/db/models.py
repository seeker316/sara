"""Tables of the operational database (sara.db).

Quantities are always stored in a product's base unit: grams, millilitres or pieces.
Times are timezone-aware and stored in UTC (SQLModel's UTCDateTime refuses naive times).
"""

from datetime import date, datetime, timezone
from enum import Enum
from typing import Optional

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Make a time timezone-aware UTC. A time without a timezone is read as server local time."""
    if value is None:
        return None
    return value.astimezone(timezone.utc)


class BaseUnit(str, Enum):
    g = "g"
    ml = "ml"
    pcs = "pcs"


class StoreKind(str, Enum):
    supermarket = "supermarket"
    local_shop = "local_shop"
    delivery_app = "delivery_app"
    other = "other"


class StockEventKind(str, Enum):
    purchase = "purchase"
    use = "use"
    set_remaining = "set_remaining"
    finish = "finish"


class Person(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    created_at: datetime = Field(default_factory=utcnow)


class Store(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    kind: StoreKind = Field(default=StoreKind.other)
    created_at: datetime = Field(default_factory=utcnow)


class Product(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    brand: Optional[str] = Field(default=None, index=True)
    category: Optional[str] = Field(default=None, index=True)
    barcode: Optional[str] = Field(default=None, index=True, unique=True)
    base_unit: BaseUnit
    # Typical package size in base units, e.g. 500 for a 500 g pack.
    package_size: Optional[float] = None
    # How many days it usually keeps after buying; new stock gets an expiry date from this.
    shelf_life_days: Optional[int] = None
    created_at: datetime = Field(default_factory=utcnow)


class BarcodeLookup(SQLModel, table=True):
    """Cached answer from an online product database (e.g. Open Food Facts) for one barcode.

    found=False is cached too, so unknown barcodes aren't asked again on every photo; those
    entries are retried after a while. Products you confirm live in `product` and win over this.
    """

    code: str = Field(primary_key=True)  # canonical digits (app.barcode.codes.normalize_code)
    found: bool
    source: str  # which database answered, e.g. "openfoodfacts"
    name: Optional[str] = None
    brand: Optional[str] = None
    category: Optional[str] = None  # one of SARA's categories, if it could be mapped
    quantity_text: Optional[str] = None  # as the database gives it, e.g. "250 g"
    package_size: Optional[float] = None  # in base units
    base_unit: Optional[BaseUnit] = None
    fetched_at: datetime = Field(default_factory=utcnow)


class ProductAlias(SQLModel, table=True):
    """Other names for a product, e.g. how it is printed on a bill. Stored lowercase."""

    id: Optional[int] = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="product.id", index=True)
    alias: str = Field(index=True, unique=True)


class StockLot(SQLModel, table=True):
    """One purchased batch of a product, e.g. 'the 150 g toothpaste bought on 3 Jan'."""

    id: Optional[int] = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="product.id", index=True)
    store_id: Optional[int] = Field(default=None, foreign_key="store.id")
    quantity: float  # base units at purchase
    remaining: float  # last confirmed amount, base units
    remaining_at: datetime = Field(default_factory=utcnow)  # when `remaining` was confirmed
    purchased_at: datetime = Field(default_factory=utcnow)
    expires_on: Optional[date] = Field(default=None, index=True)  # printed date, or from shelf life
    opened_at: Optional[datetime] = None
    finished_at: Optional[datetime] = Field(default=None, index=True)


class ShoppingItem(SQLModel, table=True):
    """Something to buy. Linked to a product when known; free text otherwise ("birthday candles").
    Buying the product (new stock) ticks its open entry off automatically."""

    id: Optional[int] = Field(default=None, primary_key=True)
    product_id: Optional[int] = Field(default=None, foreign_key="product.id", index=True)
    name: str  # the product's name when added, or the free text
    quantity_note: Optional[str] = None  # e.g. "2 kg", "the big pack"
    added_by: Optional[int] = Field(default=None, foreign_key="person.id")
    source: str = "manual"  # manual, low_stock (prediction, later), ...
    created_at: datetime = Field(default_factory=utcnow)
    done_at: Optional[datetime] = Field(default=None, index=True)


class StockEvent(SQLModel, table=True):
    """History of what happened to a lot; prediction learns from this later."""

    id: Optional[int] = Field(default=None, primary_key=True)
    lot_id: int = Field(foreign_key="stocklot.id", index=True)
    kind: StockEventKind
    # purchase: amount bought; use: amount used; set_remaining: new remaining; finish: none
    amount: Optional[float] = None
    person_id: Optional[int] = Field(default=None, foreign_key="person.id")
    note: Optional[str] = None
    at: datetime = Field(default_factory=utcnow)
