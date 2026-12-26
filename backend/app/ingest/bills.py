"""Bills: read a receipt photo, an app screenshot or a PDF invoice, and match its lines to the
items seen in the photos of the same trip.

- PDFs are rendered to images on this machine; their own text (app invoices have it) goes with
  them, so the model copies exact numbers. Scanned PDFs are just images.
- Several images are parts of one bill, in order. Lines repeated where two photos of a long
  receipt overlap are dropped.
- The sum is checked: lines - discount + tax + charges should equal the printed total.
- Merging with photo items: the bill gives the price and the exact quantity; the photos give
  the brand and the package size. Matches go by barcode, then the catalog, then similar names.
"""

import re
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from typing import Callable, Iterable, Optional

from pydantic import BaseModel, Field

from app.ai.base import ImageInput, Provider
from app.ai.extract import ModelCall, extract_bill
from app.ai.images import prepare_image
from app.ai.schema import BillCharge, BillLine, CountKind, LineType
from app.barcode.codes import normalize_code
from app.db.models import BaseUnit
from app.ingest.catalog import norm
from app.ingest.documents import check_image, has_text, is_pdf, pdf_pages
from app.ingest.pipeline import IntakeItem
from app.inventory.units import UnitError, format_money, normalize

ROUND_OFF = 1.0  # rupees a bill may differ by (round-off)


class BillCheck(BaseModel):
    lines_total: float  # sum of the priced lines
    expected: float  # lines - discount + tax + charges
    difference: Optional[float] = None  # printed total - expected; None without a printed total
    adds_up: Optional[bool] = None
    message: Optional[str] = None


def bill_check(prices: Iterable[Optional[float]], discount: Optional[float], tax: Optional[float],
               charges: Iterable[float], total: Optional[float]) -> BillCheck:
    lines_total = round(sum(p for p in prices if p is not None), 2)
    expected = round(lines_total - (discount or 0) + (tax or 0) + sum(charges), 2)
    if total is None:
        return BillCheck(lines_total=lines_total, expected=expected)
    difference = round(total - expected, 2)
    adds_up = abs(difference) <= ROUND_OFF
    message = None
    if not adds_up:
        message = (f"The lines add up to {format_money(expected)} but the bill's total is {format_money(total)} "
                   f"({'+' if difference > 0 else '-'}{format_money(abs(difference))}): a line may be misread or missing")
    return BillCheck(lines_total=lines_total, expected=expected, difference=difference, adds_up=adds_up,
                     message=message)


class BillInfo(BaseModel):
    store_name: Optional[str] = None
    store_legal_name: Optional[str] = None
    store_kind: Optional[str] = None
    bill_number: Optional[str] = None
    bill_date: Optional[date] = None
    discount: Optional[float] = None
    tax_added: Optional[float] = None
    charges: list[BillCharge] = Field(default_factory=list)
    total: Optional[float] = None
    images_read: int = 0
    used_pdf_text: bool = False
    check: Optional[BillCheck] = None


@dataclass
class BillAnalysis:
    info: BillInfo
    items: list[IntakeItem]
    warnings: list[str]
    notes: Optional[str]
    call: ModelCall


# ---------- reading ----------

def bill_inputs(files: list[bytes], max_pages: int = 6, max_side: int = 2000
                ) -> tuple[list[ImageInput], Optional[str], list[str]]:
    """Every bill file as images for the model, plus the PDFs' text labelled by image number."""
    images: list[ImageInput] = []
    texts: list[str] = []
    warnings: list[str] = []
    for data in files:
        if is_pdf(data):
            pages = pdf_pages(data, max_pages=max_pages, max_side=max_side)
            first = len(images) + 1
            images.extend(pages.images)
            warnings.extend(pages.warnings)
            texts.extend(f"[image {first + i}]\n{text}" for i, text in enumerate(pages.texts) if has_text(text))
        else:
            check_image(data)
            images.append(prepare_image(data, max_side=max_side))
    return images, "\n\n".join(texts) or None, warnings


def _line_key(line: BillLine) -> tuple:
    return norm(line.text), line.quantity, line.line_total


def drop_overlap(lines: list[BillLine]) -> tuple[list[BillLine], list[str]]:
    """Two photos of a long receipt usually overlap. When the last lines of one image are the
    first lines of the next, keep them once. Repeats inside one image are real (scanned twice)."""
    groups: list[tuple[Optional[int], list[BillLine]]] = []
    for line in lines:
        if groups and groups[-1][0] == line.image:
            groups[-1][1].append(line)
        else:
            groups.append((line.image, [line]))
    kept: list[BillLine] = []
    warnings: list[str] = []
    previous: list[BillLine] = []
    previous_image: Optional[int] = None
    for image, group in groups:
        if previous and image is not None and previous_image is not None:
            for size in range(min(len(previous), len(group)), 0, -1):
                if [_line_key(x) for x in previous[-size:]] == [_line_key(x) for x in group[:size]]:
                    warnings.append(f"{size} line(s) appeared in both image {previous_image} and image {image} "
                                    "(photos overlap); counted once")
                    group = group[size:]
                    break
        kept.extend(group)
        if group:
            previous, previous_image = group, image
    return kept, warnings


def _base_of(unit: Optional[str]) -> Optional[BaseUnit]:
    if not unit:
        return None
    try:
        return normalize(1, unit)[1]
    except UnitError:
        return None


_NUMBER_TOKEN = re.compile(r"^[\d.,]+$")


def clean_bill_text(text: str) -> str:
    """The description part of a bill line: 'ONION LOOSE  0.850 40.00 34.00' -> 'ONION LOOSE'.
    Sizes like '250G' or '1 L' stay; trailing number columns (qty, rate, amount) go, so the
    name SARA remembers for the next bill doesn't contain this bill's prices."""
    first = next((part.strip() for part in text.splitlines() if part.strip()), "")
    words = first.split()
    while len(words) > 1 and _NUMBER_TOKEN.match(words[-1]):
        words.pop()
    return " ".join(words)


def line_to_item(line: BillLine) -> IntakeItem:
    """A bill line as a draft item: weighed goods keep their exact weight, the rest a count."""
    item = IntakeItem(
        name=line.name.strip() or line.text.strip(), brand=line.brand, variant=line.variant,
        category=line.category, barcode=normalize_code(line.barcode) if line.barcode else None,
        package_size=line.package_size, package_unit=line.package_unit, price=line.line_total,
        unit_price=line.unit_price, confidence=line.confidence, bill_text=clean_bill_text(line.text) or line.name,
        origin="bill", add_to_stock=line.line_type == LineType.product,
    )
    base = _base_of(line.unit)
    if base in (BaseUnit.g, BaseUnit.ml) and line.quantity is not None and line.package_size is None:
        item.estimated_weight, item.weight_unit = line.quantity, line.unit
    elif base == BaseUnit.pcs or line.count_kind == CountKind.piece:
        item.count, item.count_kind = line.quantity if line.quantity is not None else 1, CountKind.piece
    else:
        item.count = line.quantity if line.quantity is not None else 1
        item.count_kind = CountKind.package
    return item


def analyze_bill(files: list[bytes], get_provider: Callable[[], Provider], hints: Optional[str] = None,
                 max_pages: int = 6, max_side: int = 2000) -> BillAnalysis:
    """Read one bill made of one or more files (photos, screenshots, PDFs), in order."""
    images, text, warnings = bill_inputs(files, max_pages=max_pages, max_side=max_side)
    response = extract_bill(get_provider(), images, hints, text)
    result = response.result
    lines, overlap = drop_overlap(result.lines) if len(images) > 1 else (result.lines, [])
    items = [line_to_item(line) for line in lines]
    info = BillInfo(
        store_name=result.store_name, store_legal_name=result.store_legal_name, store_kind=result.store_kind,
        bill_number=result.bill_number, bill_date=result.bill_date, discount=result.discount,
        tax_added=result.tax_added, charges=result.charges, total=result.total, images_read=len(images),
        used_pdf_text=text is not None,
    )
    info.check = bill_check((i.price for i in items), info.discount, info.tax_added,
                            (c.amount for c in info.charges), info.total)
    if not items:
        warnings.append("No item lines were found on the bill")
    return BillAnalysis(info=info, items=items, warnings=warnings + overlap, notes=result.notes,
                        call=response.call)


# ---------- matching bill lines to photo items ----------

_STOP = {"kg", "g", "gm", "gms", "gr", "ml", "l", "ltr", "pcs", "pc", "pack", "pkt", "x", "of", "the", "and",
         "nos", "no", "each", "with", "new", "rs"}


def _words(*texts: Optional[str]) -> set[str]:
    words = re.findall(r"[a-z]+", " ".join(t or "" for t in texts).lower())
    return {w for w in words if len(w) >= 2 and w not in _STOP}


def _close(a: str, b: str) -> bool:
    if a == b:
        return True
    if min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a)):
        return True  # "chings" / "ching", "atta" / "attaa"
    return SequenceMatcher(None, a, b).ratio() >= 0.8  # "slt" / "salt"


def _size(item: IntakeItem) -> Optional[tuple[float, BaseUnit]]:
    if item.package_size is None or not item.package_unit:
        return None
    try:
        return normalize(item.package_size, item.package_unit)
    except UnitError:
        return None


def similarity(photo: IntakeItem, line: IntakeItem) -> float:
    """0 to 1: how much a photo item and a bill line share words. 0 when their sizes differ
    (the 500 g and the 1 kg pack of the same salt are different products)."""
    a = _words(photo.name, photo.brand, photo.variant)
    b = _words(line.name, line.brand, line.variant, line.bill_text)
    if not a or not b:
        return 0.0
    sizes = _size(photo), _size(line)
    if sizes[0] and sizes[1] and (sizes[0][1] != sizes[1][1] or abs(sizes[0][0] - sizes[1][0]) > 0.05 * sizes[0][0]):
        return 0.0
    hits = sum(any(_close(x, y) for y in b) for x in a) + sum(any(_close(y, x) for x in a) for y in b)
    return hits / (len(a) + len(b))


def apply_line(target: IntakeItem, line: IntakeItem, how: str) -> None:
    """Put a bill line's facts on the photo item it belongs to."""
    target.price, target.unit_price = line.price, line.unit_price
    target.bill_text, target.bill_match = line.bill_text, how
    target.add_to_stock = line.add_to_stock
    if line.estimated_weight is not None and line.weight_unit:
        target.estimated_weight, target.weight_unit = line.estimated_weight, line.weight_unit  # weighed: exact
    elif line.count is not None:
        if target.count is not None and abs(target.count - line.count) > 1e-6:
            target.warnings.append(f"The photo shows {target.count:g} but the bill says {line.count:g}; "
                                   "using the bill")
        target.count = line.count
        target.count_kind = target.count_kind or line.count_kind
    if target.package_size is None and line.package_size is not None:
        target.package_size, target.package_unit = line.package_size, line.package_unit
    target.brand = target.brand or line.brand
    target.category = target.category or line.category
    target.variant = target.variant or line.variant


MIN_NAME_SCORE = 0.5


def merge_bill(photo_items: list[IntakeItem], bill_items: list[IntakeItem],
               resolve: Callable[[IntakeItem], Optional[int]]) -> tuple[list[IntakeItem], list[str]]:
    """Attach each bill line to at most one photo item (best matches first); lines left over
    become their own items. `resolve` finds an item's catalog product id, if any."""
    if not photo_items:
        return list(bill_items), []
    photo_ids = [item.product_id or resolve(item) for item in photo_items]
    line_ids = [item.product_id or resolve(item) for item in bill_items]
    pairs: list[tuple[float, int, int, str]] = []
    for j, line in enumerate(bill_items):
        for i, photo in enumerate(photo_items):
            if photo.barcode and line.barcode and photo.barcode == line.barcode:
                pairs.append((3.0, i, j, "barcode"))
            elif photo_ids[i] is not None and photo_ids[i] == line_ids[j]:
                pairs.append((2.0, i, j, "catalog"))
            else:
                score = similarity(photo, line)
                if score >= MIN_NAME_SCORE:
                    pairs.append((score, i, j, "name"))
    used_photos: set[int] = set()
    used_lines: set[int] = set()
    for score, i, j, how in sorted(pairs, key=lambda p: (-p[0], p[1], p[2])):
        if i in used_photos or j in used_lines:
            continue
        apply_line(photo_items[i], bill_items[j], how)
        used_photos.add(i)
        used_lines.add(j)

    for i, item in enumerate(photo_items):
        if i not in used_photos:
            item.warnings.append("Not found on the bill: bought elsewhere, free, or a bill line was misread?")
    extra = []
    for j, line in enumerate(bill_items):
        if j not in used_lines:
            if line.add_to_stock:
                line.warnings.append("On the bill but not matched to anything in the photos; "
                                     "check it isn't a duplicate")
            extra.append(line)
    warnings = []
    unmatched = sum(1 for line in extra if line.add_to_stock)
    if unmatched:
        warnings.append(f"{unmatched} bill line(s) didn't match a photo item")
    return photo_items + extra, warnings
