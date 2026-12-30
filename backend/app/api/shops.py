"""Shopping apps (Zepto, Swiggy Instamart...) and the plan for buying the shopping list.

Nothing here places an order: SARA compares and advises. A bill (POST /shops/{id}/bill) fills
the app's cart and reads the bill it shows, so the fees are exact.
"""

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app import choices
from app.ai.base import ProviderError
from app.ai.registry import ModelRegistry, get_registry
from app.config import get_settings
from app.db.models import AppBill, Product
from app.db.session import get_session
from app.prices.sources import PriceSource, get_price_sources
from app.shops import fees as fee_rules
from app.shops.base import Bill, Offer, Pick, ShopError, SignInNeeded
from app.shops.match import find_offer, remember_choice, search
from app.commands.understand import display_name
from app.prefs.learn import record_swap
from app.prefs.traits import trait_provider
from app.shops.plan import LastPlan, Plan, last_plan, plan_shopping
from app.shops.registry import FeeRules, ShopRegistry, UnknownAppError, get_shop_registry

router = APIRouter(prefix="/shops", tags=["shops"])


class AppRead(BaseModel):
    id: str
    name: str
    store: str
    adapter: str
    enabled: bool
    signed_in: bool
    address_set: bool
    bill_touches_app_cart: bool  # a bill replaces the cart you see in the app on your phone
    fees: FeeRules  # as configured, corrected by the last bill


class AppSwitch(BaseModel):
    enabled: Optional[bool] = Field(None, description="true on, false off, null: back to shops.yaml")


class PlanRequest(BaseModel):
    entry_ids: Optional[list[int]] = Field(None, description="Shopping list entries to plan (empty: all open ones)")
    refresh: bool = Field(False, description="Ask the apps again instead of reusing prices from the last 30 min")
    look_up_reviews: int = Field(0, ge=0, le=5, description="Look up public reviews of at most this many "
                                 "unfamiliar products on the web (a model call each; answers are kept)")
    look_up_traits: int = Field(5, ge=0, le=10, description="When someone has a diet rule or wants a quality: "
                                "ask a model about at most this many products whose labels and name don't "
                                "tell (answers are kept)")


class BillItem(BaseModel):
    key: str = Field(description="The app's product id, from a plan (offer.key) or a search")
    packs: int = Field(ge=1, le=50)


class BillRequest(BaseModel):
    items: list[BillItem] = Field(min_length=1, max_length=40)
    replace_app_cart: bool = Field(False, description="Needed for apps whose bill replaces the cart you see "
                                                      "in the app (Instamart)")


class BillRead(Bill):
    id: int
    estimate_note: Optional[str] = None


class ChoiceRequest(BaseModel):
    product_id: int
    key: str = Field(description="The app's product that stands for ours from now on")
    person_id: Optional[int] = None


def _app(registry: ShopRegistry, app_id: str):
    try:
        return registry.app(app_id)
    except UnknownAppError as exc:
        raise HTTPException(404, str(exc).strip("'\"")) from exc


def _read(session: Session, registry: ShopRegistry, spec) -> AppRead:
    app = registry.app(spec.id)
    return AppRead(id=spec.id, name=spec.name, store=app.store_name, adapter=spec.adapter,
                   enabled=registry.enabled(session, spec.id), signed_in=app.signed_in(),
                   address_set=bool(spec.address_id), bill_touches_app_cart=app.bill_touches_app_cart,
                   fees=fee_rules.learned(session, spec.fees, spec.id))


@router.get("", response_model=list[AppRead])
def list_apps(session: Session = Depends(get_session), registry: ShopRegistry = Depends(get_shop_registry)):
    """The shopping apps in shops.yaml, whether each is on and signed in."""
    return [_read(session, registry, spec) for spec in registry.specs()]


@router.put("/{app_id}", response_model=AppRead)
def switch_app(app_id: str, body: AppSwitch, session: Session = Depends(get_session),
               registry: ShopRegistry = Depends(get_shop_registry)):
    """Switch an app on or off for planning (kept until changed; null: back to shops.yaml)."""
    _app(registry, app_id)
    registry.set_enabled(session, app_id, body.enabled)
    return _read(session, registry, registry.spec(app_id))


def _shop_error(exc: ShopError) -> HTTPException:
    return HTTPException(401 if isinstance(exc, SignInNeeded) else 502, str(exc))


@router.get("/{app_id}/search", response_model=list[Offer])
def search_app(app_id: str, q: str, refresh: bool = False, session: Session = Depends(get_session),
               registry: ShopRegistry = Depends(get_shop_registry)):
    """What the app has for this text, today's prices."""
    app = _app(registry, app_id)
    try:
        return search(session, app, [q.strip()], get_settings().shop_cache_minutes, refresh)[q.strip()]
    except ShopError as exc:
        raise _shop_error(exc) from exc


def _review_provider(session: Session, models: ModelRegistry):
    model_id = get_settings().review_model or choices.resolved(session, models, choices.COMMAND_MODEL)
    try:
        return models.provider(model_id)
    except ProviderError:
        return None


@router.post("/plan", response_model=Plan)
def make_plan(body: PlanRequest, session: Session = Depends(get_session),
              registry: ShopRegistry = Depends(get_shop_registry), models: ModelRegistry = Depends(get_registry),
              sources: list[PriceSource] = Depends(get_price_sources)):
    """The cheapest sensible way to buy the list: which items from which app or shop, with each
    order's fees, the comparison with one place for everything, and a summary to say aloud."""
    provider = _review_provider(session, models) if body.look_up_reviews and get_settings().reviews_web else None
    return plan_shopping(session, registry, sources, entry_ids=body.entry_ids, refresh=body.refresh,
                         provider=provider, look_up_reviews=body.look_up_reviews,
                         trait_provider=trait_provider(session, models) if body.look_up_traits else None,
                         look_up_traits=body.look_up_traits)


@router.get("/plan/last", response_model=LastPlan)
def get_last_plan(session: Session = Depends(get_session)):
    """The last plan with why each product was picked, what else it could have been, and what
    was left out and why (a diet rule, a dislike, poor ratings)."""
    last = last_plan(session)
    if last is None:
        raise HTTPException(404, "No plan yet")
    return last


@router.post("/{app_id}/bill", response_model=BillRead)
def make_bill(app_id: str, body: BillRequest, session: Session = Depends(get_session),
              registry: ShopRegistry = Depends(get_shop_registry)):
    """Fill the app's cart with these products and return the exact bill it shows. Orders
    nothing. The fees it shows correct SARA's estimates from now on."""
    app = _app(registry, app_id)
    if app.bill_touches_app_cart and not body.replace_app_cart:
        raise HTTPException(409, f"A bill on {app.name} replaces the cart you see in its app. "
                                 "Send replace_app_cart: true to go ahead.")
    try:
        picks = [Pick(offer=find_offer(session, app, item.key), packs=item.packs) for item in body.items]
        bill = app.bill(picks)
    except ShopError as exc:
        raise _shop_error(exc) from exc
    row = AppBill(app_id=app.id, items_total=bill.items_total, total=bill.total,
                  fees=json.dumps([f.model_dump() for f in bill.fees]),
                  lines=json.dumps([line.model_dump() for line in bill.lines]))
    session.add(row)
    session.commit()
    session.refresh(row)
    expected = round(sum(p.offer.price * p.packs for p in picks), 2)
    note = None
    if bill.items_total is not None and abs(bill.items_total - expected) >= 1:
        note = f"Items came to ₹{bill.items_total:g}, not the ₹{expected:g} the search showed: prices changed"
    return BillRead(**bill.model_dump(), id=row.id, estimate_note=note)


@router.get("/bills", response_model=list[BillRead])
def recent_bills(app_id: Optional[str] = None, limit: int = 10, session: Session = Depends(get_session)):
    query = select(AppBill).order_by(col(AppBill.created_at).desc()).limit(min(limit, 50))
    if app_id:
        query = query.where(AppBill.app_id == app_id)
    return [BillRead(id=row.id, app_id=row.app_id, items_total=row.items_total, total=row.total,
                     fees=json.loads(row.fees), lines=json.loads(row.lines)) for row in session.exec(query).all()]


def _learn_from_swap(session: Session, place: str, product: Product, offer, person_id) -> None:
    """Picking another product than the planner did teaches SARA a little about tastes."""
    last = last_plan(session)
    found = None
    for item in (last.items if last else []):
        if item.picked and item.picked.place == place and (item.picked.product_id == product.id or (
                item.picked.substitute and item.label.split(" (")[0] in (product.name, display_name(product)))):
            found = item
            break
    if found is None or found.offer_key == offer.key:
        return
    picked = found.picked
    dropped = picked.brand or (product.brand if not picked.substitute else None)
    chosen = offer.brand or (product.brand if offer.name.lower().startswith((product.brand or "~").lower()) else None)
    record_swap(session, person_id=person_id, chosen_brand=chosen, dropped_brand=dropped,
                category=product.category, product_id=product.id)


@router.put("/{app_id}/choices", status_code=204)
def choose_offer(app_id: str, body: ChoiceRequest, session: Session = Depends(get_session),
                 registry: ShopRegistry = Depends(get_shop_registry)):
    """Correct a match: this app product stands for our product from now on."""
    app = _app(registry, app_id)
    product = session.get(Product, body.product_id)
    if product is None:
        raise HTTPException(404, "No such product")
    try:
        offer = find_offer(session, app, body.key)
    except ShopError as exc:
        raise HTTPException(404, str(exc)) from exc
    _learn_from_swap(session, app.store_name, product, offer, body.person_id)
    remember_choice(session, app.id, product, offer, body.person_id)
