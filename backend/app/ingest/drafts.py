"""Drafts: what the barcode + AI step found, saved for the user to review, fix and confirm.

Confirming a draft, in one transaction:
  1. finds each item's product in the catalog (barcode, then names and aliases) or creates it,
  2. works out the quantity in the product's base unit and adds a stock lot,
  3. copies the photos into the training archive with the confirmed items as labels.
"""

import hashlib
import json
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Optional

from PIL import Image, UnidentifiedImageError
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.dataset.archive import Archive, Label
from app.db.models import (
    BaseUnit, Draft, DraftItem, DraftPhoto, DraftStatus, Product, ProductAlias, StockLot, as_utc, utcnow,
)
from app.ingest.pipeline import IntakeAnalysis, IntakeItem
from app.inventory import service
from app.inventory.units import UnitError, convert_to, normalize


class DraftError(ValueError):
    """The draft can't be confirmed as it is (e.g. an item without a usable quantity)."""


class DraftClosedError(ValueError):
    """The draft was already confirmed or discarded."""


# ---------- photos ----------

def save_photo(uploads_dir: Path, data: bytes) -> tuple[str, str]:
    """Store an original upload once, named by its content. Returns (sha256, path under data dir)."""
    sha = hashlib.sha256(data).hexdigest()
    try:
        with Image.open(BytesIO(data)) as image:
            ext = ".png" if image.format == "PNG" else ".jpg"
    except (UnidentifiedImageError, OSError):
        ext = ".jpg"
    target = uploads_dir / f"{sha}{ext}"
    if not target.exists():
        uploads_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return sha, f"{uploads_dir.name}/{target.name}"


# ---------- creating ----------

_ITEM_FIELDS = ("name", "brand", "variant", "category", "count", "package_size", "package_unit",
                "estimated_weight", "weight_unit", "barcode", "price", "confidence", "notes", "product_id",
                "facts_from")


def _draft_item(item: IntakeItem, draft_id: int, position: int, product: Optional[Product]) -> DraftItem:
    values = {name: getattr(item, name) for name in _ITEM_FIELDS}
    if values["product_id"] is None and product is not None:
        values["product_id"] = product.id
    return DraftItem(
        draft_id=draft_id, position=position, origin=item.origin,
        count_kind=item.count_kind.value if item.count_kind else None,
        barcode_seen_by=item.barcode_seen_by.value if item.barcode_seen_by else None,
        warnings=json.dumps(item.warnings) if item.warnings else None,
        ai_original=item.model_dump_json(), **values,
    )


def create_draft(session: Session, uploads_dir: Path, photos: list[bytes], analysis: IntakeAnalysis,
                 hints: Optional[str] = None, source: str = "upload") -> Draft:
    result, call = analysis.result, analysis.call
    draft = Draft(
        source=source, image_kind=result.image_kind.value, hints=hints, notes=result.notes,
        warnings=json.dumps(result.warnings) if result.warnings else None, ai_used=result.ai_used,
    )
    if call is not None:
        draft.model_id, draft.ai_latency_ms = call.model_id, call.latency_ms
        draft.ai_input_tokens, draft.ai_output_tokens = call.usage.input_tokens, call.usage.output_tokens
        draft.ai_cost_usd, draft.ai_raw = call.cost_usd, call.raw_text
    session.add(draft)
    session.flush()
    for position, data in enumerate(photos, start=1):
        sha, file = save_photo(uploads_dir, data)
        session.add(DraftPhoto(draft_id=draft.id, position=position, sha256=sha, file=file))
    for position, item in enumerate(result.items, start=1):
        product = find_product(session, item.name, item.brand, item.barcode, item.variant)
        session.add(_draft_item(item, draft.id, position, product))
    session.commit()
    session.refresh(draft)
    return draft


# ---------- matching ----------

def _norm(text: Optional[str]) -> str:
    return " ".join((text or "").lower().split())


def find_product(session: Session, name: str, brand: Optional[str] = None, barcode: Optional[str] = None,
                 variant: Optional[str] = None) -> Optional[Product]:
    """The catalog product an item most likely is, or None. Conservative: no guessing between two."""
    if barcode:
        product = session.exec(select(Product).where(Product.barcode == barcode)).first()
        if product:
            return product
    candidates = {_norm(x) for x in (f"{brand or ''} {name}", name, variant, f"{brand or ''} {variant or ''}") if _norm(x)}
    alias = session.exec(select(ProductAlias).where(col(ProductAlias.alias).in_(candidates))).first()
    if alias:
        return session.get(Product, alias.product_id)
    same_name = session.exec(select(Product).where(func.lower(Product.name) == _norm(name))).all()
    if brand:
        same_name = [p for p in same_name if p.brand is None or _norm(p.brand) == _norm(brand)]
    return same_name[0] if len(same_name) == 1 else None


# ---------- quantities ----------

def base_unit_for(item: DraftItem) -> BaseUnit:
    """How a new product should be measured, judging from the draft line.
    Counted produce (6 onions) is measured in pieces even when a weight estimate is given."""
    if item.count_kind == "piece" and item.count:
        return BaseUnit.pcs
    for unit in (item.package_unit if item.count_kind == "package" else None, item.weight_unit):
        if unit:
            try:
                return normalize(1, unit)[1]
            except UnitError:
                pass
    return BaseUnit.pcs


def package_size_for(item: DraftItem, base: BaseUnit) -> Optional[float]:
    if item.package_size is None or not item.package_unit:
        return None
    try:
        return convert_to(item.package_size, item.package_unit, base)
    except UnitError:
        return None


def quantity_for(item: DraftItem, product: Product) -> float:
    """Total amount in the product's base unit, or DraftError saying what's missing."""
    base, count = product.base_unit, item.count
    try:
        if item.count_kind == "package" and count and item.package_size and item.package_unit:
            return count * convert_to(item.package_size, item.package_unit, base)
        if base == BaseUnit.pcs and count:
            return count
        if item.estimated_weight and item.weight_unit:
            return convert_to(item.estimated_weight, item.weight_unit, base)
        if count and product.package_size:
            return count * product.package_size
    except UnitError as exc:
        raise DraftError(f"'{item.name}': {exc}") from exc
    raise DraftError(f"'{item.name}' needs an amount in {base.value} (a package size, a weight or a count)")


# ---------- confirming ----------

def _require_open(draft: Draft) -> None:
    if draft.status != DraftStatus.open:
        raise DraftClosedError(f"This draft is already {draft.status.value}")


def active_items(session: Session, draft: Draft) -> list[DraftItem]:
    return list(session.exec(select(DraftItem).where(DraftItem.draft_id == draft.id, DraftItem.removed == False)  # noqa: E712
                             .order_by(DraftItem.position)).all())


def _product_for(session: Session, item: DraftItem) -> Product:
    if item.product_id is not None:
        product = session.get(Product, item.product_id)
        if product is None:
            raise DraftError(f"'{item.name}': product {item.product_id} doesn't exist")
        return product
    found = find_product(session, item.name, item.brand, item.barcode, item.variant)
    if found:
        return found
    base = base_unit_for(item)
    barcode = item.barcode
    if barcode and session.exec(select(Product).where(Product.barcode == barcode)).first():
        barcode = None
    product = Product(name=item.name.strip(), brand=item.brand, category=item.category, barcode=barcode,
                      base_unit=base, package_size=package_size_for(item, base))
    session.add(product)
    session.flush()
    return product


def confirm_draft(session: Session, draft: Draft, archive: Archive, data_dir: Path,
                  purchased_at: Optional[datetime] = None) -> list[StockLot]:
    """Put the reviewed items into stock and the photos + labels into the training archive."""
    _require_open(draft)
    items = active_items(session, draft)
    if not items:
        raise DraftError("Nothing to confirm: every item was removed")

    lots, labels = [], []
    bought = as_utc(purchased_at) or as_utc(draft.purchased_at) or utcnow()
    try:
        for item in items:
            product = _product_for(session, item)
            amount = quantity_for(item, product)
            lot = service.add_lot(session, product, amount, product.base_unit.value, store_id=draft.store_id,
                                  purchased_at=bought, expires_on=item.expires_on, person_id=draft.person_id,
                                  note=f"draft {draft.id}", commit=False)
            item.product_id, item.lot_id = product.id, lot.id
            session.add(item)
            lots.append(lot)
            labels.append(Label(
                name=item.name, brand=item.brand, variant=item.variant, category=item.category, count=item.count,
                count_kind=item.count_kind, quantity=amount, base_unit=product.base_unit.value,
                package_size=item.package_size, package_unit=item.package_unit,
                estimated_weight=item.estimated_weight, weight_unit=item.weight_unit, barcode=item.barcode,
                price=item.price, product_id=product.id,
            ))
    except (DraftError, UnitError):
        session.rollback()
        raise

    draft.status, draft.closed_at, draft.purchased_at = DraftStatus.confirmed, utcnow(), bought
    session.add(draft)
    session.commit()

    photos = session.exec(select(DraftPhoto).where(DraftPhoto.draft_id == draft.id)
                          .order_by(DraftPhoto.position)).all()
    archive.add_sample(draft.id, [(p.sha256, data_dir / p.file) for p in photos], labels,
                       image_kind=draft.image_kind, source=draft.source)
    for lot in lots:
        session.refresh(lot)
    return lots


def discard_draft(session: Session, draft: Draft, data_dir: Path) -> None:
    """Close a draft without touching stock. Its photos are deleted unless another draft uses them."""
    _require_open(draft)
    draft.status, draft.closed_at = DraftStatus.discarded, utcnow()
    session.add(draft)
    session.commit()
    for photo in session.exec(select(DraftPhoto).where(DraftPhoto.draft_id == draft.id)).all():
        still_used = session.exec(
            select(DraftPhoto).join(Draft, DraftPhoto.draft_id == Draft.id)
            .where(DraftPhoto.sha256 == photo.sha256, Draft.status != DraftStatus.discarded)).first()
        if not still_used:
            (data_dir / photo.file).unlink(missing_ok=True)
