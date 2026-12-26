"""Drafts: photos -> barcodes + AI -> a list to review, fix and confirm into stock."""

import json
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlmodel import Session, col, select

from app.ai.registry import ModelRegistry, get_registry
from app.api.ai import http_errors, read_uploads
from app.api.inventory import lot_read
from app.api.schemas import LotRead
from app.barcode.codes import normalize_code
from app.barcode.lookup import BarcodeSource, get_barcode_sources
from app.config import get_settings
from app.dataset.archive import Archive
from app.db.models import Draft, DraftItem, DraftPhoto, DraftStatus, Person, Product, Store
from app.db.session import get_session
from app.ingest import drafts as service
from app.ingest.pipeline import analyze_photos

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
    price: Optional[float] = Field(default=None, ge=0)
    notes: Optional[str] = None
    expires_on: Optional[date] = None
    product_id: Optional[int] = None


class DraftItemCreate(_ItemFields):
    name: str = Field(min_length=1, max_length=120)


class DraftItemUpdate(_ItemFields):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    removed: Optional[bool] = None


class DraftPhotoRead(BaseModel):
    position: int
    url: str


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


class ConfirmRequest(BaseModel):
    purchased_at: Optional[datetime] = Field(default=None, description="Empty = the draft's date, else now")


class ConfirmResponse(BaseModel):
    draft: DraftRead
    lots: list[LotRead]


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
    if values.get("store_id") is not None and session.get(Store, values["store_id"]) is None:
        raise HTTPException(404, "Store not found")
    if values.get("person_id") is not None and session.get(Person, values["person_id"]) is None:
        raise HTTPException(404, "Person not found")
    return values


def to_read(session: Session, draft: Draft) -> DraftRead:
    photos = session.exec(select(DraftPhoto).where(DraftPhoto.draft_id == draft.id).order_by(DraftPhoto.position)).all()
    items = session.exec(select(DraftItem).where(DraftItem.draft_id == draft.id).order_by(DraftItem.position)).all()
    names = {p.id: p.name for p in session.exec(
        select(Product).where(col(Product.id).in_({i.product_id for i in items if i.product_id}))).all()}
    read_items = []
    for item in items:
        data = DraftItemRead.model_validate(item)
        data.product_name = names.get(item.product_id)
        read_items.append(data)
    return DraftRead(
        **draft.model_dump(exclude={"warnings", "ai_raw"}),
        warnings=json.loads(draft.warnings) if draft.warnings else [],
        photos=[DraftPhotoRead(position=p.position, url=f"/drafts/{draft.id}/photos/{p.position}") for p in photos],
        items=read_items,
    )


# ---------- endpoints ----------

@router.post("", response_model=DraftRead, status_code=201)
def create_draft(
    files: list[UploadFile] = File(..., description="Photos of groceries (haul or single items)"),
    hints: Optional[str] = Form(None, description="Optional, e.g. 'Blinkit order'"),
    single_item: bool = Form(False, description="Photos show one product: a known barcode skips the AI"),
    model: Optional[str] = Query(None, description="Model id from /models; empty = default"),
    session: Session = Depends(get_session),
    registry: ModelRegistry = Depends(get_registry),
    sources: list[BarcodeSource] = Depends(get_barcode_sources),
):
    """Analyze photos (barcodes first, then AI) and save the result as a draft for review."""
    settings = get_settings()
    photos = read_uploads(files)
    with http_errors():
        analysis = analyze_photos(session, photos, lambda: registry.provider(model), sources, hints=hints,
                                  single_item=single_item, image_max_side=settings.ai_image_max_side)
    draft = service.create_draft(session, settings.uploads_dir, photos, analysis, hints=hints)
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


@router.patch("/{draft_id}", response_model=DraftRead)
def update_draft(draft_id: int, body: DraftUpdate, session: Session = Depends(get_session)):
    """Set the store, who shopped, the purchase date or a note."""
    draft = _open(session, draft_id)
    for name, value in _check(session, body.model_dump(exclude_unset=True)).items():
        setattr(draft, name, value)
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
                          **_check(session, body.model_dump())))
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
def get_photo(draft_id: int, position: int, session: Session = Depends(get_session)):
    photo = session.exec(select(DraftPhoto).where(DraftPhoto.draft_id == draft_id,
                                                  DraftPhoto.position == position)).first()
    path = get_settings().data_dir / photo.file if photo else None
    if path is None or not path.is_file():
        raise HTTPException(404, "Photo not found")
    return FileResponse(path, media_type="image/png" if path.suffix == ".png" else "image/jpeg")


@router.post("/{draft_id}/confirm", response_model=ConfirmResponse)
def confirm(draft_id: int, body: Optional[ConfirmRequest] = None, session: Session = Depends(get_session),
            archive: Archive = Depends(get_archive)):
    """Put the reviewed items into stock; photos and confirmed items go to the training archive."""
    draft = _open(session, draft_id)
    try:
        lots = service.confirm_draft(session, draft, archive, get_settings().data_dir,
                                     purchased_at=body.purchased_at if body else None)
    except service.DraftError as exc:
        raise HTTPException(422, str(exc)) from exc
    products = {p.id: p for p in session.exec(
        select(Product).where(col(Product.id).in_({lot.product_id for lot in lots}))).all()}
    return ConfirmResponse(draft=to_read(session, draft),
                           lots=[lot_read(lot, products[lot.product_id]) for lot in lots])


@router.post("/{draft_id}/discard", response_model=DraftRead)
def discard(draft_id: int, session: Session = Depends(get_session)):
    """Close the draft without adding anything to stock."""
    draft = _open(session, draft_id)
    service.discard_draft(session, draft, get_settings().data_dir)
    return to_read(session, draft)
