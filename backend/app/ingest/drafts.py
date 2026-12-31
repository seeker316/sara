"""Drafts: what the barcode, photo and bill steps found, saved for the user to review, fix and confirm.

A bill can come with the photos or be added to the draft later (the PDF invoice that arrives
after a delivery). Confirming a draft, in one transaction:
  1. finds each item's product in the catalog (barcode, then names and aliases) or creates it,
  2. works out the quantity in the product's base unit and adds a stock lot (unless the line
     isn't kept at home: carry bags, gifts),
  3. records the purchase with what each line really cost (bill-level discounts shared out),
  4. remembers how the bill printed each product and the store's name, for the next bill,
then copies the photos (and bills, unless switched off) into the training archive with the
confirmed items as labels.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Optional

from sqlmodel import Session, col, select

from app.ai.extract import ModelCall
from app.dataset.archive import Archive, Label
from app.db.models import (
    BaseUnit, Draft, DraftItem, DraftPhoto, DraftStatus, Product, Purchase, StockLot, Store, StoreKind, as_utc,
    utcnow,
)
from app.ingest.bills import BillAnalysis, BillCheck, BillInfo, bill_check, merge_bill
from app.ingest.catalog import find_product, find_store, learn_alias, learn_store_alias
from app.ingest.documents import file_extension, sniff
from app.ingest.pipeline import IntakeItem
from app.ingest.trip import TripAnalysis, resolver
from app.inventory import service
from app.inventory.units import UnitError, convert_to, normalize
from app.purchases.service import PurchaseEntry, record_purchase


class DraftError(ValueError):
    """The draft can't be confirmed as it is (e.g. an item without a usable quantity)."""


class DraftConflict(ValueError):
    """The draft is in the wrong state for this (shown as 409)."""


class DraftClosedError(DraftConflict):
    """The draft was already confirmed or discarded."""


@dataclass
class Confirmed:
    lots: list[StockLot]
    purchase: Optional[Purchase]


# ---------- files ----------

def save_file(uploads_dir: Path, data: bytes) -> tuple[str, str, str]:
    """Store an original upload once, named by its content. Returns (sha256, path under the data
    folder, media type)."""
    sha = hashlib.sha256(data).hexdigest()
    media_type = sniff(data) or "image/jpeg"
    target = uploads_dir / f"{sha}{file_extension(media_type)}"
    if not target.exists():
        uploads_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return sha, f"{uploads_dir.name}/{target.name}", media_type


def save_photo(uploads_dir: Path, data: bytes) -> tuple[str, str]:
    sha, file, _ = save_file(uploads_dir, data)
    return sha, file


def _add_files(session: Session, draft: Draft, uploads_dir: Path, files: list[tuple[bytes, str]]) -> None:
    last = session.exec(select(DraftPhoto.position).where(DraftPhoto.draft_id == draft.id)
                        .order_by(col(DraftPhoto.position).desc())).first() or 0
    for offset, (data, role) in enumerate(files, start=1):
        sha, file, media_type = save_file(uploads_dir, data)
        session.add(DraftPhoto(draft_id=draft.id, position=last + offset, sha256=sha, file=file, role=role,
                               media_type=media_type))


# ---------- creating ----------

_ITEM_FIELDS = ("name", "brand", "variant", "category", "count", "package_size", "package_unit",
                "estimated_weight", "weight_unit", "barcode", "price", "unit_price", "bill_text", "bill_match",
                "add_to_stock", "confidence", "notes", "product_id", "facts_from")
# what a bill may change on an item that is already in the draft
_BILL_FIELDS = ("price", "unit_price", "bill_text", "bill_match", "add_to_stock", "count", "estimated_weight",
                "weight_unit", "package_size", "package_unit", "brand", "category", "variant")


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


def _add_call(draft: Draft, call: Optional[ModelCall], bill: bool = False) -> None:
    """Add one AI call to the draft's totals (a trip may need a photo call and a bill call)."""
    if call is None:
        return
    draft.ai_used = True
    draft.model_id = draft.model_id or call.model_id
    draft.ai_latency_ms = (draft.ai_latency_ms or 0) + call.latency_ms
    draft.ai_input_tokens = (draft.ai_input_tokens or 0) + call.usage.input_tokens
    draft.ai_output_tokens = (draft.ai_output_tokens or 0) + call.usage.output_tokens
    if call.cost_usd is not None:
        draft.ai_cost_usd = (draft.ai_cost_usd or 0) + call.cost_usd
    if bill:
        draft.bill_ai_raw = call.raw_text
    else:
        draft.ai_raw = call.raw_text


def _bill_day(day: date) -> datetime:
    """A bill's date as a time: midday local time, so it never slips into the next or previous day."""
    return as_utc(datetime.combine(day, time(12)))


def _apply_bill(session: Session, draft: Draft, info: BillInfo) -> None:
    draft.has_bill = True
    draft.bill_store_name, draft.bill_store_legal_name = info.store_name, info.store_legal_name
    draft.bill_store_kind, draft.bill_number = info.store_kind, info.bill_number
    draft.bill_discount, draft.bill_tax, draft.bill_total = info.discount, info.tax_added, info.total
    draft.bill_charges = json.dumps([c.model_dump() for c in info.charges]) if info.charges else None
    if draft.purchased_at is None and info.bill_date and info.bill_date <= date.today():
        draft.purchased_at = _bill_day(info.bill_date)
    if draft.store_id is None:
        store = find_store(session, info.store_name, info.store_legal_name)
        if store:
            draft.store_id = store.id


def _extend_warnings(draft: Draft, warnings: list[str]) -> None:
    if warnings:
        draft.warnings = json.dumps((json.loads(draft.warnings) if draft.warnings else []) + warnings)


def create_draft(session: Session, uploads_dir: Path, photos: list[bytes], analysis: TripAnalysis,
                 hints: Optional[str] = None, source: str = "upload", bills: Optional[list[bytes]] = None) -> Draft:
    result = analysis.result
    draft = Draft(source=source, image_kind=result.image_kind.value, hints=hints, notes=result.notes)
    _extend_warnings(draft, result.warnings)
    draft.ai_used = result.ai_used
    _add_call(draft, analysis.call)
    _add_call(draft, getattr(analysis, "bill_call", None), bill=True)
    bill = getattr(result, "bill", None)
    if bill is not None:
        _apply_bill(session, draft, bill)
    session.add(draft)
    session.flush()
    moved = set(result.bill_images)
    _add_files(session, draft, uploads_dir,
               [(data, "bill" if n in moved else "photo") for n, data in enumerate(photos, start=1)]
               + [(data, "bill") for data in bills or []])
    for position, item in enumerate(result.items, start=1):
        product = find_product(session, item.name, item.brand, item.barcode, item.variant, item.bill_text)
        session.add(_draft_item(item, draft.id, position, product))
    session.commit()
    session.refresh(draft)
    return draft


def _as_intake(item: DraftItem) -> IntakeItem:
    values = {name: getattr(item, name) for name in _ITEM_FIELDS}
    return IntakeItem.model_validate({**values, "origin": item.origin, "count_kind": item.count_kind,
                                      "barcode_seen_by": item.barcode_seen_by,
                                      "warnings": json.loads(item.warnings) if item.warnings else []})


def add_bill(session: Session, draft: Draft, uploads_dir: Path, files: list[bytes], bill: BillAnalysis) -> Draft:
    """Read a bill into a draft that has none yet: its lines are matched to the items already there."""
    _require_open(draft)
    if draft.has_bill:
        raise DraftConflict("This draft already has a bill; fix its lines instead")
    items = active_items(session, draft)
    merged, warnings = merge_bill([_as_intake(i) for i in items], bill.items, resolver(session))
    for row, item in zip(items, merged):
        for name in _BILL_FIELDS:
            setattr(row, name, getattr(item, name))
        row.count_kind = item.count_kind.value if item.count_kind else None
        row.warnings = json.dumps(item.warnings) if item.warnings else None
        session.add(row)
    last = session.exec(select(DraftItem.position).where(DraftItem.draft_id == draft.id)
                        .order_by(col(DraftItem.position).desc())).first() or 0
    for offset, item in enumerate(merged[len(items):], start=1):
        product = find_product(session, item.name, item.brand, item.barcode, item.variant, item.bill_text)
        session.add(_draft_item(item, draft.id, last + offset, product))
    _add_files(session, draft, uploads_dir, [(data, "bill") for data in files])
    _apply_bill(session, draft, bill.info)
    _add_call(draft, bill.call, bill=True)
    _extend_warnings(draft, bill.warnings + warnings)
    if bill.notes:
        draft.notes = f"{draft.notes}\nBill: {bill.notes}" if draft.notes else bill.notes
    session.add(draft)
    session.commit()
    session.refresh(draft)
    return draft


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


# ---------- the bill ----------

def charges_of(draft: Draft) -> list[dict]:
    return json.loads(draft.bill_charges) if draft.bill_charges else []


def draft_check(session: Session, draft: Draft) -> Optional[BillCheck]:
    """Does the bill add up with the lines as they are now (after edits)? None without a bill."""
    if not draft.has_bill:
        return None
    return bill_check((i.price for i in active_items(session, draft)), draft.bill_discount, draft.bill_tax,
                      (c["amount"] for c in charges_of(draft)), draft.bill_total)


# ---------- confirming ----------

def _require_open(draft: Draft) -> None:
    if draft.status != DraftStatus.open:
        raise DraftClosedError(f"This draft is already {draft.status.value}")


def active_items(session: Session, draft: Draft) -> list[DraftItem]:
    return list(session.exec(select(DraftItem).where(DraftItem.draft_id == draft.id, DraftItem.removed == False)  # noqa: E712
                             .order_by(DraftItem.position)).all())


def _existing_product(session: Session, item: DraftItem) -> Optional[Product]:
    if item.product_id is not None:
        product = session.get(Product, item.product_id)
        if product is None:
            raise DraftError(f"'{item.name}': product {item.product_id} doesn't exist")
        return product
    return find_product(session, item.name, item.brand, item.barcode, item.variant, item.bill_text)


def _product_for(session: Session, item: DraftItem) -> Product:
    found = _existing_product(session, item)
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


def _store_for(session: Session, draft: Draft) -> Optional[Store]:
    """The draft's store; from a bill: the matching saved store, else a new one. The names the bill
    used are remembered, so "Avenue Supermarts" finds DMart next time."""
    names = (draft.bill_store_name, draft.bill_store_legal_name)
    store = session.get(Store, draft.store_id) if draft.store_id is not None else None
    if store is None and any(names):
        store = find_store(session, *names)
        if store is None:
            name = (draft.bill_store_name or draft.bill_store_legal_name or "").strip()[:80]
            kind = draft.bill_store_kind if draft.bill_store_kind in StoreKind._value2member_map_ else "other"
            store = Store(name=name, kind=StoreKind(kind))
            session.add(store)
            session.flush()
    if store is not None and draft.has_bill:
        learn_store_alias(session, store, *names)
    return store


def _seen_in(item: DraftItem) -> str:
    if item.origin in ("user", "bill"):
        return item.origin
    return "both" if item.bill_text else "photo"


def confirm_draft(session: Session, draft: Draft, archive: Archive, data_dir: Path,
                  purchased_at: Optional[datetime] = None, archive_bills: bool = True) -> Confirmed:
    """Put the reviewed items into stock, record the purchase, and archive photos + labels."""
    _require_open(draft)
    items = active_items(session, draft)
    if not items:
        raise DraftError("Nothing to confirm: every item was removed")

    lots, labels, entries = [], [], []
    bought = as_utc(purchased_at) or as_utc(draft.purchased_at) or utcnow()
    purchase = None
    try:
        store = _store_for(session, draft)
        store_id = store.id if store else None
        for item in items:
            lot, amount = None, None
            if item.add_to_stock:
                product = _product_for(session, item)
                amount = quantity_for(item, product)
                lot = service.add_lot(session, product, amount, product.base_unit.value, store_id=store_id,
                                      purchased_at=bought, expires_on=item.expires_on, person_id=draft.person_id,
                                      owner_id=item.owner_id or draft.person_id,  # personal products only
                                      note=f"draft {draft.id}", commit=False)
                item.lot_id = lot.id
                lots.append(lot)
            else:  # bought, not kept: no new product for a carry bag, but known ones are linked
                product = _existing_product(session, item)
                if product is not None:
                    try:
                        amount = quantity_for(item, product)
                    except DraftError:
                        amount = None
            if product is not None:
                item.product_id = product.id
                if item.bill_text:
                    learn_alias(session, product, item.bill_text)
                labels.append(Label(
                    name=item.name, brand=item.brand, variant=item.variant, category=item.category,
                    count=item.count, count_kind=item.count_kind, quantity=amount,
                    base_unit=product.base_unit.value, package_size=item.package_size,
                    package_unit=item.package_unit, estimated_weight=item.estimated_weight,
                    weight_unit=item.weight_unit, barcode=item.barcode, price=item.price, product_id=product.id,
                    seen_in=_seen_in(item), bill_text=item.bill_text,
                ))
            session.add(item)
            entries.append(PurchaseEntry(
                description=item.bill_text or item.name, product=product, lot=lot, quantity=amount,
                base_unit=product.base_unit if product else None, line_total=item.price,
                category=item.category or (product.category if product else None), added_to_stock=item.add_to_stock,
            ))

        manual = draft.source == "manual"
        if draft.has_bill or manual or any(i.price is not None for i in items):
            purchase = record_purchase(
                session, entries, purchased_at=bought, store_id=store_id, person_id=draft.person_id,
                draft_id=draft.id, source="bill" if draft.has_bill else ("manual" if manual else "photos"),
                bill_number=draft.bill_number, discount=draft.bill_discount or 0, tax=draft.bill_tax or 0,
                charges=charges_of(draft), total=draft.bill_total, note=draft.notes if manual else None,
            )
    except (DraftError, UnitError):
        session.rollback()
        raise

    draft.status, draft.closed_at, draft.purchased_at = DraftStatus.confirmed, utcnow(), bought
    draft.store_id = store_id
    session.add(draft)
    session.commit()

    files = session.exec(select(DraftPhoto).where(DraftPhoto.draft_id == draft.id)
                         .order_by(DraftPhoto.position)).all()
    files = [f for f in files if f.role == "photo" or archive_bills]
    if files:
        archive.add_sample(draft.id, [(f.sha256, data_dir / f.file, f.role) for f in files], labels,
                           image_kind=draft.image_kind, source=draft.source)
    for lot in lots:
        session.refresh(lot)
    if purchase is not None:
        session.refresh(purchase)
    return Confirmed(lots=lots, purchase=purchase)


def discard_draft(session: Session, draft: Draft, data_dir: Path) -> None:
    """Close a draft without touching stock. Its files are deleted unless another draft uses them."""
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
