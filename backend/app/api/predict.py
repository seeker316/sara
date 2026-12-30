"""Run-out predictions, alerts, and the routines that teach them."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, select

from app.api.schemas import AlertRead, ForecastRead, RoutineRead, RoutineSet
from app.commands.act import PACK_WORDS
from app.commands.understand import display_name
from app.config import get_settings
from app.db.models import BaseUnit, Person, Product, Routine
from app.db.session import get_session
from app.inventory.units import convert_to, format_quantity
from app.predict.service import Forecast, describe, forecast, needs_attention, rate_text, save_routine
from app.prefs.score import load_tastes
from app.prefs.suggest import suggestion
from app.prices.compare import where_to_buy
from app.prices.sources import PriceSource, get_price_sources

router = APIRouter(tags=["prediction"])


def forecast_read(item: Forecast) -> ForecastRead:
    product = item.product
    return ForecastRead(
        product_id=product.id, name=product.name, brand=product.brand, personal=product.personal,
        owner_id=item.owner_id, owner=item.owner, base_unit=product.base_unit, remaining=item.remaining,
        estimated=item.estimated, estimated_display=format_quantity(item.estimated, product.base_unit),
        in_stock=item.in_stock, per_day=item.per_day, routine_per_day=item.routine_per_day,
        learned_per_day=item.learned_per_day, samples=item.samples,
        days_left=round(item.days_left, 1) if item.days_left is not None else None,
        runs_out_on=item.runs_out_on, lead_days=item.lead_days, status=item.status,
        on_shopping_list=item.on_shopping_list, message=describe(item, display_name(product)))


def _for_person(items: list[Forecast], person_id: Optional[int]) -> list[Forecast]:
    """A person's view: shared products, and their own personal ones."""
    if person_id is None:
        return items
    return [f for f in items if not f.product.personal or f.owner_id == person_id]


def _check_person(session: Session, person_id: Optional[int]) -> None:
    if person_id is not None and session.get(Person, person_id) is None:
        raise HTTPException(404, "Person not found")


@router.get("/predictions", response_model=list[ForecastRead])
def get_predictions(person_id: Optional[int] = None,
                    status: Optional[str] = Query(None, description="ok, low, out or unknown"),
                    session: Session = Depends(get_session)):
    """When each product runs out: today's estimate, the rate and days left. Personal products
    have one line per owner; `person_id` shows only shared products and that person's own."""
    _check_person(session, person_id)
    items = _for_person(forecast(session, default_lead_days=get_settings().alert_days), person_id)
    return [forecast_read(f) for f in items if status is None or f.status == status]


@router.get("/alerts", response_model=list[AlertRead])
def get_alerts(person_id: Optional[int] = None, session: Session = Depends(get_session),
               sources: list[PriceSource] = Depends(get_price_sources)):
    """What is low or out, most urgent first, with where it's cheapest. A personal product's
    alert carries its owner, who is the one to tell."""
    _check_person(session, person_id)
    settings = get_settings()
    items = needs_attention(_for_person(forecast(session, default_lead_days=settings.alert_days), person_id))
    alerts = []
    tastes = load_tastes(session) if items else None
    for item in items:
        best = where_to_buy(session, item.product, sources, half_life_days=settings.price_half_life_days,
                            max_age_days=settings.price_max_age_days)
        instead = suggestion(session, tastes, item.owner_id if item.product.personal else None, item.product, best,
                             sources, half_life_days=settings.price_half_life_days,
                             max_age_days=settings.price_max_age_days)
        alerts.append(AlertRead(**forecast_read(item).model_dump(), where_to_buy=best.summary,
                                cheapest_store=best.cheapest.store_name if best.cheapest else None,
                                suggestion=instead))
    return alerts


def routine_read(session: Session, routine: Routine) -> RoutineRead:
    product = session.get(Product, routine.product_id)
    person = session.get(Person, routine.person_id) if routine.person_id is not None else None
    return RoutineRead(id=routine.id, product_id=product.id, name=display_name(product),
                       person_id=routine.person_id, person=person.name if person else None,
                       per_day=routine.per_day, per_day_display=rate_text(routine.per_day, product.base_unit),
                       note=routine.note, updated_at=routine.updated_at)


@router.get("/routines", response_model=list[RoutineRead])
def list_routines(product_id: Optional[int] = None, session: Session = Depends(get_session)):
    query = select(Routine)
    if product_id is not None:
        query = query.where(Routine.product_id == product_id)
    return [routine_read(session, r) for r in session.exec(query.order_by(Routine.product_id, Routine.id)).all()]


@router.put("/routines", response_model=RoutineRead)
def set_routine(body: RoutineSet, session: Session = Depends(get_session)):
    """Set how fast something is used, replacing what was set for the same product and person.
    Example: {"product_id": 3, "amount": 1, "unit": "l", "every_days": 1} for 1 L a day."""
    product = session.get(Product, body.product_id)
    if product is None:
        raise HTTPException(404, "Product not found")
    _check_person(session, body.person_id)
    unit = body.unit.strip().lower()
    if unit in PACK_WORDS:
        if not product.package_size and product.base_unit != BaseUnit.pcs:
            raise HTTPException(422, f"{product.name} has no pack size; give the amount in "
                                     f"{product.base_unit.value} instead")
        amount = body.amount * (product.package_size or 1)
    else:
        amount = convert_to(body.amount, unit, product.base_unit)
    routine = save_routine(session, product, body.person_id, amount / body.every_days, body.note)
    return routine_read(session, routine)


@router.delete("/routines/{routine_id}", status_code=204)
def delete_routine(routine_id: int, session: Session = Depends(get_session)):
    routine = session.get(Routine, routine_id)
    if routine is None:
        raise HTTPException(404, "Routine not found")
    session.delete(routine)
    session.commit()
