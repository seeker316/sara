"""The meal plan: a few days of meals made in one model call, what the week needs from the shop,
what's planned for a day, and changing or skipping a meal.

A plan is MealPlan rows, one per day and meal, for everyone (person empty) or one person. A new
plan for the same days and meals replaces the old one; past days are kept for a month."""

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.db.models import MealPlan, Recipe, utcnow
from app.meals import (MEALS, Checked, Eaters, Need, Unavailable, _fitting, ask_model, check, dish_of, find_recipe,
                       key, keep, pantry)

log = logging.getLogger("sara.meals")

MAX_DAYS = 14
KEEP_DAYS = 30  # past days of the plan kept this long
PLANNED, COOKED, SKIPPED = "planned", "cooked", "skipped"


def day_words(day: date, today: date) -> str:
    if day == today:
        return "today"
    if day == today + timedelta(days=1):
        return "tomorrow"
    return f"{day:%a}"


def whose_day(day: date, today: date) -> str:
    """"today's", "tomorrow's", "Sat's"."""
    return f"{day_words(day, today)}'s"


def _whose(query, who: Eaters):
    return query.where(MealPlan.person_id == (who.person.id if who.person else None))


def rows(session: Session, start: date, days: int = 1, person_id: Optional[int] = None,
         meal: Optional[str] = None, everyone_too: bool = True) -> list[MealPlan]:
    """Planned (not skipped) meals from `start` for `days`: theirs and, with everyone_too, everyone's."""
    query = select(MealPlan).where(MealPlan.day >= start, MealPlan.day < start + timedelta(days=days),
                                   MealPlan.status != SKIPPED)
    if person_id is None:
        query = query.where(col(MealPlan.person_id).is_(None))
    elif everyone_too:
        query = query.where((MealPlan.person_id == person_id) | col(MealPlan.person_id).is_(None))
    else:
        query = query.where(MealPlan.person_id == person_id)
    if meal:
        query = query.where(MealPlan.meal == meal)
    found = session.exec(query).all()
    return sorted(found, key=lambda r: (r.day, MEALS.index(r.meal) if r.meal in MEALS else 9))


@dataclass
class Planned:
    row: MealPlan
    checked: Checked


def make(session: Session, registry, who: Eaters, start: date, days: int, meals: list[str]) -> list[Planned]:
    """Plan `meals` for `days` days from `start`, in one model call, and save it."""
    days = max(1, min(days, MAX_DAYS))
    stock = pantry(session, who.person.id if who.person else None)
    last = start + timedelta(days=days - 1)
    task = (f"Plan {' and '.join(meals)} for {days} days, {start:%A %d %B} to {last:%A %d %B} ({days * len(meals)} "
            f"dishes, one for each day and meal, day as YYYY-MM-DD and meal as {', '.join(meals)}). No dish "
            "twice, a good mix through the week, cooked from the stock below as much as possible, using what "
            "expires soonest first.")
    dishes, call = ask_model(session, registry, task, who, stock)
    wanted = {(start + timedelta(days=i), meal) for i in range(days) for meal in meals}
    chosen: dict[tuple[date, str], Planned] = {}
    leftovers = []
    for dish in _fitting(session, dishes.dishes, who):
        try:
            day = date.fromisoformat((dish.day or "")[:10])
        except ValueError:
            day = None
        slot = (day, (dish.meal or "").lower())
        if slot not in wanted or slot in chosen:
            leftovers.append(dish)
            continue
        chosen[slot] = dish
    for slot in sorted(wanted - set(chosen)):  # the model's days were off: fill the gaps in order
        if leftovers:
            chosen[slot] = leftovers.pop(0)
    if not chosen:
        raise Unavailable("I couldn't put a plan together just now. Ask me again?")
    session.execute(_whose(delete(MealPlan).where(col(MealPlan.day).in_([d for d, _ in wanted]),
                                               col(MealPlan.meal).in_(meals)), who))
    session.execute(delete(MealPlan).where(MealPlan.day < start - timedelta(days=KEEP_DAYS)))
    planned = []
    for (day, meal), dish in sorted(chosen.items()):
        recipe = keep(session, dish, who.servings, call.model_id)
        row = MealPlan(day=day, meal=meal, dish=dish.name, recipe_id=recipe.id, servings=who.servings,
                       person_id=who.person.id if who.person else None)
        session.add(row)
        planned.append(Planned(row, check(session, dish, stock, who.servings, recipe.id)))
    session.commit()
    for item in planned:
        session.refresh(item.row)
    return planned


def checked(session: Session, row: MealPlan) -> Optional[Checked]:
    """A planned meal checked against today's stock, from its kept recipe (no model)."""
    recipe = session.get(Recipe, row.recipe_id) if row.recipe_id else find_recipe(session, row.dish)
    if recipe is None:
        return None
    return check(session, dish_of(recipe, row.servings), pantry(session, row.person_id), row.servings, recipe.id)


@dataclass
class ToBuy:
    need: Need
    note: Optional[str]


def shopping(session: Session, planned: list[Planned], today: date) -> list[ToBuy]:
    """What the plan needs that isn't at home, added up over the days: a product needed by three
    dinners is bought once, for all three."""
    if not planned:
        return []
    stock = pantry(session, planned[0].row.person_id)
    known: dict[int, list] = {}  # product id -> [need, total, dishes]
    others: dict[str, list] = {}  # ingredient name -> [need, dishes]
    for item in planned:
        label = f"{whose_day(item.row.day, today)} {item.row.dish}"
        everything = item.checked.have + item.checked.short + item.checked.missing
        for need in everything:
            if need in item.checked.missing and need.swap:
                continue
            if need.product is not None:
                entry = known.setdefault(need.product.id, [need, 0.0, []])
                entry[1] += need.need or 0.0
                entry[2].append(label)
            elif need in item.checked.missing:
                entry = others.setdefault(key(need.ingredient.name), [need, []])
                entry[1].append(label)
    found = []
    for product_id, (need, total, labels) in known.items():
        left = stock[product_id].left if product_id in stock else 0.0
        if product_id in stock and (not total or left >= total):
            continue
        need.need = (total - left) if total else None
        found.append(ToBuy(need, _for(labels)))
    for need, labels in others.values():
        found.append(ToBuy(need, _for(labels)))
    return found


def _for(labels: list[str]) -> str:
    if len(labels) > 2:
        return f"for {labels[0]}, {labels[1]} and {len(labels) - 2} more"
    return f"for {' and '.join(labels)}"


def change(session: Session, who: Eaters, day: date, meal: str, dish_checked: Optional[Checked]) -> MealPlan:
    """Plan another dish for that day and meal, or (None) skip it. Saved straight away."""
    row = session.exec(_whose(select(MealPlan).where(MealPlan.day == day, MealPlan.meal == meal), who)).first()
    if dish_checked is None:
        if row is None:
            raise Unavailable("There's nothing planned then.")
        row.status = SKIPPED
    else:
        row = row or MealPlan(day=day, meal=meal, dish=dish_checked.name, servings=who.servings,
                              person_id=who.person.id if who.person else None)
        row.dish, row.recipe_id, row.status = dish_checked.name, dish_checked.recipe_id, PLANNED
        row.servings = dish_checked.servings
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def cooked_today(session: Session, dish_name: str, today: date, person_id: Optional[int]) -> Optional[MealPlan]:
    """Today's (or yesterday's) planned meal that this dish was, to mark it cooked."""
    for row in rows(session, today - timedelta(days=1), 2, person_id):
        if row.status == PLANNED and (key(row.dish) == key(dish_name) or key(dish_name) in key(row.dish)):
            return row
    return None


def mark(session: Session, row: MealPlan, status: str) -> None:
    row.status = status
    row.cooked_at = utcnow() if status == COOKED else None
    session.add(row)
