"""What the public thinks of a product: app star ratings and reviews found on the web."""

import json
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session

from app import choices
from app.ai.base import ProviderError
from app.ai.registry import ModelRegistry, get_registry
from app.config import get_settings
from app.db.models import Product, ProductReview
from app.db.session import get_session
from app.reviews.service import latest, look_up, review_key

router = APIRouter(prefix="/reviews", tags=["reviews"])


class ReviewRead(BaseModel):
    source: str  # web, or a shopping app's id
    rating: Optional[float]
    rating_count: Optional[int]
    summary: Optional[str]
    pages: list[dict]  # [{"title", "url"}] for web answers
    model_id: Optional[str]
    fetched_at: datetime


class LookupRequest(BaseModel):
    product_id: Optional[int] = None
    brand: Optional[str] = None
    name: Optional[str] = None


def _read(row: ProductReview) -> ReviewRead:
    return ReviewRead(source=row.source, rating=row.rating, rating_count=row.rating_count, summary=row.summary,
                      pages=json.loads(row.sources or "[]"), model_id=row.model_id, fetched_at=row.fetched_at)


def _what(session: Session, product_id, brand, name) -> tuple[Optional[str], str]:
    if product_id is not None:
        product = session.get(Product, product_id)
        if product is None:
            raise HTTPException(404, "No such product")
        return product.brand, product.name
    if not name:
        raise HTTPException(422, "Give product_id, or a name (and brand)")
    return brand, name


@router.get("", response_model=list[ReviewRead])
def get_reviews(product_id: Optional[int] = None, brand: Optional[str] = None, name: Optional[str] = None,
                session: Session = Depends(get_session)):
    """What is known already (nothing is looked up)."""
    brand, name = _what(session, product_id, brand, name)
    return [_read(r) for r in latest(session, review_key(brand, name), get_settings().review_max_age_days)]


@router.post("/lookup", response_model=ReviewRead)
def look_up_reviews(body: LookupRequest, session: Session = Depends(get_session),
                    models: ModelRegistry = Depends(get_registry)):
    """Search the web for reviews now (one model call with a web search)."""
    settings = get_settings()
    if not settings.reviews_web:
        raise HTTPException(403, "Web reviews are switched off (SARA_REVIEWS_WEB=false)")
    brand, name = _what(session, body.product_id, body.brand, body.name)
    model_id = settings.review_model or choices.resolved(session, models, choices.COMMAND_MODEL)
    try:
        return _read(look_up(session, models.provider(model_id), brand, name))
    except ProviderError as exc:
        raise HTTPException(503, str(exc)) from exc
