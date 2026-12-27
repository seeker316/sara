from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, col, or_, select

from app.api.schemas import AliasCreate, ProductCreate, ProductRead, ProductUpdate
from app.barcode.codes import normalize_code
from app.db.models import BaseUnit, Product, ProductAlias
from app.db.session import get_session
from app.inventory.units import UnitError, format_quantity, parse_quantity

router = APIRouter(prefix="/products", tags=["products"])


def _package_size(text: Optional[str], base_unit: BaseUnit) -> Optional[float]:
    if not text:
        return None
    amount, base = parse_quantity(text)
    if base != base_unit:
        raise UnitError(f"Package size '{text}' doesn't match unit {base_unit.value}")
    return amount


def to_read(session: Session, product: Product) -> ProductRead:
    aliases = session.exec(
        select(ProductAlias.alias).where(ProductAlias.product_id == product.id).order_by(ProductAlias.alias)
    ).all()
    data = ProductRead.model_validate(product)
    data.aliases = list(aliases)
    if product.package_size is not None:
        data.package_size_display = format_quantity(product.package_size, product.base_unit)
    return data


def _get(session: Session, product_id: int) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(404, "Product not found")
    return product


def _barcode(text: Optional[str]) -> Optional[str]:
    """Barcodes are stored in one canonical form (see app.barcode.codes) so scans always match."""
    if not text or not text.strip():
        return None
    code = normalize_code(text)
    if code is None:
        raise HTTPException(422, f"'{text}' is not a valid product barcode (wrong length or check digit)")
    return code


def _check_barcode_free(session: Session, barcode: Optional[str], exclude_id: Optional[int] = None) -> None:
    if not barcode:
        return
    existing = session.exec(select(Product).where(Product.barcode == barcode)).first()
    if existing and existing.id != exclude_id:
        raise HTTPException(409, f"Barcode already belongs to '{existing.name}' (id {existing.id})")


def _add_alias(session: Session, product: Product, alias: str) -> None:
    key = alias.strip().lower()
    if not key:
        return
    existing = session.exec(select(ProductAlias).where(ProductAlias.alias == key)).first()
    if existing:
        if existing.product_id != product.id:
            raise HTTPException(409, f"Alias '{alias}' already belongs to product {existing.product_id}")
        return
    session.add(ProductAlias(product_id=product.id, alias=key))


@router.get("", response_model=list[ProductRead])
def list_products(
    q: Optional[str] = None,
    category: Optional[str] = None,
    session: Session = Depends(get_session),
):
    """List products; `q` searches name, brand and aliases."""
    query = select(Product)
    if q:
        like = f"%{q.strip().lower()}%"
        alias_ids = select(ProductAlias.product_id).where(col(ProductAlias.alias).like(like))
        query = query.where(
            or_(
                col(Product.name).ilike(like),
                col(Product.brand).ilike(like),
                col(Product.id).in_(alias_ids),
            )
        )
    if category:
        query = query.where(col(Product.category).ilike(category))
    products = session.exec(query.order_by(Product.name)).all()
    return [to_read(session, p) for p in products]


@router.post("", response_model=ProductRead, status_code=201)
def create_product(body: ProductCreate, session: Session = Depends(get_session)):
    barcode = _barcode(body.barcode)
    _check_barcode_free(session, barcode)
    product = Product(
        name=body.name.strip(),
        brand=body.brand,
        category=body.category,
        barcode=barcode,
        base_unit=body.base_unit,
        package_size=_package_size(body.package_size, body.base_unit),
        shelf_life_days=body.shelf_life_days,
        personal=body.personal,
        lead_days=body.lead_days,
    )
    session.add(product)
    session.flush()
    for alias in body.aliases:
        _add_alias(session, product, alias)
    session.commit()
    session.refresh(product)
    return to_read(session, product)


@router.get("/by-barcode/{barcode}", response_model=ProductRead)
def get_by_barcode(barcode: str, session: Session = Depends(get_session)):
    code = normalize_code(barcode)
    product = session.exec(select(Product).where(Product.barcode == code)).first() if code else None
    if product is None:
        raise HTTPException(404, "No product with this barcode yet")
    return to_read(session, product)


@router.get("/{product_id}", response_model=ProductRead)
def get_product(product_id: int, session: Session = Depends(get_session)):
    return to_read(session, _get(session, product_id))


@router.patch("/{product_id}", response_model=ProductRead)
def update_product(product_id: int, body: ProductUpdate, session: Session = Depends(get_session)):
    product = _get(session, product_id)
    changes = body.model_dump(exclude_unset=True)
    if "barcode" in changes:
        changes["barcode"] = _barcode(changes["barcode"])
        _check_barcode_free(session, changes["barcode"], exclude_id=product.id)
    if "package_size" in changes:
        changes["package_size"] = _package_size(changes["package_size"], product.base_unit)
    if changes.get("personal", False) is None:
        del changes["personal"]  # it's either personal or shared
    for field, value in changes.items():
        setattr(product, field, value)
    session.add(product)
    session.commit()
    session.refresh(product)
    return to_read(session, product)


@router.post("/{product_id}/aliases", response_model=ProductRead, status_code=201)
def add_alias(product_id: int, body: AliasCreate, session: Session = Depends(get_session)):
    product = _get(session, product_id)
    _add_alias(session, product, body.alias)
    session.commit()
    return to_read(session, product)
