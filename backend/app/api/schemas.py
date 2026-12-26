"""Request and response shapes for the API."""

from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import BaseUnit, StoreKind


class _Read(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# people
class PersonCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class PersonRead(_Read):
    id: int
    name: str


# stores
class StoreCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: StoreKind = StoreKind.other


class StoreRead(_Read):
    id: int
    name: str
    kind: StoreKind


# products
class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    brand: Optional[str] = None
    category: Optional[str] = None
    barcode: Optional[str] = None
    base_unit: BaseUnit = Field(description="How it is measured: g, ml or pcs")
    package_size: Optional[str] = Field(default=None, examples=["500 g", "1 L", "6 pcs"])
    aliases: list[str] = Field(default_factory=list, description="Other names, e.g. as printed on bills")
    shelf_life_days: Optional[int] = Field(default=None, ge=0, le=3650,
                                           description="How long it usually keeps; sets expiry dates")


class ProductUpdate(BaseModel):
    name: Optional[str] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    barcode: Optional[str] = None
    package_size: Optional[str] = None
    shelf_life_days: Optional[int] = Field(default=None, ge=0, le=3650)


class ProductRead(_Read):
    id: int
    name: str
    brand: Optional[str]
    category: Optional[str]
    barcode: Optional[str]
    base_unit: BaseUnit
    package_size: Optional[float]
    package_size_display: Optional[str] = None
    shelf_life_days: Optional[int] = None
    aliases: list[str] = []


class AliasCreate(BaseModel):
    alias: str = Field(min_length=1, max_length=120)


# stock
class LotCreate(BaseModel):
    product_id: int
    amount: float = Field(gt=0, examples=[500])
    unit: str = Field(examples=["g", "kg", "ml", "l", "pcs"])
    store_id: Optional[int] = None
    purchased_at: Optional[datetime] = None
    expires_on: Optional[date] = Field(default=None, description="Printed date; empty = from shelf life")
    person_id: Optional[int] = None
    note: Optional[str] = None


class LotRead(_Read):
    id: int
    product_id: int
    store_id: Optional[int]
    quantity: float
    remaining: float
    remaining_display: str = ""
    purchased_at: datetime
    expires_on: Optional[date]
    opened_at: Optional[datetime]
    finished_at: Optional[datetime]


class UseRequest(BaseModel):
    amount: float = Field(gt=0)
    unit: str
    person_id: Optional[int] = None
    note: Optional[str] = None


class RemainingRequest(BaseModel):
    fraction: Optional[float] = Field(default=None, ge=0, le=1, description="0.5 = half left")
    amount: Optional[float] = Field(default=None, ge=0)
    unit: Optional[str] = None
    person_id: Optional[int] = None
    note: Optional[str] = None


class FinishRequest(BaseModel):
    person_id: Optional[int] = None
    note: Optional[str] = None


class InventoryItem(BaseModel):
    product_id: int
    name: str
    brand: Optional[str]
    category: Optional[str]
    base_unit: BaseUnit
    remaining: float
    remaining_display: str
    active_lots: int
    oldest_purchase: datetime
    next_expiry: Optional[date]
    on_shopping_list: bool


class UseResultRead(BaseModel):
    used: float
    used_display: str
    short: float = Field(description="Asked for but not in stock (the count may have been low)")
    lots: list[LotRead]


class ExpiringLot(BaseModel):
    lot_id: int
    product_id: int
    name: str
    brand: Optional[str]
    remaining_display: str
    expires_on: date
    days_left: int  # negative = already expired


# shopping
class ShoppingCreate(BaseModel):
    product_id: Optional[int] = None
    name: Optional[str] = Field(default=None, max_length=120, description="Free text when there's no product")
    quantity_note: Optional[str] = Field(default=None, max_length=60, examples=["2 kg"])
    person_id: Optional[int] = None


class ShoppingRead(_Read):
    id: int
    product_id: Optional[int]
    name: str
    quantity_note: Optional[str]
    added_by: Optional[int]
    source: str
    created_at: datetime
    done_at: Optional[datetime]
