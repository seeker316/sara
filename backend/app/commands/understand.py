"""What a command asks for: the words that were said in, actions SARA can carry out out.

The model sees what SARA knows (products in stock, other products, the shopping list) and
picks products by id, so "doodh" can become the Amul milk that is in the fridge. Carrying the
actions out is app.commands.act; nothing here changes the database.
"""

import json
from datetime import date
from enum import Enum
from typing import Optional

from pydantic import BaseModel, field_validator
from sqlmodel import Session, col, select

from app.ai.base import Provider
from app.ai.extract import ModelCall, prompt_template, run_structured
from app.ai.schema import CATEGORIES
from app.db.models import Product, ShoppingItem
from app.inventory.service import inventory_summary
from app.inventory.units import format_quantity

MAX_OTHER_PRODUCTS = 150  # known products not in stock that the model is shown, newest first


class ActionKind(str, Enum):
    add_stock = "add_stock"
    use = "use"
    left = "left"
    finished = "finished"
    list_add = "list_add"
    list_remove = "list_remove"
    ask_stock = "ask_stock"
    ask_list = "ask_list"
    ask_expiring = "ask_expiring"
    set_pack = "set_pack"
    undo = "undo"
    confirm = "confirm"
    cancel = "cancel"
    unclear = "unclear"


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

    @field_validator("category")
    @classmethod
    def _known_category(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip().lower()
        return value if value in CATEGORIES else None

    @field_validator("name", "brand", "unit", "pack_unit", "note")
    @classmethod
    def _clean(cls, value: Optional[str]) -> Optional[str]:
        value = " ".join((value or "").split())
        return value or None


class Understood(BaseModel):
    actions: list[Action] = []


def _nullable(json_type: str) -> dict:
    return {"type": [json_type, "null"]}


ACTIONS_SCHEMA: dict = {
    "type": "object",
    "properties": {"actions": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": [k.value for k in ActionKind]},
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
        },
        "required": ["kind", "product_id", "name", "brand", "amount", "unit", "fraction", "pack_size", "pack_unit",
                     "category", "note"],
        "additionalProperties": False,
    }}},
    "required": ["actions"],
    "additionalProperties": False,
}


def display_name(product: Product) -> str:
    return f"{product.brand} {product.name}" if product.brand else product.name


def _pack(product: Product) -> str:
    if product.package_size:
        return f", pack of {format_quantity(product.package_size, product.base_unit)}"
    return ", counted in pieces, size unknown" if product.base_unit.value == "pcs" else ""


def describe_household(session: Session) -> dict[str, str]:
    """The stock, other products and shopping list as short text lines for the prompt."""
    lines = inventory_summary(session)
    in_stock = {line.product.id for line in lines}
    stock = [f"{line.product.id}: {display_name(line.product)}, "
             f"{format_quantity(line.remaining, line.product.base_unit)} left{_pack(line.product)}" for line in lines]
    others = []
    for product in session.exec(select(Product).order_by(col(Product.id).desc())).all():
        if product.id in in_stock:
            continue
        others.append(f"{product.id}: {display_name(product)}, {product.base_unit.value}{_pack(product)}")
        if len(others) >= MAX_OTHER_PRODUCTS:
            break
    shopping = [entry.name + (f" ({entry.quantity_note})" if entry.quantity_note else "")
                for entry in session.exec(select(ShoppingItem).where(col(ShoppingItem.done_at).is_(None))
                                          .order_by(ShoppingItem.created_at)).all()]
    return {"stock": "\n".join(stock) or "(nothing)", "products": "\n".join(others) or "(none)",
            "shopping": "\n".join(shopping) or "(empty)"}


def build_command_prompt(text: str, english: Optional[str], household: dict[str, str],
                         today: Optional[date] = None, waiting: Optional[str] = None) -> str:
    """`waiting`: the question SARA asked and is waiting on ("Add 2 L of Milk? Say yes or no.")."""
    english_line = f'\nIn English: "{english}"' if english and english != text else ""
    waiting_line = (f'\nSARA just asked: "{waiting}" If what was said answers that, use confirm (yes) or '
                    "cancel (no); if it is a new request instead, ignore the question.\n" if waiting else "")
    return prompt_template("command.md").format(
        today=(today or date.today()).strftime("%A %d %B %Y"), text=text, english=english_line,
        waiting=waiting_line, categories=", ".join(CATEGORIES),
        schema=json.dumps(ACTIONS_SCHEMA, separators=(",", ":")), **household)


def understand(provider: Provider, session: Session, text: str, english: Optional[str] = None,
               waiting: Optional[str] = None) -> tuple[list[Action], ModelCall]:
    """The actions a command asks for (text only, no audio)."""
    prompt = build_command_prompt(text, english, describe_household(session), waiting=waiting)
    result, call = run_structured(provider, [], prompt, ACTIONS_SCHEMA, Understood)
    return result.actions, call
