"""One shopping trip: grocery photos and bills, analyzed together.

- PDFs are always bills (the API layer moves any PDF it gets among photos to the bills).
- Photos go through barcodes + the grocery model. If the model says a photo is a bill, that
  photo is read by the bill reader instead.
- Bills go to the bill reader, and its lines are matched to the photo items.
"""

from dataclasses import dataclass
from typing import Callable, Optional

from sqlmodel import Session

from app.ai.base import Provider
from app.ai.extract import ModelCall
from app.ai.schema import ImageKind
from app.barcode.lookup import BarcodeSource
from app.ingest.bills import BillInfo, analyze_bill, merge_bill
from app.ingest.catalog import find_product
from app.ingest.pipeline import IntakeItem, IntakeResult, analyze_photos


class TripResult(IntakeResult):
    bill: Optional[BillInfo] = None


@dataclass
class TripAnalysis:
    result: TripResult
    call: Optional[ModelCall]  # the grocery photo call; None when barcodes were enough or no photos
    bill_call: Optional[ModelCall] = None


def resolver(session: Session) -> Callable[[IntakeItem], Optional[int]]:
    def resolve(item: IntakeItem) -> Optional[int]:
        product = find_product(session, item.name, item.brand, item.barcode, item.variant, item.bill_text)
        return product.id if product else None
    return resolve


def bill_photo_numbers(result: IntakeResult, photo_count: int) -> list[int]:
    """Which photos are bills: the ones the model named, or all of them if it called the whole set a receipt."""
    if result.bill_images:
        return result.bill_images
    if result.image_kind == ImageKind.receipt and photo_count:
        return list(range(1, photo_count + 1))
    return []


def analyze_trip(
    session: Session,
    photos: list[bytes],
    bills: list[bytes],
    get_provider: Callable[[], Provider],
    sources: list[BarcodeSource],
    hints: Optional[str] = None,
    single_item: bool = False,
    image_max_side: int = 2000,
    bill_max_pages: int = 6,
) -> TripAnalysis:
    """Photos and/or bills -> one reviewed-ready item list with the bill's totals.
    Raises the same errors as analyze_photos (ImageError and the AI layer's errors)."""
    if not photos and not bills:
        raise ValueError("Nothing to analyze")
    provider: Optional[Provider] = None

    def shared_provider() -> Provider:  # one provider (and HTTP client) for both calls
        nonlocal provider
        if provider is None:
            provider = get_provider()
        return provider

    call = None
    if photos:
        photo_analysis = analyze_photos(session, photos, shared_provider, sources, hints=hints,
                                        single_item=single_item, image_max_side=image_max_side)
        result = TripResult(**photo_analysis.result.model_dump())
        call = photo_analysis.call
    else:
        result = TripResult(image_kind=ImageKind.receipt, items=[], barcodes=[], ai_used=False)

    moved = bill_photo_numbers(result, len(photos))
    if moved:
        result.bill_images = moved
        if len(moved) == len(photos):
            result.items = []  # every photo is a bill: anything listed came from the bill itself
            result.image_kind = ImageKind.receipt
        result.warnings.append(f"Photo {', '.join(map(str, moved))} looked like a bill and was read as one")
    bill_files = [photos[n - 1] for n in moved] + list(bills)
    if not bill_files:
        return TripAnalysis(result=result, call=call)

    bill = analyze_bill(bill_files, shared_provider, hints=hints, max_pages=bill_max_pages,
                        max_side=image_max_side)
    items, warnings = merge_bill(result.items, bill.items, resolver(session))
    result.items = items
    result.bill = bill.info
    result.ai_used = True
    result.warnings.extend(bill.warnings + warnings)
    if bill.notes:
        result.notes = f"{result.notes}\nBill: {bill.notes}" if result.notes else bill.notes
    return TripAnalysis(result=result, call=call, bill_call=bill.call)
