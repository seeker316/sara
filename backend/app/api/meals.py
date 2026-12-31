"""Cooking on the screen (app.meals): what can be cooked from what's at home, a dish checked
against the stock, its recipe, "we made this" (what it used comes out of the stock), and the meal
plan. Saying it does the same ("what can I cook?", "plan this week's dinners")."""

from datetime import date, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlmodel import Session

from app import meals
from app.ai.registry import ModelRegistry, get_registry
from app.api.voice import speaker
from app.commands.act import carry_out
from app.commands.understand import Action, ActionKind, display_name
from app.db.models import MealPlan
from app.db.session import get_session
from app.meals import plan
from app.planner.reminders import now

router = APIRouter(prefix="/meals", tags=["meals"])

_PERSON = Query(None, description="Cooking just for this person (id or name); empty = everyone at home")


class Missing(BaseModel):
    name: str
    amount: Optional[str]  # "200 g", when known
    must: bool  # false: it can be made without (not quite the same)
    instead: Optional[str]  # something at home that will do instead
    note: Optional[str]  # what changes without it ("less rich")


class Short(BaseModel):
    name: str
    have: str  # what's at home: "100 g"
    need: Optional[str]  # what the dish needs: "200 g"


class DishRead(BaseModel):
    name: str
    servings: int
    minutes: Optional[int]
    why: Optional[str]
    can: str  # yes (everything's there), make_do (it can be made, not quite the same) or no
    have: list[str]
    short: list[Short]
    missing: list[Missing]
    line: str  # the whole check in a line, ready to show
    recipe_id: Optional[int]


class RecipeRead(DishRead):
    ingredients: list[str]  # "paneer 200 g"
    steps: list[str]
    text: str  # what it needs (marked by what's at home) and the steps, ready to show


class Ideas(BaseModel):
    meal: str
    dishes: list[DishRead]


class CheckDish(BaseModel):
    dish: str = Field(min_length=1)
    servings: Optional[int] = Field(None, ge=1, le=20)
    person: Optional[str] = None


class Cooked(CheckDish):
    confirm: bool = False  # false: only show what would come out of the stock


class Use(BaseModel):
    product_id: int
    name: str
    amount: str


class CookedRead(BaseModel):
    dish: str
    uses: list[Use]  # what comes (or came) out of the stock
    done: bool  # it was taken out (confirm)
    reply: str
    command_id: Optional[int]  # for POST /voice/undo


class PlanRead(BaseModel):
    id: int
    day: date
    meal: str
    dish: str
    servings: int
    person_id: Optional[int]
    status: str  # planned, cooked or skipped
    check: Optional[DishRead]  # against today's stock


class MakePlan(BaseModel):
    days: int = Field(7, ge=1, le=plan.MAX_DAYS)
    meals: list[Literal["breakfast", "lunch", "dinner", "snack"]] = ["dinner"]
    start: Optional[date] = None  # empty: today (tomorrow after 8 pm)
    servings: Optional[int] = Field(None, ge=1, le=20)
    person: Optional[str] = None


class PlanMade(BaseModel):
    meals: list[PlanRead]
    to_buy: list[Missing]  # what the plan needs that isn't at home, added up (POST /meals/plan/shopping adds it)


class ChangePlan(BaseModel):
    dish: Optional[str] = None  # another dish
    status: Optional[Literal["planned", "cooked", "skipped"]] = None


class ShopFor(BaseModel):
    start: Optional[date] = None  # empty: today
    days: int = Field(7, ge=1, le=plan.MAX_DAYS)


class Added(BaseModel):
    reply: str
    command_id: Optional[int]


def _read(found: meals.Checked) -> DishRead:
    return DishRead(
        name=found.name, servings=found.servings, minutes=found.dish.minutes, why=found.dish.why, can=found.can,
        have=[n.name for n in found.have],
        short=[Short(name=n.name, have=meals.format_quantity(n.left, n.product.base_unit), need=n.amount_text())
               for n in found.short],
        missing=[Missing(name=n.name, amount=n.amount_text(), must=n.ingredient.must, instead=n.swap,
                         note=n.ingredient.note) for n in found.missing],
        line=meals.line(found), recipe_id=found.recipe_id)


def _who(session: Session, person: Optional[str], servings: Optional[int]) -> meals.Eaters:
    return meals.eaters(session, speaker(session, None, person) if person else None, servings)


def _unavailable(exc: meals.Unavailable) -> HTTPException:
    return HTTPException(503, str(exc))


@router.get("/ideas", response_model=Ideas)
def ideas(person: Optional[str] = _PERSON, meal: Optional[str] = Query(None, description="breakfast, lunch, dinner "
                                                                         "or snack; empty: the next one"),
          servings: Optional[int] = Query(None, ge=1, le=20), wish: Optional[str] = Query(None, max_length=100),
          session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry)):
    """Up to 3 dishes from what's at home (one model call), the ones that can be made fully first."""
    which = meals.meal_of(meal)
    try:
        found = meals.ideas(session, registry, _who(session, person, servings), which, wish)
    except meals.Unavailable as exc:
        raise _unavailable(exc) from exc
    return Ideas(meal=which, dishes=[_read(c) for c in found])


@router.post("/check", response_model=DishRead)
def check(body: CheckDish, session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry)):
    """One dish against the stock: what's there, what's missing, and whether it can be made anyway.
    Add what's missing with the shopping list routes."""
    try:
        return _read(meals.dish(session, registry, body.dish, _who(session, body.person, body.servings)))
    except meals.Unavailable as exc:
        raise _unavailable(exc) from exc


@router.get("/recipe", response_model=RecipeRead)
def recipe(dish: str = Query(..., min_length=1), servings: Optional[int] = Query(None, ge=1, le=20),
           person: Optional[str] = _PERSON, session: Session = Depends(get_session),
           registry: ModelRegistry = Depends(get_registry)):
    try:
        found = meals.dish(session, registry, dish, _who(session, person, servings), steps=True)
    except meals.Unavailable as exc:
        raise _unavailable(exc) from exc
    ingredients = [f"{i.name} {i.amount:g} {i.unit or ''}".strip() if i.amount else i.name
                   for i in found.dish.ingredients]
    return RecipeRead(**_read(found).model_dump(), ingredients=ingredients, steps=found.dish.steps,
                      text=meals.recipe_text(found))


@router.post("/cooked", response_model=CookedRead)
def cooked(body: Cooked, session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry)):
    """"We made this": what it used, from what's at home. With confirm, it's taken out of the stock
    (undo: POST /voice/undo) and a planned meal of it is marked cooked."""
    who = _who(session, body.person, body.servings)
    try:
        found = meals.dish(session, registry, body.dish, who)
    except meals.Unavailable as exc:
        raise _unavailable(exc) from exc
    uses, actions = [], []
    for need in found.have + found.short:
        amount = min(need.need, need.left) if need.product is not None and need.need else 0
        if amount > 0:
            uses.append(Use(product_id=need.product.id, name=display_name(need.product),
                            amount=meals.format_quantity(amount, need.product.base_unit)))
            actions.append(Action(kind=ActionKind.use, product_id=need.product.id, amount=round(amount, 1),
                                  unit=need.product.base_unit.value))
    if not body.confirm or not actions:
        reply = (f"{found.name} uses {meals._and([f'{u.amount} of {u.name}' for u in uses])}." if uses else
                 f"Nothing in the stock is used for {found.name}.")
        return CookedRead(dish=found.name, uses=uses, done=False, reply=reply, command_id=None)
    planned = plan.cooked_today(session, found.name, now().date(), who.person.id if who.person else None)
    if planned is not None:
        actions.append(Action(kind=ActionKind.meal_done, product_id=planned.id))
    outcome = carry_out(session, f"we made {found.name}", None, actions, confirm=False, source="screen",
                        speaker_id=who.person.id if who.person else None)
    return CookedRead(dish=found.name, uses=uses, done=True, reply=outcome.reply, command_id=outcome.command.id)


def _plan_read(session: Session, row: MealPlan, with_check: bool = True) -> PlanRead:
    checked = plan.checked(session, row) if with_check and row.status == plan.PLANNED else None
    return PlanRead(id=row.id, day=row.day, meal=row.meal, dish=row.dish, servings=row.servings,
                    person_id=row.person_id, status=row.status, check=_read(checked) if checked else None)


@router.get("/plan", response_model=list[PlanRead])
def get_plan(start: Optional[date] = Query(None, alias="from", description="empty: today"),
             days: int = Query(7, ge=1, le=plan.MAX_DAYS), person: Optional[str] = _PERSON,
             session: Session = Depends(get_session)):
    """The plan, day by day, each meal checked against today's stock (no model)."""
    who = speaker(session, None, person) if person else None
    rows = plan.rows(session, start or now().date(), days, who.id if who else None)
    return [_plan_read(session, row) for row in rows]


@router.post("/plan", response_model=PlanMade, status_code=201)
def make_plan(body: MakePlan, session: Session = Depends(get_session), registry: ModelRegistry = Depends(get_registry)):
    """Plan meals ahead (one model call). Replaces what was planned for those days and meals."""
    at = now()
    start = body.start or at.date() + timedelta(days=1 if at.hour >= 20 else 0)
    try:
        planned = plan.make(session, registry, _who(session, body.person, body.servings), start, body.days,
                            list(dict.fromkeys(body.meals)))
    except meals.Unavailable as exc:
        raise _unavailable(exc) from exc
    buy = plan.shopping(session, planned, at.date())
    return PlanMade(meals=[_plan_read(session, p.row) for p in planned],
                    to_buy=[Missing(name=b.need.name, amount=b.need.amount_text(), must=b.need.ingredient.must,
                                    instead=None, note=b.note) for b in buy])


@router.patch("/plan/{meal_id}", response_model=PlanRead)
def change_plan(meal_id: int, body: ChangePlan, session: Session = Depends(get_session),
                registry: ModelRegistry = Depends(get_registry)):
    row = session.get(MealPlan, meal_id)
    if row is None:
        raise HTTPException(404, "No such planned meal")
    if body.dish:
        who = meals.eaters(session, None, row.servings)
        try:
            found = meals.dish(session, registry, body.dish, who)
        except meals.Unavailable as exc:
            raise _unavailable(exc) from exc
        row.dish, row.recipe_id = found.name, found.recipe_id
    if body.status:
        plan.mark(session, row, body.status)
    session.add(row)
    session.commit()
    session.refresh(row)
    return _plan_read(session, row)


@router.delete("/plan/{meal_id}", status_code=204)
def delete_plan(meal_id: int, session: Session = Depends(get_session)):
    row = session.get(MealPlan, meal_id)
    if row is None:
        raise HTTPException(404, "No such planned meal")
    session.delete(row)
    session.commit()
    return Response(status_code=204)


@router.post("/plan/shopping", response_model=Added)
def shop_for_plan(body: ShopFor, session: Session = Depends(get_session)):
    """Put what the planned meals need (and isn't at home) on the shopping list (undo: POST /voice/undo)."""
    today = now().date()
    rows = [r for r in plan.rows(session, body.start or today, body.days) if r.status == plan.PLANNED]
    planned = [plan.Planned(r, c) for r in rows if (c := plan.checked(session, r)) is not None]
    buy = plan.shopping(session, planned, today)
    if not buy:
        return Added(reply="The plan has everything it needs.", command_id=None)
    actions = [Action(kind=ActionKind.list_add, product_id=b.need.product.id if b.need.product else None,
                      name=b.need.ingredient.name,
                      note=", ".join(x for x in (meals.note_for_list(b.need, ""), b.note) if x) or None)
               for b in buy]
    outcome = carry_out(session, "shopping for the meal plan", None, actions, confirm=False, source="screen")
    return Added(reply=outcome.reply, command_id=outcome.command.id)
