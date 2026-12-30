"""What the public thinks of a product: star ratings shown by shopping apps, and reviews found
on the web by a model that can search (Gemini with Google Search).

Each answer is kept (ProductReview) and reused for SARA_REVIEW_MAX_AGE_DAYS, so a product is
looked up rarely. Web lookups cost a little (a model call with a search), so they run only
when asked: POST /reviews/lookup, or the planner's `look_up_reviews` limit.
"""

import json
import logging
import re
from datetime import timedelta
from typing import Optional

from pydantic import BaseModel
from sqlmodel import Session, col, select

from app.ai.base import Provider, ProviderError
from app.ai.extract import InvalidOutputError, parse_result, prompt_template
from app.ai.usage import note
from app.db.models import ProductReview, as_utc, utcnow
from app.shops.base import Offer

log = logging.getLogger("sara.reviews")

WEB = "web"
SCHEMA = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean"},
        "rating": {"type": ["number", "null"]},
        "rating_count": {"type": ["integer", "null"]},
        "summary": {"type": "string"},
    },
    "required": ["found", "rating", "rating_count", "summary"],
}
_SIZE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:kg|g|gm|gms|ml|l|ltr|pcs?|pieces?|x)\b", re.I)


class ReviewAnswer(BaseModel):
    found: bool = False
    rating: Optional[float] = None
    rating_count: Optional[int] = None
    summary: str = ""


def clean_name(text: str) -> str:
    """A product name safe to put in a prompt: letters, digits and a little punctuation, short."""
    return " ".join(re.sub(r"[^\w\s&.'+%-]", " ", text or "").split())[:80]


def review_key(brand: Optional[str], name: str) -> str:
    """The same product, whichever app or size: "Amul Taaza Toned Milk 500 ml" -> "amul taaza toned milk"."""
    words = re.findall(r"[a-z0-9]+", _SIZE.sub(" ", f"{brand or ''} {name}".lower()))
    seen: list[str] = []
    for word in words:
        if word not in seen:
            seen.append(word)
    return " ".join(seen)


def latest(session: Session, key: str, max_age_days: int) -> list[ProductReview]:
    """The newest answer of each source for this product, if not too old."""
    since = utcnow() - timedelta(days=max_age_days)
    rows = session.exec(select(ProductReview).where(ProductReview.key == key, ProductReview.fetched_at >= since)
                        .order_by(col(ProductReview.fetched_at).desc())).all()
    newest: dict[str, ProductReview] = {}
    for row in rows:
        newest.setdefault(row.source, row)
    return list(newest.values())


def best_rating(reviews: list[ProductReview]) -> tuple[Optional[float], Optional[int], Optional[str]]:
    """The rating with the most ratings behind it: (stars, how many, from where)."""
    rated = [r for r in reviews if r.rating is not None]
    if not rated:
        return None, None, None
    top = max(rated, key=lambda r: (r.rating_count or 0, as_utc(r.fetched_at)))
    return top.rating, top.rating_count, top.source


def keep_app_ratings(session: Session, offers: list[Offer]) -> None:
    """Remember the star ratings apps show, so the same product on another app gets them too."""
    for offer in offers:
        if offer.rating is None:
            continue
        key = review_key(offer.brand, offer.name)
        row = session.exec(select(ProductReview).where(ProductReview.key == key,
                                                       ProductReview.source == offer.app_id)).first()
        row = row or ProductReview(key=key, source=offer.app_id)
        row.rating, row.rating_count, row.fetched_at = offer.rating, offer.rating_count, utcnow()
        session.add(row)
    session.commit()


def look_up(session: Session, provider: Provider, brand: Optional[str], name: str) -> ProductReview:
    """Ask the web, keep and return the answer. Raises ProviderError if the model can't search."""
    if not provider.searches_web:
        raise ProviderError(f"Model '{provider.spec.id}' can't search the web; set SARA_REVIEW_MODEL")
    product = clean_name(f"{brand} {name}" if brand and brand.lower() not in name.lower() else name)
    prompt = prompt_template("reviews.md").replace("{product}", product).replace(
        "{schema}", json.dumps(SCHEMA, separators=(",", ":")))
    raw, pages = provider.generate_with_search(prompt, SCHEMA)
    note(session, "reviews", provider.spec.id, raw.usage, provider.spec.cost(raw.usage))
    try:
        answer = parse_result(raw.text, ReviewAnswer) if raw.ok else ReviewAnswer(summary="No answer")
    except InvalidOutputError:
        answer = ReviewAnswer(summary="No usable answer")
    rating = answer.rating if answer.found and answer.rating is not None and 0 < answer.rating <= 5 else None
    row = ProductReview(key=review_key(brand, name), source=WEB, rating=rating,
                        rating_count=answer.rating_count if rating is not None else None,
                        summary=answer.summary[:400] if answer.summary else None,
                        sources=json.dumps(pages[:5]), model_id=provider.spec.id)
    session.add(row)
    session.commit()
    session.refresh(row)
    log.info("reviews looked up model=%s found=%s pages=%d", provider.spec.id, answer.found, len(pages))
    return row
