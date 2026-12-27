"""Photo and bill intake (nothing saved) and barcode lookup. Drafts build on this."""

from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlmodel import Session

from app import choices
from app.ai.registry import ModelRegistry, get_registry
from app.api.ai import CallInfo, http_errors, read_uploads, split_bills
from app.barcode.codes import normalize_code
from app.barcode.decode import BarcodeImageError, decode_barcodes
from app.barcode.lookup import BarcodeInfo, BarcodeSource, get_barcode_sources, lookup_barcode
from app.config import get_settings
from app.db.session import get_session
from app.ingest.trip import TripResult, analyze_trip

router = APIRouter(tags=["intake"])


class IntakeResponse(BaseModel):
    result: TripResult
    call: Optional[CallInfo]  # the photo call; None when the barcode was enough or there were no photos
    bill_call: Optional[CallInfo] = None


class ScanResponse(BaseModel):
    image: int  # 1-based photo number
    format: str
    info: BarcodeInfo


@router.post("/intake/analyze", response_model=IntakeResponse)
def analyze(
    files: Optional[list[UploadFile]] = File(None, description="Photos of groceries (haul or single items)"),
    bills: Optional[list[UploadFile]] = File(None, description="The bill: photos, screenshots or PDFs"),
    hints: Optional[str] = Form(None, description="Optional, e.g. 'Blinkit order, 2 people'"),
    single_item: bool = Form(False, description="Photos show one product: a known barcode skips the AI"),
    model: Optional[str] = Query(None, description="Model id from /models; empty = default"),
    session: Session = Depends(get_session),
    registry: ModelRegistry = Depends(get_registry),
    sources: list[BarcodeSource] = Depends(get_barcode_sources),
):
    """Barcodes first (scanned and looked up), then the AI model for everything else; a bill's
    lines are matched to the photo items. Nothing is saved: use /drafts for real intake."""
    settings = get_settings()
    photos, bill_files, notes = split_bills(read_uploads(files or []), read_uploads(bills or []))
    if not photos and not bill_files:
        raise HTTPException(422, "Send at least one photo or bill")
    with http_errors():
        analysis = analyze_trip(
            session, photos, bill_files, lambda: registry.provider(model or choices.chosen(session, choices.PHOTO_MODEL)), sources, hints=hints,
            single_item=single_item, image_max_side=settings.ai_image_max_side,
            bill_max_pages=settings.bill_max_pages,
        )
    analysis.result.warnings[:0] = notes
    return IntakeResponse(result=analysis.result,
                          call=CallInfo.from_call(analysis.call) if analysis.call else None,
                          bill_call=CallInfo.from_call(analysis.bill_call) if analysis.bill_call else None)


@router.post("/barcodes/scan", response_model=list[ScanResponse])
def scan(
    files: list[UploadFile] = File(..., description="Photos showing product barcodes"),
    session: Session = Depends(get_session),
    sources: list[BarcodeSource] = Depends(get_barcode_sources),
):
    """Read barcodes from photos and look each one up. No AI involved."""
    results = []
    for number, data in enumerate(read_uploads(files), start=1):
        try:
            scanned = decode_barcodes(data)
        except BarcodeImageError as exc:
            raise HTTPException(422, f"Photo {number}: {exc}") from exc
        for hit in scanned:
            results.append(ScanResponse(image=number, format=hit.format,
                                        info=lookup_barcode(session, hit.code, sources)))
    return results


@router.get("/barcodes/{code}", response_model=BarcodeInfo)
def get_barcode(
    code: str,
    session: Session = Depends(get_session),
    sources: list[BarcodeSource] = Depends(get_barcode_sources),
):
    """What product a barcode number belongs to: your catalog first, then online databases."""
    if normalize_code(code) is None:
        raise HTTPException(422, "Not a valid product barcode (wrong length or check digit)")
    return lookup_barcode(session, code, sources)
