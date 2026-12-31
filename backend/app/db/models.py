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
    remove = "remove"  # taken out of stock without being used (added by mistake, thrown away)


class Person(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)  # the full name, "Raj Sharma" (kept in step with the parts)
    first_name: str = ""  # what SARA calls them
    last_name: Optional[str] = None  # empty for people added before last names were asked (she asks)
    name_asked_at: Optional[datetime] = None  # when SARA last asked their last name or if they were here before
    former_answered_at: Optional[datetime] = None  # when they said whether they're someone she remembers
    morning_at: Optional[str] = "05:00"  # their morning summary is given from this local "HH:MM" (app.planner); empty = off
    morning_said_on: Optional[date] = None  # the last day it was said
    morning_queued_on: Optional[date] = None  # the day it waits in GET /announcements (their first talk was a command)
    morning_words: Optional[str] = None  # JSON {"on", "text", "details"}: today's summary, made once
    created_at: datetime = Field(default_factory=utcnow)


class FormerPerson(SQLModel, table=True):
    """Someone whose profile was deleted. SARA still remembers them: her bond, what she learnt and
    their voice recordings point here, until a new profile with the same full name turns out to be
    them (app.people)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True)  # the full name
    first_name: str = ""
    last_name: Optional[str] = None
    deleted_at: datetime = Field(default_factory=utcnow)


class Store(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True)
    kind: StoreKind = Field(default=StoreKind.other)
    created_at: datetime = Field(default_factory=utcnow)


class StoreAlias(SQLModel, table=True):
    """Other names a store goes by, e.g. the company name on its bills ("Blink Commerce Private
    Limited" for Blinkit). Stored normalized (app.ingest.catalog.store_key)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    store_id: int = Field(foreign_key="store.id", index=True)
    alias: str = Field(index=True, unique=True)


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
    # Personal (soap, shampoo): each person has their own stock and rate. Shared otherwise.
    personal: bool = False
    # Warn this many days before it runs out (empty = SARA_ALERT_DAYS).
    lead_days: Optional[int] = None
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
    traits: Optional[str] = None  # JSON {"vegetarian": "yes", "contains peanuts": "yes"} from labels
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
    # Whose it is, for personal products (the person who uses it, not who bought it).
    owner_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)


class Routine(SQLModel, table=True):
    """How fast a product is used, as told ("we drink 1 L of milk a day", "a soap lasts me 3
    weeks"). For a personal product, one per person; otherwise person_id is empty (the household).
    Prediction blends this with the rate learned from the stock history."""

    id: Optional[int] = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="product.id", index=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id")
    per_day: float  # base units a day
    note: Optional[str] = None  # as told, e.g. "2 people, twice a day"
    updated_at: datetime = Field(default_factory=utcnow)


class Setting(SQLModel, table=True):
    """A choice that can change while SARA runs ("voice": "sara-hindi", "command_model":
    "claude-haiku"), set by voice or PUT /settings. It wins over the .env value."""

    key: str = Field(primary_key=True)
    value: str
    updated_at: datetime = Field(default_factory=utcnow)


class ShoppingItem(SQLModel, table=True):
    """Something to buy. Linked to a product when known; free text otherwise ("birthday candles").
    Buying the product (new stock) ticks its open entry off automatically."""

    id: Optional[int] = Field(default=None, primary_key=True)
    product_id: Optional[int] = Field(default=None, foreign_key="product.id", index=True)
    name: str  # the product's name when added, or the free text
    quantity_note: Optional[str] = None  # e.g. "2 kg", "the big pack"
    added_by: Optional[int] = Field(default=None, foreign_key="person.id")
    for_id: Optional[int] = Field(default=None, foreign_key="person.id")  # whose it is ("for Raj"); empty = everyone
    source: str = "manual"  # manual, voice, finished (ran out), ...
    created_at: datetime = Field(default_factory=utcnow)
    done_at: Optional[datetime] = Field(default=None, index=True)


class DraftStatus(str, Enum):
    open = "open"  # waiting for review
    confirmed = "confirmed"  # items went into stock
    discarded = "discarded"


class Draft(SQLModel, table=True):
    """One shopping trip or photo session waiting for review before anything enters stock."""

    id: Optional[int] = Field(default=None, primary_key=True)
    status: DraftStatus = Field(default=DraftStatus.open, index=True)
    source: str = "upload"  # upload (phone / HMI), camera (ESP32-CAM), manual (typed in)
    image_kind: Optional[str] = None
    hints: Optional[str] = None
    store_id: Optional[int] = Field(default=None, foreign_key="store.id")
    person_id: Optional[int] = Field(default=None, foreign_key="person.id")
    purchased_at: Optional[datetime] = None  # empty = when confirmed
    notes: Optional[str] = None
    warnings: Optional[str] = None  # JSON list
    # The AI call, kept for comparing models later
    model_id: Optional[str] = None
    ai_used: bool = False
    ai_latency_ms: Optional[int] = None
    ai_input_tokens: Optional[int] = None
    ai_output_tokens: Optional[int] = None
    ai_cost_usd: Optional[float] = None
    ai_raw: Optional[str] = None  # the model's raw answer
    # The bill, when there is one: as read by the AI, editable in review. Amounts in rupees.
    has_bill: bool = False
    bill_store_name: Optional[str] = None  # the name customers know, e.g. "Blinkit"
    bill_store_legal_name: Optional[str] = None  # the company printed on the bill
    bill_store_kind: Optional[str] = None
    bill_number: Optional[str] = None
    bill_discount: Optional[float] = None  # bill-level discount not already in the line totals
    bill_tax: Optional[float] = None  # tax added on top of the line totals (rare)
    bill_charges: Optional[str] = None  # JSON [{"name": "Delivery fee", "amount": 25}]
    bill_total: Optional[float] = None  # amount paid, as printed
    bill_ai_raw: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)
    closed_at: Optional[datetime] = None


class DraftPhoto(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    draft_id: int = Field(foreign_key="draft.id", index=True)
    position: int  # 1-based, in upload order
    sha256: str = Field(index=True)
    file: str  # path under the data folder, e.g. uploads/<sha256>.jpg
    role: str = "photo"  # photo (groceries) or bill (receipt photo, screenshot or PDF)
    media_type: str = "image/jpeg"


class DraftItem(SQLModel, table=True):
    """One line of a draft. `ai_original` keeps what the AI/barcode step said, before edits."""

    id: Optional[int] = Field(default=None, primary_key=True)
    draft_id: int = Field(foreign_key="draft.id", index=True)
    position: int
    origin: str = "ai"  # ai, barcode, bill, user
    removed: bool = False  # deleted in review (kept: tells us what the AI got wrong)
    add_to_stock: bool = True  # False: bought but not kept at home (carry bag, a gift)
    name: str
    brand: Optional[str] = None
    variant: Optional[str] = None
    category: Optional[str] = None
    count: Optional[float] = None
    count_kind: Optional[str] = None  # piece | package
    package_size: Optional[float] = None
    package_unit: Optional[str] = None
    estimated_weight: Optional[float] = None
    weight_unit: Optional[str] = None
    barcode: Optional[str] = None
    price: Optional[float] = None  # what the line cost in total (the bill's line total)
    unit_price: Optional[float] = None  # per pack or unit, as printed
    bill_text: Optional[str] = None  # the line as printed on the bill, e.g. "TATA SLT 1KG"
    bill_match: Optional[str] = None  # how a photo item was matched to its bill line
    confidence: Optional[float] = None
    notes: Optional[str] = None
    expires_on: Optional[date] = None
    product_id: Optional[int] = Field(default=None, foreign_key="product.id")
    barcode_seen_by: Optional[str] = None
    facts_from: Optional[str] = None
    warnings: Optional[str] = None  # JSON list
    ai_original: Optional[str] = None  # JSON of the item as first produced
    lot_id: Optional[int] = Field(default=None, foreign_key="stocklot.id")  # set when confirmed
    # whose a personal product is (empty: whoever shopped); ignored for shared products
    owner_id: Optional[int] = Field(default=None, foreign_key="person.id")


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


class Purchase(SQLModel, table=True):
    """One shopping trip or order and what it cost, in rupees.
    total = items_total - discount + tax + charges (as printed, when there was a bill)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    store_id: Optional[int] = Field(default=None, foreign_key="store.id", index=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id")
    draft_id: Optional[int] = Field(default=None, foreign_key="draft.id", index=True)
    purchased_at: datetime = Field(default_factory=utcnow, index=True)
    source: str = "bill"  # bill, photos (prices typed in review), manual
    bill_number: Optional[str] = None
    items_total: Optional[float] = None  # sum of the line totals
    discount: float = 0  # bill-level, shared over the lines in proportion to their price
    tax: float = 0  # added on top of the line totals, shared the same way
    charges: float = 0  # delivery, handling, packaging, tips: not part of any product's price
    charges_detail: Optional[str] = None  # JSON [{"name": ..., "amount": ...}]
    total: Optional[float] = None  # what was paid
    note: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)


class PurchaseLine(SQLModel, table=True):
    """One bought item. `paid` includes its share of bill-level discounts and taxes, so
    `unit_price` (paid per g, ml or piece) compares fairly across stores."""

    id: Optional[int] = Field(default=None, primary_key=True)
    purchase_id: int = Field(foreign_key="purchase.id", index=True)
    product_id: Optional[int] = Field(default=None, foreign_key="product.id", index=True)
    lot_id: Optional[int] = Field(default=None, foreign_key="stocklot.id")
    description: str  # as printed on the bill, or the item's name
    category: Optional[str] = None
    quantity: Optional[float] = None  # base units
    base_unit: Optional[BaseUnit] = None
    line_total: Optional[float] = None  # as printed
    paid: Optional[float] = None
    unit_price: Optional[float] = None  # paid / quantity
    added_to_stock: bool = True


class PriceNote(SQLModel, table=True):
    """A price seen without buying, e.g. 'Aashirvaad atta 5 kg is Rs 245 at DMart'."""

    id: Optional[int] = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="product.id", index=True)
    store_id: int = Field(foreign_key="store.id", index=True)
    price: float
    quantity: float  # base units the price is for
    unit_price: float
    observed_at: datetime = Field(default_factory=utcnow)
    note: Optional[str] = None


class VoiceCommand(SQLModel, table=True):
    """One spoken or typed command, what SARA understood and what it changed, so the last
    change can be undone ("undo", "cancel that")."""

    id: Optional[int] = Field(default=None, primary_key=True)
    source: str = "voice"  # voice (HMI or phone recording) or text (typed)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id")  # who spoke, if known
    text: str  # what was said, as transcribed
    english: Optional[str] = None
    language: Optional[str] = None  # the language spoken ("en", "hi", "hi-en"): replies are said in it
    actions: Optional[str] = None  # JSON: the model's actions, as understood
    reply: str = ""
    # done (carried out, or nothing to do), pending (waiting for yes/no), cancelled or expired
    status: str = Field(default="done", index=True)
    pending_actions: Optional[str] = None  # JSON: the actions to run on "yes"
    # JSON: the actions to run on "no", when "no" is an answer rather than "cancel" ("Juice is
    # shared by everyone. Should it be just yours?": no adds it to the shared stock)
    if_no: Optional[str] = None
    changed: bool = False  # whether anything in stock or the shopping list changed
    # JSON: rows created and values before the change, used by undo (app.commands.act)
    changes: Optional[str] = None
    model_id: Optional[str] = None
    latency_ms: Optional[int] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)
    undone_at: Optional[datetime] = None
    # JSON, while SARA waits to hear who said it (app.voiceid): {"candidates": [ids], "actions": [...]}
    asked_who: Optional[str] = None


class Preference(SQLModel, table=True):
    """A like or dislike: of one product, a brand or a whole category, by one person or (person
    empty) by everyone. The shopping planner uses it: a disliked product is never picked, a liked
    one wins over a slightly cheaper one."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    product_id: Optional[int] = Field(default=None, foreign_key="product.id", index=True)
    brand: Optional[str] = Field(default=None, index=True)  # as said; matched without case
    category: Optional[str] = None
    liking: int  # -2 hate, -1 don't like, 1 like, 2 love
    note: Optional[str] = None  # "too sweet", "better than the old one"
    replaces_product_id: Optional[int] = Field(default=None, foreign_key="product.id")  # "new one is better"
    replaces_brand: Optional[str] = None  # "Amul is better than Mother Dairy"
    source: str = "manual"  # manual, voice, asked (answered "how was it?")
    created_at: datetime = Field(default_factory=utcnow)


class DietRule(SQLModel, table=True):
    """What someone (or, person empty, the whole home) never eats: vegetarian, vegan, eggless,
    jain, or avoid:<ingredient> ("avoid:peanuts"). Strict (an allergy): a product that might break
    it is left out when a safe one can be had."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    rule: str
    strict: bool = False
    note: Optional[str] = None
    source: str = "manual"
    created_at: datetime = Field(default_factory=utcnow)


class QualityWant(SQLModel, table=True):
    """A quality someone looks for (want 1) or avoids (want -1): "low sugar", "organic", "full
    cream". About one category, or anything (category empty)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    category: Optional[str] = None
    quality: str  # lower case
    want: int = 1
    source: str = "manual"
    created_at: datetime = Field(default_factory=utcnow)


class CategoryStyle(SQLModel, table=True):
    """How to spend on a category: cheapest, balanced (the default) or best."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    category: str
    style: str
    source: str = "manual"
    created_at: datetime = Field(default_factory=utcnow)


class ProductTrait(SQLModel, table=True):
    """Does a product have a trait ("vegetarian", "contains peanuts", "low sugar")? yes, no or
    unknown, and who said so (openfoodfacts, name, a model). Kept, so each is checked rarely."""

    id: Optional[int] = Field(default=None, primary_key=True)
    key: str = Field(index=True)  # normalized "brand name" (app.reviews.service.review_key)
    trait: str = Field(index=True)
    value: str  # yes, no, unknown
    source: str
    checked_at: datetime = Field(default_factory=utcnow)


class TasteSignal(SQLModel, table=True):
    """A hint of what someone likes, from what they did rather than said: they swapped the
    planner's pick for another (the new one up, the old one down). Learned, so it never blocks."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    product_id: Optional[int] = Field(default=None, foreign_key="product.id")
    brand: Optional[str] = None
    category: Optional[str] = None
    delta: float
    source: str  # choice
    created_at: datetime = Field(default_factory=utcnow)


class TasteQuestion(SQLModel, table=True):
    """"How did you like the new Colgate?": asked once, when the first pack of a product is
    finished. Answered by voice or on the screen; the answer becomes a Preference."""

    id: Optional[int] = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="product.id", index=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id")
    asked_at: datetime = Field(default_factory=utcnow, index=True)
    answered_at: Optional[datetime] = None
    preference_id: Optional[int] = Field(default=None, foreign_key="preference.id")


class ShopChoice(SQLModel, table=True):
    """Which product of a shopping app stands for one of ours, once someone picked or corrected
    it. Used next time if it still comes up in the app's search."""

    id: Optional[int] = Field(default=None, primary_key=True)
    app_id: str = Field(index=True)
    product_id: int = Field(foreign_key="product.id", index=True)
    offer_key: str  # the app's own product id (Zepto pvid, Instamart spinId)
    name: str
    pack: Optional[str] = None
    person_id: Optional[int] = Field(default=None, foreign_key="person.id")
    created_at: datetime = Field(default_factory=utcnow)


class OfferCache(SQLModel, table=True):
    """One search of a shopping app and what it found, kept a short while (prices change)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    app_id: str = Field(index=True)
    query: str = Field(index=True)
    offers: str  # JSON list of app.shops.base.Offer
    fetched_at: datetime = Field(default_factory=utcnow, index=True)


class AppBill(SQLModel, table=True):
    """A bill a shopping app showed for a cart (a preview: nothing was ordered). Its fees teach
    SARA what the app charges."""

    id: Optional[int] = Field(default=None, primary_key=True)
    app_id: str = Field(index=True)
    items_total: Optional[float] = None  # rupees, before fees
    fees: str = "[]"  # JSON [{"name", "amount", "was"}]
    total: float
    lines: str = "[]"  # JSON [{"name", "quantity", "price"}]
    created_at: datetime = Field(default_factory=utcnow, index=True)


class ProductReview(SQLModel, table=True):
    """What the public thinks of a product: a shopping app's star rating, or a summary of reviews
    found on the web. Kept for a while, so each product is looked up rarely."""

    id: Optional[int] = Field(default=None, primary_key=True)
    key: str = Field(index=True)  # normalized "brand name" (app.reviews.base.review_key)
    source: str  # web, or a shopping app's id
    rating: Optional[float] = None  # out of 5
    rating_count: Optional[int] = None
    summary: Optional[str] = None
    sources: Optional[str] = None  # JSON list of web addresses the summary came from
    model_id: Optional[str] = None
    fetched_at: datetime = Field(default_factory=utcnow, index=True)


class AiUsage(SQLModel, table=True):
    """One model call and what it cost, for GET /ai/usage (photos and bills are counted on their
    Draft instead)."""

    id: Optional[int] = Field(default=None, primary_key=True)
    purpose: str = Field(index=True)  # command, speech, traits, reviews
    model_id: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Optional[float] = None
    latency_ms: Optional[int] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


class ProfileChat(SQLModel, table=True):
    """A short getting-to-know-you chat with one person, started when they are added (or with
    "get to know me"). SARA asks one casual question at a time; what it hears is saved as facts,
    likes and diet rules through ordinary commands, so undo works as usual."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: int = Field(foreign_key="person.id", index=True)
    status: str = Field(default="open", index=True)  # open, done, stopped (gave up, or said something else)
    purpose: str = "get_to_know"  # get_to_know, reconnect ("were you here before?") or last_name
    source: str = "voice"  # voice or screen
    question: Optional[str] = None  # the question waiting for an answer
    queued: Optional[str] = None  # asked after a yes/no that SARA needed first (pending_command_id)
    pending_command_id: Optional[int] = Field(default=None, foreign_key="voicecommand.id")
    asked: int = 0  # questions asked so far
    turns: str = "[]"  # JSON: [{"q": ..., "a": ...}], what was asked and answered
    command_ids: str = "[]"  # JSON: the commands that saved what was heard (for the summary)
    started_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow, index=True)


class PersonFact(SQLModel, table=True):
    """Something about a person that isn't a like or a rule: "college until 5 pm on weekdays",
    "plays badminton", "2 cups of tea a day". For planning their day and meals later."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    former_id: Optional[int] = Field(default=None, foreign_key="formerperson.id", index=True)  # deleted: remembered
    topic: str = "other"  # work, routine, food, drink, cooking, hobby, other
    fact: str  # a short phrase without their name
    source: str = "voice"  # voice, chat or manual
    chat_id: Optional[int] = Field(default=None, foreign_key="profilechat.id")
    created_at: datetime = Field(default_factory=utcnow)


class VoiceSample(SQLModel, table=True):
    """A person's spoken answer from their getting-to-know-you chat, kept on the Jetson (never
    sent anywhere) for recognising their voice later. The file is under data/voices/."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    former_id: Optional[int] = Field(default=None, foreign_key="formerperson.id", index=True)  # deleted: remembered
    path: str  # relative to the data folder
    seconds: Optional[float] = None
    chat_id: Optional[int] = Field(default=None, foreign_key="profilechat.id")
    created_at: datetime = Field(default_factory=utcnow)


class Voiceprint(SQLModel, table=True):
    """What a person's voice sounds like to SARA's speaker model: one embedding from one
    recording (app.voiceid). Made and kept on the Jetson only. `person_id` and `former_id` both
    empty: from a recording she asked "who was that?" about (`command_id`), not answered yet."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    former_id: Optional[int] = Field(default=None, foreign_key="formerperson.id", index=True)  # deleted: remembered
    embedding: bytes  # float32, unit length
    model: str  # the speaker model's file name: prints from another model aren't compared
    # sample (a kept chat answer), learn ("learn my voice"), command (a /voice recording she
    # was sure about), asked (one she asked about and was told)
    source: str = "sample"
    voice_sample_id: Optional[int] = Field(default=None, foreign_key="voicesample.id")
    command_id: Optional[int] = Field(default=None, foreign_key="voicecommand.id")
    created_at: datetime = Field(default_factory=utcnow)


class Bond(SQLModel, table=True):
    """How SARA feels about one person (person empty: someone she doesn't know), changed a little
    by every exchange (app.persona). Never shown on the screen. Numbers are -100..100."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    former_id: Optional[int] = Field(default=None, foreign_key="formerperson.id", index=True)  # deleted: remembered
    warmth: float = 0  # how fond she is of them
    trust: float = 0
    play: float = 0  # how much teasing and joking she does with them
    flirt: float = 0  # how happily she plays along when they flirt
    annoyed: float = 0  # fades: halves every SARA_BOND_ANNOYANCE_HALF_LIFE_HOURS
    annoyed_at: Optional[datetime] = None  # when `annoyed` was last worked out
    style: str = ""  # how they talk to her ("nerdy, Hinglish, short")
    stance: str = ""  # her own note on how she wants to be with them
    talks: int = 0  # exchanges so far
    stance_talks: int = 0  # `talks` when the stance was last written
    last_talk_at: Optional[datetime] = None
    returned_at: Optional[datetime] = None  # they came back after deleting their profile (told to her once)
    created_at: datetime = Field(default_factory=utcnow)


class Reminder(SQLModel, table=True):
    """Something SARA says at a time (app.planner): "call mom at 6". For one person, or everyone
    (person empty). Said by the HMI from GET /announcements; repeating ones move on once said."""

    id: Optional[int] = Field(default=None, primary_key=True)
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    text: str  # what to do, as said: "call mom"
    due_at: datetime = Field(index=True)  # the next time it is due (UTC)
    repeat: str = "none"  # none, daily, weekdays, weekly, monthly, yearly, or days: "mon,thu"
    anchor_day: Optional[int] = None  # monthly and yearly: the day of the month it was set for (the 31st)
    important: bool = False  # asked again (nags) until it's done
    nags: int = 0  # times it was asked again
    nag_at: Optional[datetime] = None  # said, not done yet: when to ask again (important ones)
    status: str = Field(default="open", index=True)  # open, said, done, missed or cancelled
    created_by: Optional[int] = Field(default=None, foreign_key="person.id")
    words: Optional[str] = None  # her words for it, made once when it is due
    said_at: Optional[datetime] = None
    told_at: Optional[datetime] = None  # a missed one, told the next time they talked to her
    created_at: datetime = Field(default_factory=utcnow)


class Recipe(SQLModel, table=True):
    """A dish as SARA cooks it (app.meals): what it needs for `servings`, and its steps once asked.
    Kept, so the same dish is checked, cooked and planned the same way each time, without asking a
    model again."""

    id: Optional[int] = Field(default=None, primary_key=True)
    key: str = Field(index=True, unique=True)  # the name in lower case, letters only: "paneer butter masala"
    name: str  # as people at home call it: "Paneer Butter Masala"
    servings: int = 2  # what `ingredients` are for
    minutes: Optional[int] = None  # about how long it takes
    ingredients: str  # JSON [{name, product_id, amount, unit (g, ml or pcs), must, instead, note}]
    steps: Optional[str] = None  # JSON list of steps, once someone asked how to make it
    model_id: Optional[str] = None
    created_at: datetime = Field(default_factory=utcnow)


class MealPlan(SQLModel, table=True):
    """One planned meal (app.meals.plan): what's cooked on a day, for everyone (person empty) or
    one person."""

    id: Optional[int] = Field(default=None, primary_key=True)
    day: date = Field(index=True)  # local date
    meal: str = "dinner"  # breakfast, lunch, dinner or snack
    dish: str
    recipe_id: Optional[int] = Field(default=None, foreign_key="recipe.id")
    servings: int = 2
    person_id: Optional[int] = Field(default=None, foreign_key="person.id", index=True)
    status: str = "planned"  # planned, cooked or skipped
    cooked_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)
