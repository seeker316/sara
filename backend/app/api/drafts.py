"""Drafts: photos and bills -> barcodes + AI -> a list to review, fix and confirm into stock."""

import json
from datetime import date, datetime
from typing import Optional

import pypdfium2 as pdfium
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlmodel import Session, col, select

from app import choices
from app.ai.registry import ModelRegistry, get_registry
from app.ai.schema import BillCharge
from app.api.ai import http_errors, read_uploads, split_bills
from app.api.inventory import lot_read
from app.api.purchases import PurchaseRead, purchase_read
from app.api.schemas import LotRead
from app.barcode.codes import normalize_code
from app.barcode.lookup import BarcodeSource, get_barcode_sources
from app.config import get_settings
from app.dataset.archive import Archive
from app.db.models import Draft, DraftItem, DraftPhoto, DraftStatus, Person, Product, Store
from app.db.session import get_session
from app.ingest import drafts as service
from app.ingest.bills import BillCheck, analyze_bill
from app.ingest.documents import PDF, DocumentError, render_page
from app.ingest.trip import analyze_trip

router = APIRouter(prefix="/drafts", tags=["drafts"])


# ---------- shapes ----------

class DraftItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    position: int
    origin: str
    removed: bool
    name: str
    brand: Optional[str]
    variant: Optional[str]
    category: Optional[str]
    count: Optional[float]
    count_kind: Optional[str]
    package_size: Optional[float]
    package_unit: Optional[str]
    estimated_weight: Optional[float]
    weight_unit: Optional[str]
    barcode: Optional[str]
    price: Optional[float]
    unit_price: Optional[float]
    bill_text: Optional[str]
    bill_match: Optional[str]
    add_to_stock: bool
    owner_id: Optional[int] = None  # whose it is, for a personal product (empty: who shopped)
    personal: bool = False  # matched to a personal product: ask whose it is
    confidence: Optional[float]
    notes: Optional[str]
    expires_on: Optional[date]
    product_id: Optional[int]
    product_name: Optional[str] = None
    barcode_seen_by: Optional[str]
    facts_from: Optional[str]
    warnings: list[str] = []
    lot_id: Optional[int]

    @field_validator("warnings", mode="before")
    @classmethod
    def _json_list(cls, value):
        return json.loads(value) if isinstance(value, str) else (value or [])


class _ItemFields(BaseModel):
    brand: Optional[str] = None
    variant: Optional[str] = None
    category: Optional[str] = None
    count: Optional[float] = Field(default=None, ge=0)
    count_kind: Optional[str] = Field(default=None, pattern="^(piece|package)$")
    package_size: Optional[float] = Field(default=None, ge=0)
    package_unit: Optional[str] = None
    estimated_weight: Optional[float] = Field(default=None, ge=0)
    weight_unit: Optional[str] = None
    barcode: Optional[str] = None
    price: Optional[float] = Field(default=None, ge=0, description="What the line cost in total")
    unit_price: Optional[float] = Field(default=None, ge=0)
    bill_text: Optional[str] = None
    add_to_stock: Optional[bool] = Field(default=None, description="False: bought but not kept (a gift, a bag)")
    notes: Optional[str] = None
    expires_on: Optional[date] = None
    product_id: Optional[int] = None
    owner_id: Optional[int] = Field(default=None, description="Whose it is, for a personal product; empty: who shopped")


class DraftItemCreate(_ItemFields):
    name: str = Field(min_length=1, max_length=120)


class DraftItemUpdate(_ItemFields):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    removed: Optional[bool] = None


class DraftPhotoRead(BaseModel):
    position: int
    role: str  # photo or bill
    media_type: str
    url: str  # the original file
    pages: Optional[int] = None  # PDFs: page count; show page n as an image with url?page=n


class DraftBill(BaseModel):
    store_name: Optional[str]
    store_legal_name: Optional[str]
    store_kind: Optional[str]
    bill_number: Optional[str]
    discount: Optional[float]
    tax: Optional[float]
    charges: list[BillCharge]
    total: Optional[float]
    check: Optional[BillCheck]  # recomputed from the lines as they are now


class DraftRead(BaseModel):
    id: int
    status: DraftStatus
    source: str
    image_kind: Optional[str]
    hints: Optional[str]
    store_id: Optional[int]
    person_id: Optional[int]
    purchased_at: Optional[datetime]
    notes: Optional[str]
    warnings: list[str]
    model_id: Optional[str]
    ai_used: bool
    ai_latency_ms: Optional[int]
    ai_input_tokens: Optional[int]
    ai_output_tokens: Optional[int]
    ai_cost_usd: Optional[float]
    created_at: datetime
    closed_at: Optional[datetime]
    has_bill: bool
    bill: Optional[DraftBill]
    photos: list[DraftPhotoRead]
    items: list[DraftItemRead]


class DraftSummary(BaseModel):
    id: int
    status: DraftStatus
    source: str
    item_count: int
    created_at: datetime


class DraftUpdate(BaseModel):
    store_id: Optional[int] = None
    person_id: Optional[int] = None
    purchased_at: Optional[datetime] = None
    notes: Optional[str] = None
    # the bill's totals, to fix a misread one or type them in from a paper bill
    bill_store_name: Optional[str] = None
    bill_number: Optional[str] = None
    bill_discount: Optional[float] = Field(default=None, ge=0)
    bill_tax: Optional[float] = Field(default=None, ge=0)
    bill_charges: Optional[list[BillCharge]] = None
    bill_total: Optional[float] = Field(default=None, ge=0)


class ConfirmRequest(BaseModel):
    purchased_at: Optional[datetime] = Field(default=None, description="Empty = the draft's date, else now")


class ConfirmResponse(BaseModel):
    draft: DraftRead
    lots: list[LotRead]
    purchase: Optional[PurchaseRead]  # when there was a bill or prices


# ---------- helpers ----------

def get_archive() -> Archive:
    return Archive(get_settings().dataset_dir)


def _get(session: Session, draft_id: int) -> Draft:
    draft = session.get(Draft, draft_id)
    if draft is None:
        raise HTTPException(404, "Draft not found")
    return draft


def _open(session: Session, draft_id: int) -> Draft:
    draft = _get(session, draft_id)
    if draft.status != DraftStatus.open:
        raise HTTPException(409, f"This draft is already {draft.status.value}")
    return draft


def _item(session: Session, draft: Draft, item_id: int) -> DraftItem:
    item = session.get(DraftItem, item_id)
    if item is None or item.draft_id != draft.id:
        raise HTTPException(404, "Item not found in this draft")
    return item


def _check(session: Session, values: dict) -> dict:
    if values.get("product_id") is not None and session.get(Product, values["product_id"]) is None:
        raise HTTPException(404, "Product not found")
    if values.get("barcode"):
        code = normalize_code(values["barcode"])
        if code is None:
            raise HTTPException(422, "Not a valid product barcode (wrong length or check digit)")
        values["barcode"] = code
    if "add_to_stock" in values and values["add_to_stock"] is None:
        del values["add_to_stock"]
    if values.get("store_id") is not None and session.get(Store, values["store_id"]) is None:
        raise HTTPException(404, "Store not found")
    for key in ("person_id", "owner_id"):
        if values.get(key) is not None and session.get(Person, values[key]) is None:
            raise HTTPException(404, "Person not found")
    return values


def _pages(path) -> Optional[int]:
    try:
        document = pdfium.PdfDocument(path)
    except (pdfium.PdfiumError, OSError):
        return None
    try:
        return len(document)
    finally:
        document.close()


def _photo_read(draft: Draft, photo: DraftPhoto) -> DraftPhotoRead:
    pages = _pages(get_settings().data_dir / photo.file) if photo.media_type == PDF else None
    return DraftPhotoRead(position=photo.position, role=photo.role, media_type=photo.media_type,
                          url=f"/drafts/{draft.id}/photos/{photo.position}", pages=pages)


def _bill_read(session: Session, draft: Draft) -> Optional[DraftBill]:
    if not draft.has_bill:
        return None
    return DraftBill(store_name=draft.bill_store_name, store_legal_name=draft.bill_store_legal_name,
                     store_kind=draft.bill_store_kind, bill_number=draft.bill_number,
                     discount=draft.bill_discount, tax=draft.bill_tax,
                     charges=[BillCharge(**c) for c in service.charges_of(draft)], total=draft.bill_total,
                     check=service.draft_check(session, draft))


def to_read(session: Session, draft: Draft) -> DraftRead:
    photos = session.exec(select(DraftPhoto).where(DraftPhoto.draft_id == draft.id).order_by(DraftPhoto.position)).all()
    items = session.exec(select(DraftItem).where(DraftItem.draft_id == draft.id).order_by(DraftItem.position)).all()
    products = {p.id: p for p in session.exec(
        select(Product).where(col(Product.id).in_({i.product_id for i in items if i.product_id}))).all()}
    read_items = []
    for item in items:
        data = DraftItemRead.model_validate(item)
        product = products.get(item.product_id)
        data.product_name = product.name if product else None
        data.personal = bool(product and product.personal)
        read_items.append(data)
    return DraftRead(
        **draft.model_dump(exclude={"warnings", "ai_raw", "bill_ai_raw"}),
        warnings=json.loads(draft.warnings) if draft.warnings else [],
        bill=_bill_read(session, draft),
        photos=[_photo_read(draft, p) for p in photos],
        items=read_items,
    )


# ---------- endpoints ----------

@router.post("", response_model=DraftRead, status_code=201)
def create_draft(
    files: Optional[list[UploadFile]] = File(None, description="Photos of groceries (haul or single items)"),
    bills: Optional[list[UploadFile]] = File(None, description="The bill: photos, screenshots or PDFs, in order"),
    hints: Optional[str] = Form(None, description="Optional, e.g. 'Blinkit order'"),
    single_item: bool = Form(False, description="Photos show one product: a known barcode skips the AI"),
    model: Optional[str] = Query(None, description="Model id from /models; empty = default"),
    session: Session = Depends(get_session),
    registry: ModelRegistry = Depends(get_registry),
    sources: list[BarcodeSource] = Depends(get_barcode_sources),
):
    """Analyze one shopping trip (barcodes first, then AI) and save it as a draft for review.
    Send grocery photos, the bill, or both; PDFs are always read as bills."""
    settings = get_settings()
    photos, bill_files, notes = split_bills(read_uploads(files or []), read_uploads(bills or []))
    if not photos and not bill_files:
        raise HTTPException(422, "Send at least one photo or bill")
    with http_errors():
        analysis = analyze_trip(session, photos, bill_files, lambda: registry.provider(model or choices.chosen(session, choices.PHOTO_MODEL)), sources, hints=hints,
                                single_item=single_item, image_max_side=settings.ai_image_max_side,
                                bill_max_pages=settings.bill_max_pages)
    analysis.result.warnings[:0] = notes
    draft = service.create_draft(session, settings.uploads_dir, photos, analysis, hints=hints, bills=bill_files)
    return to_read(session, draft)


@router.get("", response_model=list[DraftSummary])
def list_drafts(status: Optional[DraftStatus] = DraftStatus.open, limit: int = Query(50, ge=1, le=500),
                session: Session = Depends(get_session)):
    query = select(Draft)
    if status is not None:
        query = query.where(Draft.status == status)
    drafts = session.exec(query.order_by(col(Draft.created_at).desc()).limit(limit)).all()
    counts = {}
    for draft in drafts:
        counts[draft.id] = len(service.active_items(session, draft))
    return [DraftSummary(id=d.id, status=d.status, source=d.source, item_count=counts[d.id], created_at=d.created_at)
            for d in drafts]


@router.get("/{draft_id}", response_model=DraftRead)
def get_draft(draft_id: int, session: Session = Depends(get_session)):
    return to_read(session, _get(session, draft_id))


@router.post("/{draft_id}/bill", response_model=DraftRead)
def add_bill(
    draft_id: int,
    bills: list[UploadFile] = File(..., description="The bill: photos, screenshots or PDFs, in order"),
    hints: Optional[str] = Form(None),
    model: Optional[str] = Query(None, description="Model id from /models; empty = default"),
    session: Session = Depends(get_session),
    registry: ModelRegistry = Depends(get_registry),
):
    """Add the bill to a draft made from photos (e.g. the invoice that came after a delivery).
    Its lines are matched to the items already in the draft."""
    settings = get_settings()
    draft = _open(session, draft_id)
    if draft.has_bill:
        raise HTTPException(409, "This draft already has a bill; fix its lines instead")
    files = read_uploads(bills)
    with http_errors():
        bill = analyze_bill(files, lambda: registry.provider(model or choices.chosen(session, choices.PHOTO_MODEL)), hints=hints,
                            max_pages=settings.bill_max_pages, max_side=settings.ai_image_max_side)
    try:
        draft = service.add_bill(session, draft, settings.uploads_dir, files, bill)
    except service.DraftConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return to_read(session, draft)


@router.patch("/{draft_id}", response_model=DraftRead)
def update_draft(draft_id: int, body: DraftUpdate, session: Session = Depends(get_session)):
    """Set the store, who shopped, the purchase date, a note, or the bill's totals."""
    draft = _open(session, draft_id)
    values = _check(session, body.model_dump(exclude_unset=True))
    if "bill_charges" in values:
        charges = values.pop("bill_charges") or []
        draft.bill_charges = json.dumps([dict(c) for c in charges]) if charges else None
        draft.has_bill = True
    for name, value in values.items():
        setattr(draft, name, value)
        if name.startswith("bill_") and value is not None:
            draft.has_bill = True  # totals typed in from a paper bill
    session.add(draft)
    session.commit()
    return to_read(session, draft)


@router.post("/{draft_id}/items", response_model=DraftRead, status_code=201)
def add_item(draft_id: int, body: DraftItemCreate, session: Session = Depends(get_session)):
    """Add something the photos missed."""
    draft = _open(session, draft_id)
    last = session.exec(select(DraftItem.position).where(DraftItem.draft_id == draft.id)
                        .order_by(col(DraftItem.position).desc())).first() or 0
    session.add(DraftItem(draft_id=draft.id, position=last + 1, origin="user",
                          **_check(session, body.model_dump())))  # add_to_stock defaults to True
    session.commit()
    return to_read(session, draft)


@router.patch("/{draft_id}/items/{item_id}", response_model=DraftRead)
def update_item(draft_id: int, item_id: int, body: DraftItemUpdate, session: Session = Depends(get_session)):
    """Fix a line: any field, link it to a product (product_id), or {"removed": true}."""
    draft = _open(session, draft_id)
    item = _item(session, draft, item_id)
    for name, value in _check(session, body.model_dump(exclude_unset=True)).items():
        setattr(item, name, value)
    session.add(item)
    session.commit()
    return to_read(session, draft)


@router.delete("/{draft_id}/items/{item_id}", response_model=DraftRead)
def remove_item(draft_id: int, item_id: int, session: Session = Depends(get_session)):
    """Remove a wrong line. It's kept (marked removed) so model comparisons know it was wrong."""
    draft = _open(session, draft_id)
    item = _item(session, draft, item_id)
    item.removed = True
    session.add(item)
    session.commit()
    return to_read(session, draft)


@router.get("/{draft_id}/photos/{position}", response_class=FileResponse)
def get_photo(draft_id: int, position: int, page: Optional[int] = Query(None, ge=1, description="PDFs: this page as JPEG"),
              session: Session = Depends(get_session)):
    """A draft's original photo or bill. For a PDF, ?page=n gives that page as an image."""
    photo = session.exec(select(DraftPhoto).where(DraftPhoto.draft_id == draft_id,
                                                  DraftPhoto.position == position)).first()
    path = get_settings().data_dir / photo.file if photo else None
    if path is None or not path.is_file():
        raise HTTPException(404, "Photo not found")
    if page is not None and photo.media_type == PDF:
        try:
            return Response(render_page(path.read_bytes(), page), media_type="image/jpeg")
        except DocumentError as exc:
            raise HTTPException(404, str(exc)) from exc
    return FileResponse(path, media_type=photo.media_type)


@router.post("/{draft_id}/confirm", response_model=ConfirmResponse)
def confirm(draft_id: int, body: Optional[ConfirmRequest] = None, session: Session = Depends(get_session),
            archive: Archive = Depends(get_archive)):
    """Put the reviewed items into stock and record the purchase; photos and confirmed items go
    to the training archive."""
    settings = get_settings()
    draft = _open(session, draft_id)
    try:
        confirmed = service.confirm_draft(session, draft, archive, settings.data_dir,
                                          purchased_at=body.purchased_at if body else None,
                                          archive_bills=settings.archive_bills)
    except service.DraftError as exc:
        raise HTTPException(422, str(exc)) from exc
    lots = confirmed.lots
    products = {p.id: p for p in session.exec(
        select(Product).where(col(Product.id).in_({lot.product_id for lot in lots}))).all()}
    return ConfirmResponse(draft=to_read(session, draft),
                           lots=[lot_read(lot, products[lot.product_id]) for lot in lots],
                           purchase=purchase_read(session, confirmed.purchase) if confirmed.purchase else None)


@router.post("/{draft_id}/discard", response_model=DraftRead)
def discard(draft_id: int, session: Session = Depends(get_session)):
    """Close the draft without adding anything to stock. Its files are deleted unless shared."""
    draft = _open(session, draft_id)
    service.discard_draft(session, draft, get_settings().data_dir)
    return to_read(session, draft)
