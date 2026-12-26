"""What an AI model must return for a grocery photo, as Pydantic models and as a JSON Schema.

The JSON Schema is written by hand so it works with every provider's structured-output mode:
every object lists all its keys as required and sets additionalProperties to false, a missing
value is null, and there are no numeric constraints.
"""

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, field_validator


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
    notes: Optional[str] = None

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
        "notes": _nullable("string"),
    },
    "required": ["image_kind", "items", "notes"],
    "additionalProperties": False,
}
