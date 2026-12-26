"""Photo intake and barcode lookup. Drafts (review, confirm) build on this next."""

from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlmodel import Session

from app.ai.registry import ModelRegistry, get_registry
from app.api.ai import CallInfo, http_errors, read_uploads
from app.barcode.codes import normalize_code
from app.barcode.decode import BarcodeImageError, decode_barcodes
from app.barcode.lookup import BarcodeInfo, BarcodeSource, get_barcode_sources, lookup_barcode
from app.config import get_settings
from app.db.session import get_session
from app.ingest.pipeline import IntakeResult, analyze_photos

router = APIRouter(tags=["intake"])


class IntakeResponse(BaseModel):
    result: IntakeResult
    call: Optional[CallInfo]  # None when the barcode was enough and no AI model was used


class ScanResponse(BaseModel):
    image: int  # 1-based photo number
    format: str
    info: BarcodeInfo


@router.post("/intake/analyze", response_model=IntakeResponse)
def analyze(
    files: list[UploadFile] = File(..., description="Photos of groceries (haul or single items)"),
    hints: Optional[str] = Form(None, description="Optional, e.g. 'Blinkit order, 2 people'"),
    single_item: bool = Form(False, description="Photos show one product: a known barcode skips the AI"),
    model: Optional[str] = Query(None, description="Model id from /models; empty = default"),
    session: Session = Depends(get_session),
    registry: ModelRegistry = Depends(get_registry),
    sources: list[BarcodeSource] = Depends(get_barcode_sources),
):
    """Barcodes first (scanned and looked up), then the AI model for everything else.
    Returns the merged items for review; nothing is added to the inventory yet."""
    photos = read_uploads(files)
    with http_errors():
        analysis = analyze_photos(
            session, photos, lambda: registry.provider(model), sources, hints=hints,
            single_item=single_item, image_max_side=get_settings().ai_image_max_side,
        )
    call = CallInfo.from_call(analysis.call) if analysis.call else None
    return IntakeResponse(result=analysis.result, call=call)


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
