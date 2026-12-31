"""Cooking from what's at home: dish ideas from the stock, checking a dish against it, recipes,
what cooking used, and the meal plan (app.meals.plan).

A model (the commands model) knows dishes and what they need; the code decides what is really at
home. An ingredient counts as there only when that product is in stock with enough left, after
converting units; the model's word never makes it so. Diet rules are checked again on its answer.
Each dish it gives is kept as a Recipe, so the same dish is checked, cooked and planned the same
way each time, without asking again.
"""

import json
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, field_validator
from sqlmodel import Session, col, select

from app import choices
from app import people as people_names
from app.ai.base import ProviderError
from app.ai.extract import ExtractionFailedError, ModelCall, prompt_template, run_structured
from app.ai.usage import note_call
from app.commands.understand import display_name
from app.context.builder import preference_lines
from app.db.models import DietRule, Person, Product, Recipe, StockLot
from app.ingest.catalog import find_product
from app.inventory.units import UnitError, format_quantity, normalize
from app.prefs.score import rule_text
from app.prefs.traits import NON_FOOD, from_name, rule_trait

log = logging.getLogger("sara.meals")

MEALS = ("breakfast", "lunch", "dinner", "snack")
IDEAS = 3  # dishes suggested at once
SHORT = 0.9  # less than this share of what's needed is "only got ..."
SOON_DAYS = 3  # stock expiring within this many days is pointed out to the model
TAP = {"water", "paani", "pani", "hot water", "warm water", "cold water", "boiling water", "ice water"}  # always there
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="meals")  # model calls with a time limit


class Unavailable(Exception):
    """No model to ask, or it failed: the message says so, for her to say."""


# ---------- the model's answer ----------

class Ingredient(BaseModel):
    name: str
    product_id: Optional[int] = None  # the stock product it is, as the model saw the list
    amount: Optional[float] = None  # in `unit`, for the dish's servings
    unit: Optional[str] = None  # g, ml or pcs
    must: bool = True  # false: the dish can be made without it (it won't be quite the same)
    instead: Optional[str] = None  # what can take its place ("milk" for cream)
    note: Optional[str] = None  # what changes without it ("less rich")

    @field_validator("name", "unit", "instead", "note")
    @classmethod
    def _clean(cls, value: Optional[str]) -> Optional[str]:
        value = " ".join((value or "").split())
        return value or None

    @field_validator("must", mode="before")
    @classmethod
    def _must(cls, value) -> bool:
        return True if value is None else bool(value)


class Dish(BaseModel):
    name: str
    day: Optional[str] = None  # a plan: "2027-01-04"
    meal: Optional[str] = None  # a plan: breakfast, lunch, dinner or snack
    minutes: Optional[int] = None
    why: Optional[str] = None
    ingredients: list[Ingredient] = []
    steps: list[str] = []

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        value = " ".join((value or "").split())
        if not value:
            raise ValueError("a dish needs a name")
        return value

    @field_validator("ingredients", mode="before")
    @classmethod
    def _named_only(cls, value):
        """Unnamed ones dropped, and water: it comes from the tap, never the shop."""
        return [i for i in (value or []) if not isinstance(i, dict)
                or ((i.get("name") or "").strip() and " ".join((i.get("name") or "").lower().split()) not in TAP)]


class Dishes(BaseModel):
    dishes: list[Dish] = []


def _nullable(json_type: str) -> dict:
    return {"type": [json_type, "null"]}


SCHEMA: dict = {
    "type": "object",
    "properties": {"dishes": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "name": {"type": "string"}, "day": _nullable("string"), "meal": _nullable("string"),
            "minutes": _nullable("integer"), "why": _nullable("string"),
            "ingredients": {"type": "array", "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "product_id": _nullable("integer"),
                               "amount": _nullable("number"), "unit": _nullable("string"), "must": {"type": "boolean"},
                               "instead": _nullable("string"), "note": _nullable("string")},
                "required": ["name", "product_id", "amount", "unit", "must", "instead", "note"],
                "additionalProperties": False}},
            "steps": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["name", "day", "meal", "minutes", "why", "ingredients", "steps"],
        "additionalProperties": False,
    }}},
    "required": ["dishes"],
    "additionalProperties": False,
}


# ---------- who eats, and what's at home for them ----------

@dataclass
class Eaters:
    person: Optional[Person]  # cooking for this one person; None = everyone at home
    ids: list[int]  # whose diet rules count
    servings: int
    words: str  # "you", "Raj", "everyone (3 people)"


def eaters(session: Session, person: Optional[Person], servings: Optional[float] = None,
           speaker_id: Optional[int] = None) -> Eaters:
    everyone = [p.id for p in session.exec(select(Person).order_by(Person.id)).all()]
    wanted = int(round(servings)) if servings and servings > 0 else None
    if person is not None:
        words = "you" if person.id == speaker_id else people_names.first_name(person)
        return Eaters(person, [person.id], min(wanted or 1, 20), words)
    count = wanted or max(len(everyone), 1)
    return Eaters(None, everyone, min(count, 20), f"everyone at home ({count} {'person' if count == 1 else 'people'})")


@dataclass
class Have:
    product: Product
    left: float  # base units
    expires_on: Optional[date] = None


def pantry(session: Session, person_id: Optional[int]) -> dict[int, Have]:
    """Food in stock to cook with: the shared stock, and `person_id`'s own (anyone else's personal
    stock is theirs). Product id -> what's left."""
    found: dict[int, Have] = {}
    rows = session.exec(select(StockLot, Product).join(Product, StockLot.product_id == Product.id)
                        .where(col(StockLot.finished_at).is_(None))).all()
    for lot, product in rows:
        if (product.category or "").lower() in NON_FOOD or lot.remaining <= 0:
            continue
        if product.personal and lot.owner_id is not None and lot.owner_id != person_id:
            continue
        have = found.setdefault(product.id, Have(product, 0.0))
        have.left += lot.remaining
        if lot.expires_on and (have.expires_on is None or lot.expires_on < have.expires_on):
            have.expires_on = lot.expires_on
    return found


def meal_of(said: Optional[str], at: Optional[datetime] = None) -> str:
    """The meal said ("dinner"), else the next one by the time of day."""
    words = set(re.findall(r"[a-z]+", (said or "").lower()))
    for meal in MEALS:
        if meal in words or f"{meal}s" in words:
            return meal
    if words & {"nashta", "naashta", "morning"}:
        return "breakfast"
    if words & {"raat", "night", "tonight", "supper"}:
        return "dinner"
    from app.planner.reminders import now
    hour = (at or now()).hour
    return "breakfast" if hour < 11 else "lunch" if hour < 15 else "snack" if hour < 18 else "dinner"


# ---------- kept recipes ----------

def key(name: str) -> str:
    """'Paneer Butter Masala!' -> 'paneer butter masala'"""
    return " ".join(re.findall(r"[a-z]+", (name or "").lower()))


def find_recipe(session: Session, name: str) -> Optional[Recipe]:
    return session.exec(select(Recipe).where(Recipe.key == key(name))).first() if key(name) else None


def keep(session: Session, dish: Dish, servings: int, model_id: Optional[str], said: Optional[str] = None) -> Recipe:
    """Keep (or update) a dish the model gave, under the name said for it ("rajma" for its "Rajma
    Chawal"). Committed: a yes/no that waits rolls back the changes, not this."""
    called = said if said and key(said) else dish.name
    recipe = find_recipe(session, called) or Recipe(key=key(called), name=dish.name, ingredients="[]")
    if dish.ingredients:
        recipe.ingredients = json.dumps([i.model_dump() for i in dish.ingredients])
        recipe.servings = max(servings, 1)
    if dish.steps:
        recipe.steps = json.dumps(dish.steps)
    recipe.minutes = dish.minutes or recipe.minutes
    recipe.model_id = model_id or recipe.model_id
    session.add(recipe)
    session.commit()
    session.refresh(recipe)
    return recipe


def dish_of(recipe: Recipe, servings: int) -> Dish:
    """A kept recipe as a dish for `servings`: the amounts scaled."""
    factor = servings / max(recipe.servings or 1, 1)
    parts = []
    for item in json.loads(recipe.ingredients or "[]"):
        ingredient = Ingredient.model_validate(item)
        if ingredient.amount is not None:
            ingredient.amount = _scaled(ingredient.amount * factor, ingredient.unit)
        parts.append(ingredient)
    return Dish(name=recipe.name, minutes=recipe.minutes, ingredients=parts,
                steps=json.loads(recipe.steps) if recipe.steps else [])


def _scaled(amount: float, unit: Optional[str]) -> float:
    if (unit or "").lower() in ("pcs", "pc", "piece", "pieces"):
        return max(0.5, math.ceil(amount * 2 - 1e-9) / 2)  # half an onion, not 0.37
    return round(amount, 1) if amount < 10 else float(round(amount))


# ---------- checking a dish against the stock ----------

@dataclass
class Need:
    ingredient: Ingredient
    product: Optional[Product] = None  # the product it is, when known (in stock now or bought before)
    need: Optional[float] = None  # in the product's base unit; None when it can't be compared
    left: float = 0.0  # at home, for whoever eats
    swap: Optional[str] = None  # what's at home to use instead

    @property
    def name(self) -> str:
        return display_name(self.product) if self.product else self.ingredient.name

    def amount_text(self) -> Optional[str]:
        if self.product is not None and self.need:
            return format_quantity(self.need, self.product.base_unit)
        if self.ingredient.amount:
            return f"{self.ingredient.amount:g} {self.ingredient.unit or ''}".strip()
        return None


@dataclass
class Checked:
    dish: Dish
    servings: int
    recipe_id: Optional[int] = None
    have: list[Need] = field(default_factory=list)
    short: list[Need] = field(default_factory=list)  # some at home, not enough
    missing: list[Need] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.dish.name

    @property
    def can(self) -> str:
        """yes (everything's there), make_do (it can be made, not quite the same) or no."""
        if not self.short and not self.missing:
            return "yes"
        return "no" if any(n.ingredient.must for n in self.missing) else "make_do"

    def to_buy(self) -> list[Need]:
        """What goes on the shopping list: what's missing (unless something at home does instead)
        and what there isn't enough of."""
        return [n for n in self.missing if not n.swap] + self.short


def _in_stock_named(session: Session, stock: dict[int, Have], name: Optional[str]) -> Optional[Have]:
    if not name:
        return None
    product = find_product(session, name, None)
    if product is not None and product.id in stock:
        return stock[product.id]
    said = set(re.findall(r"[a-z]+", name.lower()))
    for have in stock.values():
        if said and said <= set(re.findall(r"[a-z]+", display_name(have.product).lower())):
            return have
    return None


def _base(amount: Optional[float], unit: Optional[str], product: Product) -> Optional[float]:
    """An amount in the product's base unit, or None when the units can't be compared."""
    if amount is None or amount <= 0:
        return None
    unit = (unit or "").strip().lower()
    if unit in ("", "pack", "packs", "packet") and product.package_size:
        return amount * product.package_size
    try:
        value, base = normalize(amount, unit or product.base_unit.value)
    except UnitError:
        return None
    return value if base == product.base_unit else None


def check(session: Session, dish: Dish, stock: dict[int, Have], servings: int,
          recipe_id: Optional[int] = None) -> Checked:
    result = Checked(dish, servings, recipe_id)
    for ingredient in dish.ingredients:
        product = session.get(Product, ingredient.product_id) if ingredient.product_id is not None else None
        if product is None:
            product = find_product(session, ingredient.name, None)
        have = stock.get(product.id) if product is not None else None
        if have is None:
            have = _in_stock_named(session, stock, ingredient.name)
            product = have.product if have is not None else product
        need = Need(ingredient, product, _base(ingredient.amount, ingredient.unit, product) if product else None,
                    have.left if have else 0.0)
        if have is None:
            swap = _in_stock_named(session, stock, ingredient.instead)
            need.swap = display_name(swap.product) if swap else None
            result.missing.append(need)
        elif need.need is not None and have.left < need.need * SHORT:
            result.short.append(need)
        else:
            result.have.append(need)
    return result


def broken_rule(session: Session, dish: Dish, ids: list[int]) -> Optional[str]:
    """The diet rule of someone eating (or the home's) the dish breaks, as words, if any."""
    rules = session.exec(select(DietRule)).all()
    for rule in rules:
        if rule.person_id is not None and rule.person_id not in ids:
            continue
        try:
            trait, breaks = rule_trait(rule.rule)
        except KeyError:
            continue
        for text in [dish.name] + [i.name for i in dish.ingredients]:
            if from_name(text, None, trait) == breaks:
                whose = session.get(Person, rule.person_id) if rule.person_id is not None else None
                return f"{rule_text(rule)}{f' ({people_names.first_name(whose)})' if whose else ''}: {text}"
    return None


# ---------- asking the model ----------

def _stock_lines(stock: dict[int, Have], today: date) -> str:
    lines = []
    for have in sorted(stock.values(), key=lambda h: display_name(h.product).lower()):
        product = have.product
        line = f"{product.id}: {display_name(product)}, {format_quantity(have.left, product.base_unit)} left"
        if have.expires_on is not None:
            days = (have.expires_on - today).days
            line += (", expired" if days < 0 else ", expires today" if days == 0 else
                     f", expires in {days} days" if days <= SOON_DAYS else "")
        lines.append(line)
    return "\n".join(lines) or "(nothing)"


def ask_model(session: Session, registry, task: str, who: Eaters, stock: dict[int, Have], *,
              steps: bool = False, timeout: Optional[float] = None) -> tuple[Dishes, ModelCall]:
    """`timeout`: give up (Unavailable) after this many seconds, for answers that can't wait."""
    if registry is None:
        raise Unavailable("I can't think about food right now.")
    from app.planner.reminders import now, time_words
    at = now()
    tastes = preference_lines(session, who.person.id if who.person else None, max_chars=800)
    prompt = prompt_template("meal.md").format(
        task=task, servings=who.servings, eaters=who.words,
        steps=("the steps, short and in order, for what's at home (say what to use instead where something "
               "is missing)" if steps else "an empty list"),
        tastes="\n".join(tastes) or "(nothing known)", stock=_stock_lines(stock, at.date()),
        today=f"{at:%A %d %B %Y}, {time_words(at)}", schema=json.dumps(SCHEMA, separators=(",", ":")))
    try:
        provider = registry.provider(choices.chosen(session, choices.COMMAND_MODEL))
        if timeout is None:
            dishes, call = run_structured(provider, [], prompt, SCHEMA, Dishes)
        else:
            dishes, call = _pool.submit(run_structured, provider, [], prompt, SCHEMA, Dishes).result(timeout=timeout)
    except FutureTimeout as exc:
        log.warning("meals: no answer within %.0f s", timeout)
        raise Unavailable("That's taking too long; ask me again in a bit?") from exc
    except (ProviderError, ExtractionFailedError, KeyError) as exc:
        log.warning("meals: %s", exc)
        raise Unavailable("My kitchen brain isn't working just now. Ask me again in a bit?") from exc
    note_call(session, "meal", call)
    session.commit()
    log.info("meals model=%s dishes=%s latency_ms=%d", call.model_id, [d.name for d in dishes.dishes],
             call.latency_ms)
    return dishes, call


def _fitting(session: Session, dishes: list[Dish], who: Eaters) -> list[Dish]:
    kept = []
    for dish in dishes:
        broken = broken_rule(session, dish, who.ids)
        if broken:
            log.info("meals: %s left out (%s)", dish.name, broken)
            continue
        kept.append(dish)
    return kept


# ---------- what SARA does with it ----------

def ideas(session: Session, registry, who: Eaters, meal: str, wish: Optional[str] = None,
          count: int = IDEAS, timeout: Optional[float] = None) -> list[Checked]:
    """Dishes for `meal` from what's at home: the ones that can be made fully first."""
    stock = pantry(session, who.person.id if who.person else None)
    wished = f" They'd like: {wish}." if wish else ""
    task = (f"Suggest {count} different dishes for {meal} that can be made from the stock below, needing as "
            f"little else as possible. Prefer ones that use what expires soonest.{wished}")
    dishes, call = ask_model(session, registry, task, who, stock, timeout=timeout)
    found = []
    for dish in _fitting(session, dishes.dishes, who)[:count]:
        recipe = keep(session, dish, who.servings, call.model_id)
        found.append(check(session, dish, stock, who.servings, recipe.id))
    order = {"yes": 0, "make_do": 1, "no": 2}
    return sorted(found, key=lambda c: order[c.can])


def dish(session: Session, registry, name: str, who: Eaters, steps: bool = False) -> Checked:
    """One dish checked against the stock: the kept recipe, else the model's. `steps`: with steps."""
    stock = pantry(session, who.person.id if who.person else None)
    recipe = find_recipe(session, name)
    if recipe is not None and json.loads(recipe.ingredients or "[]") and (recipe.steps or not steps):
        return check(session, dish_of(recipe, who.servings), stock, who.servings, recipe.id)
    task = (f"Give the recipe for {name}, with its steps." if steps else
            f"They want to make {name}. Give that one dish and what it needs.")
    dishes, call = ask_model(session, registry, task, who, stock, steps=steps)
    if not dishes.dishes:
        raise Unavailable(f"I don't know how to make {name}.")
    found = dishes.dishes[0]
    broken = broken_rule(session, found, who.ids)
    if broken:
        raise Unavailable(f"{found.name} doesn't fit: {broken}.")
    recipe = keep(session, found, who.servings, call.model_id, said=name)
    return check(session, dish_of(recipe, who.servings), stock, who.servings, recipe.id)


# ---------- how she says it ----------

def _and(parts: list[str]) -> str:
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return parts[0] if parts else ""
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _lower(name: str) -> str:
    return name if any(c.isupper() for c in name[1:]) else name.lower()


def line(found: Checked) -> str:
    """One dish for the screen: 'Rajma Chawal (40 min): you've got everything.'"""
    head = found.name + (f" ({found.dish.minutes} min)" if found.dish.minutes else "")
    if found.can == "yes":
        return f"{head}: you've got everything."
    parts = []
    must = [_lower(n.name) for n in found.missing if n.ingredient.must]
    if must:
        parts.append(f"needs {_and(must)}")
    swaps = [f"{_lower(n.swap)} for {_lower(n.name)}" for n in found.missing if n.swap and not n.ingredient.must]
    if swaps:
        parts.append(f"use {_and(swaps)}")
    without = [_lower(n.name) for n in found.missing if not n.ingredient.must and not n.swap]
    if without:
        parts.append(f"can do without {_and(without)}")
    short = [_lower(n.name) for n in found.short]
    if short:
        parts.append(f"not enough {_and(short)}")
    return f"{head}: {'; '.join(parts)}."


def words(found: Checked) -> str:
    """What she says about one dish she checked."""
    if found.can == "yes":
        return f"You've got everything for {found.name}."
    out = []
    have = [_lower(n.name) for n in found.have][:4]
    if have:
        out.append(f"You've got the {_and(have)}.")
    must = [n for n in found.missing if n.ingredient.must]
    if found.can == "make_do":
        out.append(f"You can still make {found.name}, though it won't be quite the same.")
    for n in found.missing:
        if n.ingredient.must:
            continue
        what = f" ({n.ingredient.note})" if n.ingredient.note else ""
        if n.swap:
            out.append(f"No {_lower(n.name)}, but {_lower(n.swap)} will do{what}.")
    without = [n for n in found.missing if not n.ingredient.must and not n.swap]
    if without:
        out.append(f"It works without {_and([_lower(n.name) for n in without])}.")
    for n in found.short:
        out.append(f"You've only got {format_quantity(n.left, n.product.base_unit)} of {_lower(n.name)}; "
                   f"it needs {n.amount_text()}.")
    if must:
        out.append(f"For {found.name} you'll need {_and([_lower(n.name) for n in must])}.")
    return " ".join(out)


def note_for_list(need: Need, dish_name: str) -> Optional[str]:
    """The amount to write on the shopping list, when it's worth writing."""
    amount = need.amount_text()
    small = need.ingredient.unit in ("g", "ml") and (need.ingredient.amount or 0) < 50
    return None if small or not amount else amount


def recipe_text(found: Checked) -> str:
    """The recipe for the screen: what it needs (marked by what's at home), then the steps."""
    lines = [f"{found.name}, for {found.servings}" + (f", about {found.dish.minutes} min" if found.dish.minutes
                                                      else "") + ":"]
    marks = {id(n.ingredient): "✓" for n in found.have}
    marks.update({id(n.ingredient): "only some" for n in found.short})
    for n in found.missing:
        marks[id(n.ingredient)] = f"use {n.swap}" if n.swap else ("missing" if n.ingredient.must else "optional")
    for ingredient in found.dish.ingredients:
        amount = f"{ingredient.amount:g} {ingredient.unit or ''}".strip() if ingredient.amount else ""
        lines.append(f"- {ingredient.name}{f' {amount}' if amount else ''} ({marks.get(id(ingredient), '')})")
    lines += [f"{i}. {step}" for i, step in enumerate(found.dish.steps, 1)]
    return "\n".join(lines)
