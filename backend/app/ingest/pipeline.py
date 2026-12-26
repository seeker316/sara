"""Analyze grocery photos: barcodes first, then AI for the rest.

1. Scan barcodes in the original photos on this machine and look each one up
   (your catalog, then online databases).
2. If the photo is a single item and its barcode is known, stop there: no AI call.
3. Otherwise send the photos to the AI model, telling it which products the barcodes are.
4. Merge: barcode facts win over the AI's guesses.
   - Product from your catalog: name, brand, category and size all come from the catalog.
   - Product from an online database: brand and size come from it; the AI keeps its common
     name and category (online names and categories are often vague, e.g. "Coffee").
   - Barcodes the AI read off the label are kept only if the check digit is right.
   - Scanned barcodes the AI didn't attach to anything are matched by brand, or added as
     their own item with a note to check for duplicates.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

from pydantic import BaseModel, Field
from sqlmodel import Session

from app.ai.base import Provider
from app.ai.extract import ModelCall, extract_groceries
from app.ai.images import ImageError, prepare_image
from app.ai.schema import CountKind, ExtractedItem, ImageKind
from app.barcode.codes import normalize_code
from app.barcode.decode import BarcodeImageError, decode_barcodes
from app.barcode.lookup import BarcodeInfo, BarcodeSource, lookup_barcode
from app.ingest.documents import check_image
from app.inventory.units import UnitError, format_quantity, normalize


class SeenBy(str, Enum):
    scanner = "scanner"  # decoded from the bars on this machine: exact
    ai = "ai"  # the AI read the printed digits; check digit verified


class BarcodeHit(BaseModel):
    code: str
    seen_by: SeenBy
    format: Optional[str] = None  # e.g. EAN13, for scanned codes
    images: list[int] = Field(default_factory=list)  # 1-based photo numbers (scanned codes)
    info: BarcodeInfo
    matched: bool = False  # attached to an item


class IntakeItem(ExtractedItem):
    origin: str = "ai"  # "ai"; "barcode" when it came from a barcode alone; "bill" from a bill alone
    product_id: Optional[int] = None  # the product in your catalog, when known
    barcode_seen_by: Optional[SeenBy] = None
    facts_from: Optional[str] = None  # where brand/size came from: "catalog", "openfoodfacts", ...
    unit_price: Optional[float] = None  # from the bill
    bill_text: Optional[str] = None  # the bill line, as printed
    bill_match: Optional[str] = None  # how a photo item was matched to its bill line
    add_to_stock: bool = True  # False for bill lines like carry bags
    warnings: list[str] = Field(default_factory=list)


class IntakeResult(BaseModel):
    image_kind: ImageKind
    items: list[IntakeItem]
    barcodes: list[BarcodeHit]
    ai_used: bool
    bill_images: list[int] = Field(default_factory=list)  # photos the AI saw were bills (read separately)
    notes: Optional[str] = None
    warnings: list[str] = Field(default_factory=list)


@dataclass
class IntakeAnalysis:
    result: IntakeResult
    call: Optional[ModelCall]  # None when no AI model was needed


# ---------- helpers ----------

def _size_text(size: float, unit: Optional[str]) -> str:
    return f"{size:g} {unit or ''}".strip()


def apply_facts(item: IntakeItem, info: BarcodeInfo) -> None:
    """Fill an item with what the barcode lookup knows (see module docstring for the rules)."""
    if not info.found:
        return
    item.facts_from = info.source
    if info.source == "catalog":
        item.product_id = info.product_id
        item.name = info.name or item.name
        item.brand = info.brand or item.brand
        item.category = info.category or item.category
    else:
        item.brand = info.brand or item.brand
        if info.name and not item.variant:
            item.variant = info.name
        item.category = item.category or info.category

    if info.package_size is None or info.base_unit is None:
        return
    if item.package_size is not None and item.package_unit:
        try:
            label_amount, label_base = normalize(item.package_size, item.package_unit)
        except UnitError:
            label_amount, label_base = None, None
        if label_base == info.base_unit and label_amount is not None and abs(label_amount - info.package_size) > 0.5:
            item.warnings.append(
                f"Label looks like {_size_text(item.package_size, item.package_unit)} but the barcode says "
                f"{format_quantity(info.package_size, info.base_unit)}; using the barcode, please check"
            )
    item.package_size = info.package_size
    item.package_unit = info.base_unit.value


def item_from_barcode(hit: BarcodeHit, note: Optional[str] = None) -> IntakeItem:
    info = hit.info
    item = IntakeItem(
        name=info.name or "Unknown product", count=1, count_kind=CountKind.package, barcode=info.code,
        barcode_seen_by=hit.seen_by, confidence=0.9, notes=note, origin="barcode",
    )
    apply_facts(item, info)
    if info.source != "catalog" and info.name:
        item.variant = None  # the name already is the label name
    return item


def barcode_facts(hits: list[BarcodeHit]) -> Optional[str]:
    """Tell the AI what the scanned barcodes are, so it doesn't have to guess those products."""
    if not hits:
        return None
    lines = ["Barcodes scanned from these photos (exact, already verified):"]
    for hit in hits:
        lines.append(f"- {hit.code}: {hit.info.describe() if hit.info.found else 'not in any database'}")
    lines.append('Put each code in the "barcode" field of the product it belongs to. For those products use '
                 "the brand and package size given here. Still count them and list every other product.")
    return "\n".join(lines)


def _brand_match(item: IntakeItem, info: BarcodeInfo) -> bool:
    if not (item.brand and info.brand):
        return False
    a, b = item.brand.lower(), info.brand.lower()
    return a in b or b in a


def merge(ai_items: list[ExtractedItem], scans: dict[str, BarcodeHit],
          lookup: Callable[[str], BarcodeInfo]) -> tuple[list[IntakeItem], list[BarcodeHit], list[str]]:
    """Combine AI items with barcode hits. Returns items, barcodes the AI read, and warnings."""
    items: list[IntakeItem] = []
    ai_hits: dict[str, BarcodeHit] = {}
    used: set[str] = set()
    warnings: list[str] = []

    for ai_item in ai_items:
        item = IntakeItem(**ai_item.model_dump())
        if item.barcode:
            code = normalize_code(item.barcode)
            if code is None:
                item.warnings.append(f"Barcode {item.barcode} read by the AI has a wrong check digit; removed")
                item.barcode = None
            elif code in used:
                item.warnings.append(f"Barcode {code} is also on another item; removed here, please check")
                item.barcode = None
            else:
                item.barcode = code
                used.add(code)
                if code in scans:
                    hit = scans[code]
                else:
                    hit = ai_hits.setdefault(code, BarcodeHit(code=code, seen_by=SeenBy.ai, info=lookup(code)))
                hit.matched = True
                item.barcode_seen_by = hit.seen_by
                apply_facts(item, hit.info)
        items.append(item)

    for hit in scans.values():
        if hit.matched:
            continue
        free = [i for i in items if i.barcode is None]
        candidates = [i for i in free if _brand_match(i, hit.info)]
        if len(candidates) != 1 and len(items) == 1 and len(free) == 1:
            candidates = free  # one product in the photo, one barcode: they belong together
        if len(candidates) == 1:
            target = candidates[0]
            target.barcode, target.barcode_seen_by = hit.code, SeenBy.scanner
            apply_facts(target, hit.info)
            hit.matched = True
        elif hit.info.found:
            items.append(item_from_barcode(
                hit, "Added from a scanned barcode that the AI didn't list; check it isn't a duplicate"))
            hit.matched = True
        else:
            warnings.append(f"Barcode {hit.code} was scanned but isn't in any database or matched to an item")
    return items, list(ai_hits.values()), warnings


# ---------- the pipeline ----------

def analyze_photos(
    session: Session,
    photos: list[bytes],
    get_provider: Callable[[], Provider],
    sources: list[BarcodeSource],
    hints: Optional[str] = None,
    single_item: bool = False,
    image_max_side: int = 2000,
) -> IntakeAnalysis:
    """Barcodes + AI -> reviewed-ready items. `get_provider` is only called if the AI is needed.

    Raises ImageError for unreadable photos, and the AI layer's errors (ProviderError,
    MissingKeyError, ExtractionFailedError) if the model fails.
    """
    for data in photos:
        check_image(data)
    prepared = [prepare_image(data, max_side=image_max_side) for data in photos]

    scans: dict[str, BarcodeHit] = {}
    for number, data in enumerate(photos, start=1):
        try:
            found = decode_barcodes(data)
        except BarcodeImageError as exc:
            raise ImageError(str(exc)) from exc
        for scanned in found:
            if scanned.code in scans:
                scans[scanned.code].images.append(number)
            else:
                scans[scanned.code] = BarcodeHit(code=scanned.code, seen_by=SeenBy.scanner, format=scanned.format,
                                                 images=[number], info=lookup_barcode(session, scanned.code, sources))

    hits = list(scans.values())
    if single_item and len(hits) == 1 and hits[0].info.found:
        hits[0].matched = True
        return IntakeAnalysis(
            result=IntakeResult(image_kind=ImageKind.single_item, items=[item_from_barcode(hits[0])],
                                barcodes=hits, ai_used=False, notes="Identified by barcode; no AI needed"),
            call=None,
        )

    response = extract_groceries(get_provider(), prepared, hints, facts=barcode_facts(hits))
    items, ai_hits, warnings = merge(response.result.items, scans,
                                     lambda code: lookup_barcode(session, code, sources))
    return IntakeAnalysis(
        result=IntakeResult(image_kind=response.result.image_kind, items=items, barcodes=hits + ai_hits,
                            ai_used=True, bill_images=[n for n in response.result.bill_images if 1 <= n <= len(photos)],
                            notes=response.result.notes, warnings=warnings),
        call=response.call,
    )
