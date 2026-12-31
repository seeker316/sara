"""Request and response shapes for the API."""

from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import BaseUnit, StoreKind


class _Read(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# people
class PersonCreate(BaseModel):
    """A first and a last name (so two Rajs aren't mixed up). `name` ("Raj Sharma") also works:
    the first word is the first name, the rest the last name."""

    first_name: Optional[str] = Field(None, max_length=40)
    last_name: Optional[str] = Field(None, max_length=40)
    name: Optional[str] = Field(None, max_length=80)


class PersonUpdate(PersonCreate):
    """A new name (any of the name fields), and/or when their morning summary is said."""

    morning_at: Optional[str] = Field(None, pattern=r"^\d{1,2}:\d{2}$", examples=["07:30"],
                                      description="Their morning summary is given from this local time, before 12; null = off")


class PersonRead(_Read):
    id: int
    name: str  # the full name
    first_name: str
    last_name: Optional[str] = None  # empty for people added before last names (SARA asks them)
    morning_at: Optional[str] = None  # "05:00": their morning summary is given from then (first talk); None = off


class PersonDeleted(BaseModel):
    """What deleting someone changed. Their history (who bought or used what) stays, without the name."""

    deleted: str  # the name
    stock_lots: int  # their personal stock lots (in use), now nobody's, or given_to's
    given_to: Optional[str] = None  # who got their stock, if anyone
    routines_removed: int
    preferences_removed: int = 0  # their likes, dislikes, diet rules, qualities and spending styles
    list_entries_for_everyone: int  # shopping-list entries that were for them
    remembered: bool = False  # SARA still remembers them (her bond, what she learnt, their voice) if they come back
    facts_removed: int = 0  # what SARA knew about them (PersonFact)
    voice_samples_removed: int = 0  # their kept recordings, files too


class ChatAnswer(BaseModel):
    text: str = Field(min_length=1, max_length=500, description="What they answered, typed or picked")


class ChatTurnRead(BaseModel):
    """Where a getting-to-know chat is. Show `reply` (and play `speech_url`); when `pending`,
    show ✓ / ✗ for `command_id` (POST /voice/{id}/confirm or /cancel: their reply goes on with
    the chat); when `status` is open and `question` is set, take the answer."""

    chat_id: int
    person_id: int
    person: str
    status: str  # open, done or stopped
    reply: str  # what SARA says now: a reaction and the next question, or what it noted at the end
    question: Optional[str] = None  # the question waiting for an answer
    pending: bool = False  # waiting for a yes or no first ("Note that you are vegetarian?")
    command_id: Optional[int] = None  # the command this saved or asks about (undo, ✓ / ✗)
    asked: int  # questions asked so far
    max_questions: int
    noted: list[str] = []  # what this chat saved so far ("plays badminton", "loves rajma chawal")
    speech_url: Optional[str] = None


class FactCreate(BaseModel):
    fact: str = Field(min_length=1, max_length=200, description="e.g. 'college 9 to 5 on weekdays'")
    topic: str = "other"  # work, routine, food, drink, cooking, hobby, health, other


class FactRead(_Read):
    id: int
    person_id: int
    topic: str
    fact: str
    source: str  # chat, voice or manual
    created_at: datetime


class VoiceSampleRead(_Read):
    id: int
    person_id: int
    seconds: Optional[float]
    chat_id: Optional[int]
    created_at: datetime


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
    personal: bool = Field(default=False, description="Each person has their own (soap); default shared")
    lead_days: Optional[int] = Field(default=None, ge=0, le=365,
                                     description="Warn this many days before it runs out; empty = default")


class ProductUpdate(BaseModel):
    name: Optional[str] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    barcode: Optional[str] = None
    package_size: Optional[str] = None
    shelf_life_days: Optional[int] = Field(default=None, ge=0, le=3650)
    personal: Optional[bool] = None
    lead_days: Optional[int] = Field(default=None, ge=0, le=365)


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
    personal: bool = False
    lead_days: Optional[int] = None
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
    person_id: Optional[int] = Field(default=None, description="Who bought or added it")
    owner_id: Optional[int] = Field(default=None, description="Personal products: whose it is (the user)")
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
    owner_id: Optional[int] = None


class UseRequest(BaseModel):
    amount: float = Field(gt=0)
    unit: str
    person_id: Optional[int] = None
    owner_id: Optional[int] = Field(default=None, description="Personal products: use this person's stock")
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


class OwnerStock(BaseModel):
    owner_id: Optional[int]  # None: stock nobody has claimed yet
    owner: Optional[str]
    remaining: float
    remaining_display: str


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
    personal: bool = False
    owners: list[OwnerStock] = Field(default_factory=list, description="Personal products: stock per person")


class UseResultRead(BaseModel):
    used: float
    used_display: str
    short: float = Field(description="Asked for but not in stock (the count may have been low)")
    lots: list[LotRead]
    question: Optional[str] = Field(None, description="When this finished the first pack of something new: "
                                    "\"How did you like the new Colgate Toothpaste?\" (it also waits in "
                                    "GET /preferences/questions)")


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
    person_id: Optional[int] = Field(default=None, description="Who added it")
    for_id: Optional[int] = Field(default=None, description="Whose it is (\"for Raj\"); empty = everyone")


class ShoppingRead(_Read):
    id: int
    product_id: Optional[int]
    name: str
    quantity_note: Optional[str]
    added_by: Optional[int]  # who added it
    for_id: Optional[int]  # whose it is; None = everyone
    for_name: Optional[str] = None  # that person's name
    label: str = ""  # to show or say: "Juice (2 L, for Prateek)"
    source: str  # manual, voice, finished (ran out)
    created_at: datetime
    done_at: Optional[datetime]


# prediction
class RoutineSet(BaseModel):
    """How fast it is used: `amount` `unit` every `every_days` days ("1 l" every 1 day,
    "1 pack" every 21 days)."""
    product_id: int
    person_id: Optional[int] = Field(default=None, description="Personal products: whose; empty = the household")
    amount: float = Field(gt=0, examples=[1])
    unit: str = Field(examples=["l", "g", "pcs", "pack"])
    every_days: float = Field(default=1, gt=0, le=3650)
    note: Optional[str] = Field(default=None, max_length=200, examples=["2 people, twice a day"])


class RoutineRead(BaseModel):
    id: int
    product_id: int
    name: str
    person_id: Optional[int]
    person: Optional[str]
    per_day: float
    per_day_display: str  # e.g. "1 L a day", "1 pc every 21 days"
    note: Optional[str]
    updated_at: datetime


class ForecastRead(BaseModel):
    product_id: int
    name: str
    brand: Optional[str]
    personal: bool
    owner_id: Optional[int]
    owner: Optional[str]
    base_unit: BaseUnit
    remaining: float  # last confirmed
    estimated: float  # today
    estimated_display: str
    in_stock: bool
    per_day: Optional[float]
    routine_per_day: Optional[float]
    learned_per_day: Optional[float]
    samples: int
    days_left: Optional[float]
    runs_out_on: Optional[date]
    lead_days: int
    status: str = Field(description="ok, low, out or unknown (no rate yet)")
    on_shopping_list: bool
    message: str  # e.g. "Raj's Dove Soap: about 2 days left"


class AlertRead(ForecastRead):
    where_to_buy: Optional[str] = None  # e.g. "Milk: cheapest at Blinkit, ₹56/L; ..."
    cheapest_store: Optional[str] = None
    # another product the people it's for like more, or one as liked for less (from past prices)
    suggestion: Optional[str] = None


class BondRead(BaseModel):
    """How SARA feels about one person (app.persona): hidden from the screen."""
    person_id: int
    warmth: float
    trust: float
    play: float
    flirt: float
    annoyed: float
    stance: Optional[str] = None  # her own note on how she wants to be with them
    style: Optional[str] = None  # how they talk to her
    talks: int
    last_talk_at: Optional[datetime] = None
    sara_mood: str
    sara_mood_strength: float
