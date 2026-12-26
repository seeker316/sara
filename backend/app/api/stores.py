from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.api.schemas import StoreCreate, StoreRead
from app.db.models import Store, StoreKind
from app.db.session import get_session

router = APIRouter(prefix="/stores", tags=["stores"])

DEFAULT_STORES = [
    ("Supermarket", StoreKind.supermarket),
    ("Local shop", StoreKind.local_shop),
    ("Zepto", StoreKind.delivery_app),
    ("Blinkit", StoreKind.delivery_app),
    ("Swiggy Instamart", StoreKind.delivery_app),
    ("BigBasket", StoreKind.delivery_app),
]


def seed_default_stores(session: Session) -> None:
    """Add the common stores the first time SARA starts."""
    if session.exec(select(Store)).first():
        return
    session.add_all(Store(name=name, kind=kind) for name, kind in DEFAULT_STORES)
    session.commit()


@router.get("", response_model=list[StoreRead])
def list_stores(session: Session = Depends(get_session)):
    return session.exec(select(Store).order_by(Store.name)).all()


@router.post("", response_model=StoreRead, status_code=201)
def create_store(body: StoreCreate, session: Session = Depends(get_session)):
    name = body.name.strip()
    if session.exec(select(Store).where(Store.name == name)).first():
        raise HTTPException(409, f"'{name}' already exists")
    store = Store(name=name, kind=body.kind)
    session.add(store)
    session.commit()
    session.refresh(store)
    return store
