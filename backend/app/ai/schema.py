"""What an AI model must return for a grocery photo, as Pydantic models and as a JSON Schema.

The JSON Schema is written by hand so it works with every provider's structured-output mode:
every object lists all its keys as required and sets additionalProperties to false, a missing
value is null, and there are no numeric constraints.
"""

import re
from datetime import date, datetime
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ImageKind(str, Enum):
    haul = "haul"  # several products in one photo
    single_item = "single_item"
    receipt = "receipt"  # bill, receipt or app invoice
    other = "other"


class CountKind(str, Enum):
    piece = "piece"  # loose countable produce: 6 onions
    package = "package"  # packaged goods: 2 packs of 500 g


CATEGORIES = [
    "vegetables", "fruits", "dairy", "eggs", "meat & fish", "bakery",
    "staples",  # rice, atta, dal, pulses, sugar, salt, oil
    "spices", "snacks", "beverages", "frozen", "ready to eat",
    "personal care", "household & cleaning", "other",
]

_COUNT_KIND_ALIASES = {
    "piece": "piece", "pieces": "piece", "pc": "piece", "pcs": "piece", "nos": "piece", "loose": "piece",
    "package": "package", "packages": "package", "pack": "package", "packs": "package",
    "packet": "package", "packets": "package", "bottle": "package", "bottles": "package",
    "box": "package", "boxes": "package", "can": "package", "cans": "package",
}


class ExtractedItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    brand: Optional[str] = None
    variant: Optional[str] = None
    category: Optional[str] = None
    count: Optional[float] = None
    count_kind: Optional[CountKind] = None
    package_size: Optional[float] = None
    package_unit: Optional[str] = None
    estimated_weight: Optional[float] = None
    weight_unit: Optional[str] = None
    barcode: Optional[str] = None
    price: Optional[float] = None
    confidence: float = 0.5
    notes: Optional[str] = None

    @field_validator("count_kind", mode="before")
    @classmethod
    def _normalize_count_kind(cls, value: Any) -> Any:
        if isinstance(value, str):
            return _COUNT_KIND_ALIASES.get(value.strip().lower(), value)
        return value

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp_confidence(cls, value: Any) -> Any:
        if value is None:
            return 0.5
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.5
        if number > 1:  # some models answer in percent
            number = number / 100
        return min(max(number, 0.0), 1.0)

    @field_validator("barcode", mode="before")
    @classmethod
    def _digits_only(cls, value: Any) -> Any:
        if value is None:
            return None
        digits = "".join(ch for ch in str(value) if ch.isdigit())
        return digits or None


class ExtractionResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    image_kind: ImageKind = ImageKind.other
    items: list[ExtractedItem]
    bill_images: list[int] = Field(default_factory=list)  # 1-based numbers of images that are bills
    notes: Optional[str] = None

    @field_validator("bill_images", mode="before")
    @classmethod
    def _numbers(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return []
        numbers = []
        for entry in value:
            try:
                numbers.append(int(entry))
            except (TypeError, ValueError):
                pass
        return sorted(set(numbers))

    @field_validator("image_kind", mode="before")
    @classmethod
    def _normalize_kind(cls, value: Any) -> Any:
        if isinstance(value, str):
            key = value.strip().lower().replace(" ", "_").replace("-", "_")
            return key if key in ImageKind._value2member_map_ else ImageKind.other
        return value or ImageKind.other


def _nullable(json_type: str) -> dict:
    return {"type": [json_type, "null"]}


def _nullable_enum(values: list[str]) -> dict:
    return {"anyOf": [{"type": "string", "enum": values}, {"type": "null"}]}


_ITEM_PROPERTIES = {
    "name": {"type": "string"},
    "brand": _nullable("string"),
    "variant": _nullable("string"),
    "category": _nullable("string"),
    "count": _nullable("number"),
    "count_kind": _nullable_enum([k.value for k in CountKind]),
    "package_size": _nullable("number"),
    "package_unit": _nullable("string"),
    "estimated_weight": _nullable("number"),
    "weight_unit": _nullable("string"),
    "barcode": _nullable("string"),
    "price": _nullable("number"),
    "confidence": {"type": "number"},
    "notes": _nullable("string"),
}

EXTRACTION_JSON_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "image_kind": {"type": "string", "enum": [k.value for k in ImageKind]},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": _ITEM_PROPERTIES,
                "required": list(_ITEM_PROPERTIES),
                "additionalProperties": False,
            },
        },
        "bill_images": {"type": "array", "items": {"type": "integer"}},
        "notes": _nullable("string"),
    },
    "required": ["image_kind", "items", "bill_images", "notes"],
    "additionalProperties": False,
}


# ---------- bills ----------

class LineType(str, Enum):
    product = "product"  # something kept at home: goes into stock
    non_stock = "non_stock"  # carry bag, gift wrap, a service, a deposit


_STORE_KINDS = ("supermarket", "local_shop", "delivery_app", "other")
_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y",
                 "%d %b %Y", "%d-%b-%Y", "%d %B %Y", "%d %b, %Y", "%b %d, %Y", "%B %d, %Y")


_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def _number(value: Any) -> Any:
    """Models sometimes answer "1,250.00" or "Rs 56" instead of a number."""
    if isinstance(value, str):
        match = _NUMBER_RE.search(value.replace(",", ""))
        return float(match.group()) if match else None
    return value


class BillLine(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str  # the line as printed
    name: str
    brand: Optional[str] = None
    variant: Optional[str] = None
    category: Optional[str] = None
    count_kind: Optional[CountKind] = None
    quantity: Optional[float] = None
    unit: Optional[str] = None  # kg, g, l, ml, pcs; empty = a number of packs
    package_size: Optional[float] = None
    package_unit: Optional[str] = None
    unit_price: Optional[float] = None
    line_total: Optional[float] = None
    barcode: Optional[str] = None
    line_type: LineType = LineType.product
    image: Optional[int] = None  # 1-based image the line is in
    confidence: float = 0.5

    _count_kind = field_validator("count_kind", mode="before")(ExtractedItem._normalize_count_kind.__func__)
    _confidence = field_validator("confidence", mode="before")(ExtractedItem._clamp_confidence.__func__)
    _barcode = field_validator("barcode", mode="before")(ExtractedItem._digits_only.__func__)

    @field_validator("quantity", "package_size", "unit_price", "line_total", mode="before")
    @classmethod
    def _numbers(cls, value: Any) -> Any:
        return _number(value)

    @field_validator("line_type", mode="before")
    @classmethod
    def _line_type(cls, value: Any) -> Any:
        if isinstance(value, str):
            key = value.strip().lower().replace("-", "_").replace(" ", "_")
            return LineType.non_stock if key in ("non_stock", "nonstock", "service", "other") else LineType.product
        return value or LineType.product


class BillCharge(BaseModel):
    name: str
    amount: float

    @field_validator("amount", mode="before")
    @classmethod
    def _amount(cls, value: Any) -> Any:
        return _number(value)


class BillResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    store_name: Optional[str] = None
    store_legal_name: Optional[str] = None
    store_kind: Optional[str] = None
    bill_number: Optional[str] = None
    bill_date: Optional[date] = None
    lines: list[BillLine]
    discount: Optional[float] = None
    tax_added: Optional[float] = None
    charges: list[BillCharge] = Field(default_factory=list)
    total: Optional[float] = None
    notes: Optional[str] = None

    @field_validator("store_kind", mode="before")
    @classmethod
    def _store_kind(cls, value: Any) -> Any:
        if isinstance(value, str):
            key = value.strip().lower().replace(" ", "_").replace("-", "_")
            return key if key in _STORE_KINDS else "other"
        return None

    @field_validator("bill_date", mode="before")
    @classmethod
    def _date(cls, value: Any) -> Any:
        """Day first, as Indian bills print it; anything unreadable becomes null."""
        if not isinstance(value, str) or not value.strip():
            return None if not isinstance(value, date) else value
        text = value.strip()[:20]
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            return None

    @field_validator("discount", "tax_added", "total", mode="before")
    @classmethod
    def _numbers(cls, value: Any) -> Any:
        return _number(value)

    @field_validator("charges", mode="before")
    @classmethod
    def _charges(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return []
        return [c for c in value if isinstance(c, dict) and c.get("name") and _number(c.get("amount")) is not None]


def _closed(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


_LINE_PROPERTIES = {
    "text": {"type": "string"},
    "name": {"type": "string"},
    "brand": _nullable("string"),
    "variant": _nullable("string"),
    "category": _nullable("string"),
    "count_kind": _nullable_enum([k.value for k in CountKind]),
    "quantity": _nullable("number"),
    "unit": _nullable("string"),
    "package_size": _nullable("number"),
    "package_unit": _nullable("string"),
    "unit_price": _nullable("number"),
    "line_total": _nullable("number"),
    "barcode": _nullable("string"),
    "line_type": {"type": "string", "enum": [t.value for t in LineType]},
    "image": _nullable("integer"),
    "confidence": {"type": "number"},
}

BILL_JSON_SCHEMA: dict = _closed({
    "store_name": _nullable("string"),
    "store_legal_name": _nullable("string"),
    "store_kind": _nullable_enum(list(_STORE_KINDS)),
    "bill_number": _nullable("string"),
    "bill_date": _nullable("string"),
    "lines": {"type": "array", "items": _closed(_LINE_PROPERTIES)},
    "discount": _nullable("number"),
    "tax_added": _nullable("number"),
    "charges": {"type": "array", "items": _closed({"name": {"type": "string"}, "amount": {"type": "number"}})},
    "total": _nullable("number"),
    "notes": _nullable("string"),
})
