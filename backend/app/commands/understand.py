"""What a command asks for: the words that were said in, actions SARA can carry out out.

The model sees what SARA knows (people, products in stock and whose they are, other products,
the shopping list) and picks products by id, so "doodh" can become the Amul milk that is in the
fridge. Carrying the actions out is app.commands.act; nothing here changes the database.
"""

import json
from datetime import date, datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, field_validator
from sqlmodel import Session, col, select

from app.ai.base import Provider
from app.ai.extract import ModelCall, prompt_template, run_structured
from app.ai.schema import CATEGORIES
from app.db.models import Person, Product, ShoppingItem, StockLot
from app.inventory.service import inventory_summary, shopping_label, stock_by_owner
from app.inventory.units import format_quantity

MAX_OTHER_PRODUCTS = 60  # known products not in stock that the model is shown, most recently bought first


class ActionKind(str, Enum):
    add_stock = "add_stock"
    use = "use"
    left = "left"
    finished = "finished"
    remove_stock = "remove_stock"
    list_add = "list_add"
    list_remove = "list_remove"
    ask_stock = "ask_stock"
    ask_list = "ask_list"
    ask_expiring = "ask_expiring"
    set_pack = "set_pack"
    set_routine = "set_routine"
    set_personal = "set_personal"
    set_warning = "set_warning"
    add_person = "add_person"
    ask_low = "ask_low"
    set_voice = "set_voice"
    set_model = "set_model"
    plan_shopping = "plan_shopping"
    like = "like"
    set_diet = "set_diet"
    want_quality = "want_quality"
    set_budget = "set_budget"
    forget_pref = "forget_pref"
    ask_prefs = "ask_prefs"
    ask_why = "ask_why"
    note_fact = "note_fact"
    get_to_know = "get_to_know"
    set_app = "set_app"
    ask_people = "ask_people"
    clear_stock = "clear_stock"
    talk = "talk"
    weather = "weather"
    look_up = "look_up"
    cant_do = "cant_do"
    play_music = "play_music"
    control_music = "control_music"
    remind = "remind"
    ask_reminders = "ask_reminders"
    forget_reminder = "forget_reminder"
    my_day = "my_day"
    set_morning = "set_morning"
    snooze = "snooze"
    change_reminder = "change_reminder"
    meal_ideas = "meal_ideas"
    meal_check = "meal_check"
    recipe = "recipe"
    cooked = "cooked"
    plan_meals = "plan_meals"
    ask_meal_plan = "ask_meal_plan"
    change_meal = "change_meal"
    meal_done = "meal_done"  # SARA's own: a planned meal was cooked (after "we made rajma"); never the model's
    undo = "undo"
    confirm = "confirm"
    cancel = "cancel"
    unclear = "unclear"


OWN_KINDS = {ActionKind.meal_done}  # made by SARA herself, never offered to the model


class Action(BaseModel):
    kind: ActionKind
    product_id: Optional[int] = None
    name: Optional[str] = None
    brand: Optional[str] = None
    amount: Optional[float] = None
    unit: Optional[str] = None
    fraction: Optional[float] = None
    pack_size: Optional[float] = None  # how big one pack, bottle or piece is, when said
    pack_unit: Optional[str] = None
    category: Optional[str] = None
    note: Optional[str] = None
    person: Optional[str] = None  # whose it is or who it's for: a name, or "me" for the speaker
    period_days: Optional[float] = None  # set_routine: amount is used every this many days; set_warning: days
    personal: Optional[bool] = None  # set_personal: true = each person has their own, false = shared;
    # add_stock: true = just theirs ("for me" and yes, it is mine), false = for everyone
    use_for: Optional[str] = None  # set_model: commands, listening or photos
    liking: Optional[int] = None  # like: -2 hate, -1 don't like, 1 like, 2 love
    enabled: Optional[bool] = None  # set_app: true use it, false stop using it; set_diet, want_quality: false removes
    strict: Optional[bool] = None  # set_diet: an allergy (never risk it); remind: important (asked again)
    style: Optional[str] = None  # set_budget: cheapest, balanced or best
    better_than: Optional[str] = None  # like: what it is better than ("the old one", "Pepsodent")
    when: Optional[str] = None  # remind: local "2027-01-01T18:00" (or "18:00"); set_morning: "07:30"
    repeat: Optional[str] = None  # remind: none, daily, weekdays, weekly, monthly, yearly, or days "mon,thu"

    @field_validator("liking")
    @classmethod
    def _known_liking(cls, value: Optional[int]) -> Optional[int]:
        return value if value in (-2, -1, 1, 2) else None

    @field_validator("category")
    @classmethod
    def _known_category(cls, value: Optional[str]) -> Optional[str]:
        # one of CATEGORIES for a new product (act.py checks); for tastes also a kind of thing ("coffee")
        value = " ".join((value or "").lower().split())[:40]
        return value or None

    @field_validator("use_for")
    @classmethod
    def _known_use(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip().lower()
        return value if value in ("commands", "listening", "photos") else None

    @field_validator("style")
    @classmethod
    def _known_style(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip().lower()
        return value if value in ("cheapest", "balanced", "best") else None

    @field_validator("repeat")
    @classmethod
    def _known_repeat(cls, value: Optional[str]) -> Optional[str]:
        from app.planner.reminders import valid_repeat
        return valid_repeat(value)

    @field_validator("name", "brand", "unit", "pack_unit", "note", "person", "better_than", "when")
    @classmethod
    def _clean(cls, value: Optional[str]) -> Optional[str]:
        value = " ".join((value or "").split())
        return value or None


class Understood(BaseModel):
    actions: list[Action] = []
    language: Optional[str] = None  # what was said is in: "en", "hi" (also Hinglish), ...


def _nullable(json_type: str) -> dict:
    return {"type": [json_type, "null"]}


ACTIONS_SCHEMA: dict = {
    "type": "object",
    "properties": {"actions": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": [k.value for k in ActionKind if k not in OWN_KINDS]},
            "product_id": _nullable("integer"),
            "name": _nullable("string"),
            "brand": _nullable("string"),
            "amount": _nullable("number"),
            "unit": _nullable("string"),
            "fraction": _nullable("number"),
            "pack_size": _nullable("number"),
            "pack_unit": _nullable("string"),
            "category": _nullable("string"),
            "note": _nullable("string"),
            "person": _nullable("string"),
            "period_days": _nullable("number"),
            "personal": _nullable("boolean"),
            "use_for": _nullable("string"),
            "liking": _nullable("integer"),
            "enabled": _nullable("boolean"),
            "strict": _nullable("boolean"),
            "style": _nullable("string"),
            "better_than": _nullable("string"),
            "when": _nullable("string"),
            "repeat": _nullable("string"),
        },
        "required": ["kind", "product_id", "name", "brand", "amount", "unit", "fraction", "pack_size", "pack_unit",
                     "category", "note", "person", "period_days", "personal", "use_for", "liking", "enabled",
                     "strict", "style", "better_than", "when", "repeat"],
        "additionalProperties": False,
    }},
    "language": _nullable("string")},
    "required": ["actions", "language"],
    "additionalProperties": False,
}


def _brief(schema) -> str:
    """The schema as shown in the prompt, short: {"actions":[{"kind":string,"product_id":integer|null,...}],...}.
    The model gets the full one too, so what the text says already is left out: the required fields
    (every field, rule 10) and the action kinds (listed)."""
    kind = schema.get("type")
    if kind == "object":
        return "{" + ",".join(f'"{k}":{_brief(v)}' for k, v in schema["properties"].items()) + "}"
    if kind == "array":
        return f"[{_brief(schema['items'])}]"
    return "|".join(kind) if isinstance(kind, list) else str(kind)


PROMPT_SCHEMA = _brief(ACTIONS_SCHEMA)


def display_name(product: Product) -> str:
    return f"{product.brand} {product.name}" if product.brand else product.name


def _pack(product: Product) -> str:
    if product.package_size:
        return f", pack of {format_quantity(product.package_size, product.base_unit)}"
    return ", counted in pieces, size unknown" if product.base_unit.value == "pcs" else ""


def _owners(product: Product, per_owner: dict[Optional[int], float], names: dict[int, str]) -> str:
    parts = [f"{names.get(owner_id, 'no owner yet') if owner_id is not None else 'no owner yet'} "
             f"{format_quantity(amount, product.base_unit)}" for owner_id, amount in per_owner.items()]
    return f" (personal: {', '.join(parts)})" if parts else " (personal)"


def describe_household(session: Session) -> dict[str, str]:
    """The people, stock, other products and shopping list as short text lines for the prompt."""
    lines = inventory_summary(session)
    by_owner = stock_by_owner(session)
    names = {p.id: p.name for p in session.exec(select(Person).order_by(Person.name)).all()}
    in_stock = {line.product.id for line in lines}
    stock = [f"{line.product.id}: {display_name(line.product)}, "
             f"{format_quantity(line.remaining, line.product.base_unit)} left{_pack(line.product)}"
             + (_owners(line.product, by_owner.get(line.product.id, {}), names) if line.product.personal else "")
             for line in lines]
    others = []
    last_bought: dict[int, object] = {}
    for product_id, bought in session.exec(select(StockLot.product_id, StockLot.purchased_at)).all():
        last_bought[product_id] = max(last_bought.get(product_id, bought), bought)
    listed = {e.product_id for e in session.exec(select(ShoppingItem).where(col(ShoppingItem.done_at).is_(None))).all()}
    products = session.exec(select(Product).order_by(col(Product.id).desc())).all()
    # on the shopping list first, then the most recently bought, then the newest
    products = sorted(products, key=lambda p: (p.id not in listed, -(last_bought[p.id].timestamp()
                                                                     if p.id in last_bought else 0), -p.id))
    for product in products:
        if product.id in in_stock:
            continue
        others.append(f"{product.id}: {display_name(product)}, {product.base_unit.value}{_pack(product)}"
                      + (" (personal)" if product.personal else ""))
        if len(others) >= MAX_OTHER_PRODUCTS:
            break
    shopping = [shopping_label(entry, session.get(Person, entry.for_id) if entry.for_id is not None else None)
                for entry in session.exec(select(ShoppingItem).where(col(ShoppingItem.done_at).is_(None))
                                          .order_by(ShoppingItem.created_at)).all()]
    return {"stock": "\n".join(stock) or "(nothing)", "products": "\n".join(others) or "(none)",
            "shopping": "\n".join(shopping) or "(empty)", "people": ", ".join(names.values()) or "(nobody yet)"}


def _today(today: Optional[date | datetime]) -> str:
    """'Thursday 31 December 2026, 6:05 pm': the day and time, so "at 6" and "kal" can be worked out."""
    if today is not None and not isinstance(today, datetime):
        return today.strftime("%A %d %B %Y")
    from app.planner.reminders import now, time_words
    at = today or now()
    return f"{at:%A %d %B %Y}, {time_words(at)}"


def build_command_prompt(text: str, english: Optional[str], household: dict[str, str],
                         today: Optional[date | datetime] = None, waiting: Optional[str] = None,
                         speaker: Optional[str] = None, earlier: Optional[tuple[str, str]] = None,
                         switchable: str = "(none)", asked: Optional[str] = None,
                         recent: Optional[str] = None, music: bool = False) -> str:
    """`waiting`: the question SARA asked and is waiting on ("Add 2 L of Milk? Say yes or no.").
    `earlier`: a request that SARA had to ask back about, and its question ("bought soap",
    "Whose Dove Soap is it?"), so "Raj's" can finish it. `asked`: a product SARA just asked
    "How did you like it?" about. `recent`: the last few exchanges, for follow-ups ("aur kal?").
    `music`: the device that asked can play music, so the actions for that are offered too."""
    english_line = f'\nIn English: "{english}"' if english and english != text else ""
    waiting_line = (f'\nSARA just asked: "{waiting}" If what was said answers that, use confirm (yes) or '
                    "cancel (no); if it is a new request instead, ignore the question.\n" if waiting else "")
    if earlier and not waiting:
        waiting_line = (f'\nJust before, someone said "{earlier[0]}" and SARA asked back: "{earlier[1]}" If what '
                        "is said now answers that question, give the actions for that earlier request, completed "
                        "with this answer. If it is a new request instead, ignore the earlier one.\n")
    if asked and not waiting and not earlier:
        waiting_line = (f'\nSARA just asked: "How did you like the new {asked}?" If what is said now answers that, '
                        f"use like for {asked} (liking from how they found it, note: what they said about it, "
                        "short). If it is a new request instead, ignore the question.\n")
    return prompt_template("command.md").format(
        today=_today(today), text=text, english=english_line,
        waiting=waiting_line, recent=f"\nJust before (oldest first):\n{recent}\n" if recent else "",
        categories=", ".join(CATEGORIES), speaker=speaker or "not known", switchable=switchable,
        music=prompt_template("command_music.md") if music else "", no_music="" if music else ", music, volume",
        schema=PROMPT_SCHEMA, **household)


def understand(provider: Provider, session: Session, text: str, english: Optional[str] = None,
               waiting: Optional[str] = None, speaker: Optional[str] = None,
               earlier: Optional[tuple[str, str]] = None, switchable: str = "(none)",
               asked: Optional[str] = None, recent: Optional[str] = None,
               music: bool = False) -> tuple[Understood, ModelCall]:
    """The actions a command asks for, and its language (text only, no audio). `switchable`: the
    voices and models that can be chosen, as text for the prompt."""
    prompt = build_command_prompt(text, english, describe_household(session), waiting=waiting, speaker=speaker,
                                  earlier=earlier, switchable=switchable, asked=asked, recent=recent, music=music)
    result, call = run_structured(provider, [], prompt, ACTIONS_SCHEMA, Understood)
    return result, call
