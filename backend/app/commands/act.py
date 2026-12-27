"""Carrying out what a command asks for, confirming it first, and undoing the last change.

Every action either changes the stock or shopping list, answers a question, or asks back
("How much milk did you buy?") instead of guessing. Each action checks what it needs before it
writes anything, and writes without committing, so a whole command is saved or dropped as one.

With confirmation on (the default), a command that would change something is first run and
rolled back: the reply asks "Add 2 L of Milk? Say yes or no." and the command waits as
`pending`. "Yes" (spoken, typed, or a button) runs it for real; "no" drops it.

Each command that ran is logged as a VoiceCommand with the rows it created and the values it
replaced, so "undo" puts things back exactly. Undo is refused when that stock changed since.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Optional

from sqlalchemy import func
from sqlmodel import Session, SQLModel, col, select

from app.commands.understand import Action, ActionKind, display_name
from app.db.models import BaseUnit, Product, ShoppingItem, StockEvent, StockLot, VoiceCommand, as_utc, utcnow
from app.ingest.catalog import find_product
from app.inventory.service import (StockError, add_lot, expiring_lots, finish, inventory_summary,
                                   set_remaining, use_product)
from app.inventory.units import UnitError, format_quantity, normalize

PACK_WORDS = {"pack", "packs", "packet", "packets", "package", "packages", "bottle", "bottles", "box",
              "boxes", "can", "cans", "jar", "jars", "bag", "bags", "pouch", "pouches", "tube", "tubes"}
EXPIRING_DAYS = 5
LIST_IN_REPLY = 6  # names read out before "and N more"

DONE, PENDING, CANCELLED, EXPIRED = "done", "pending", "cancelled", "expired"
ASK_TO_CONFIRM = "Say yes or no."


@dataclass
class Done:
    """What happened (or, before confirming, would happen) for one action."""

    kind: str
    message: str  # what was done, or the answer, or what's missing
    changed: bool = False
    product_id: Optional[int] = None
    product: Optional[str] = None
    plan: Optional[str] = None  # for changes: what will be done, e.g. "add 2 L of Milk"


@dataclass
class Changes:
    """Rows created and values replaced by one command, for undo."""

    max_event_before: int = 0
    lots_created: list[int] = field(default_factory=list)
    events_created: list[int] = field(default_factory=list)
    products_created: list[int] = field(default_factory=list)
    shopping_created: list[int] = field(default_factory=list)
    lots_before: dict[str, dict] = field(default_factory=dict)
    shopping_before: dict[str, Optional[str]] = field(default_factory=dict)
    products_before: dict[str, dict] = field(default_factory=dict)
    events_before: dict[str, Optional[float]] = field(default_factory=dict)

    def remember_lots(self, session: Session, product: Product, finished_too: bool = False) -> None:
        lots = _all_lots(session, product) if finished_too else _active_lots(session, product)
        for lot in lots:
            self.lots_before.setdefault(str(lot.id), {
                "quantity": lot.quantity, "remaining": lot.remaining, "remaining_at": _iso(lot.remaining_at),
                "opened_at": _iso(lot.opened_at), "finished_at": _iso(lot.finished_at)})

    def remember_product(self, product: Product) -> None:
        self.products_before.setdefault(str(product.id), {
            "base_unit": product.base_unit.value, "package_size": product.package_size})

    def remember_shopping(self, session: Session, product: Product) -> int:
        """Remember the product's open shopping-list entries; returns how many there are."""
        entries = session.exec(select(ShoppingItem).where(
            ShoppingItem.product_id == product.id, col(ShoppingItem.done_at).is_(None))).all()
        for entry in entries:
            self.shopping_before.setdefault(str(entry.id), None)
        return len(entries)

    def to_json(self) -> str:
        return json.dumps(self.__dict__)


class NeedMore(Exception):
    """Not enough was said to act; the message asks for what's missing. Raised before any write."""


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _time(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value) if value else None


def _active_lots(session: Session, product: Product) -> list[StockLot]:
    return list(session.exec(
        select(StockLot)
        .where(StockLot.product_id == product.id, col(StockLot.finished_at).is_(None))
        .order_by(col(StockLot.expires_on).is_(None), StockLot.expires_on, StockLot.purchased_at, StockLot.id)
    ).all())


def _all_lots(session: Session, product: Product) -> list[StockLot]:
    return list(session.exec(select(StockLot).where(StockLot.product_id == product.id)).all())


def _current_lot(session: Session, product: Product) -> Optional[StockLot]:
    """The pack in use: the one already opened (or partly used), else the one that goes first."""
    lots = _active_lots(session, product)
    opened = [lot for lot in lots if lot.opened_at is not None or lot.remaining < lot.quantity]
    return (opened or lots or [None])[0]


def _left(session: Session, product: Product) -> float:
    return sum(lot.remaining for lot in _active_lots(session, product))


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _and(parts: list[str]) -> str:
    """'a', 'a and b', 'a, b and c'; parts that have an 'and' of their own are kept apart with ';'."""
    if len(parts) == 1:
        return parts[0]
    if any(" and " in part for part in parts):
        return "; ".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


# ---------- finding the product that was meant ----------

def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if len(w) >= 2}


def _close(a: str, b: str) -> bool:
    if a == b or (min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a))):
        return True  # "egg" / "eggs"
    return SequenceMatcher(None, a, b).ratio() >= 0.8


def _score(said: set[str], product: Product) -> float:
    words = _words(display_name(product))
    if not said or not words:
        return 0.0
    return sum(any(_close(s, w) for w in words) for s in said) / len(said)


def resolve(session: Session, action: Action, in_stock_only: bool = False) -> Optional[Product]:
    """The product meant: the model's pick, then the catalog by name, then the closest name."""
    if action.product_id is not None:
        product = session.get(Product, action.product_id)
        if product is not None:
            return product
    if not action.name:
        return None
    product = find_product(session, action.name, action.brand)
    if product is not None:
        return product
    said = _words(f"{action.brand or ''} {action.name}")
    candidates = session.exec(select(Product)).all()
    if in_stock_only:
        candidates = [p for p in candidates if _active_lots(session, p)]
    scored = sorted(((_score(said, p), p) for p in candidates), key=lambda x: x[0], reverse=True)
    if not scored or scored[0][0] < 0.99:
        return None  # every word said must match, or it's a different product
    if len(scored) > 1 and scored[1][0] >= scored[0][0]:
        stocked = [p for s, p in scored if s >= scored[0][0] and _active_lots(session, p)]
        return stocked[0] if len(stocked) == 1 else None
    return scored[0][1]


def _said(action: Action) -> str:
    return " ".join(x for x in (action.brand, action.name) if x) or "that"


# ---------- amounts ----------

def _base_amount(product: Product, amount: Optional[float], unit: Optional[str], what: str) -> float:
    """An amount as said, in the product's base unit. Packs use the product's pack size."""
    unit_key = (unit or "").strip().lower()
    if amount is None:
        raise NeedMore(f"How much {what}?")
    if amount <= 0:
        raise NeedMore(f"How much {what}? The amount must be more than zero.")
    if unit_key in PACK_WORDS or not unit_key:
        if product.package_size:
            return amount * product.package_size
        if product.base_unit == BaseUnit.pcs:
            return amount
        raise NeedMore(f"How big is a pack of {display_name(product)}? Say it in "
                       f"{'grams or kg' if product.base_unit == BaseUnit.g else 'ml or litres'}.")
    try:
        value, base = normalize(amount, unit_key)
    except UnitError as exc:
        raise NeedMore(str(exc)) from exc
    if base != product.base_unit:
        name = display_name(product)
        if product.base_unit == BaseUnit.pcs and not product.package_size:
            raise NeedMore(f"{name} is counted in pieces. How big is one? Say, for example, "
                           f"\"one bottle of {name} is 1 litre\".")
        raise NeedMore(f"{name} is measured in {product.base_unit.value}, not {unit}.")
    return value


def _pack_size(action: Action) -> Optional[tuple[float, BaseUnit]]:
    """The size of one pack, bottle or piece, when it was said ("1 bottle contains 2 litres")."""
    if action.pack_size is None or not action.pack_unit:
        return None
    if action.pack_size <= 0:
        raise NeedMore("The size of one pack must be more than zero.")
    try:
        return normalize(action.pack_size, action.pack_unit)
    except UnitError as exc:
        raise NeedMore(str(exc)) from exc


def _new_amount(action: Action, pack: Optional[tuple[float, BaseUnit]]) -> tuple[float, BaseUnit]:
    """Amount and base unit for a product SARA doesn't know yet. Packs of unknown size count as pieces."""
    unit_key = (action.unit or "").strip().lower()
    count = action.amount
    if count is None and pack is not None and (not unit_key or unit_key in PACK_WORDS):
        count = 1.0  # "a 2 litre bottle of water"
    if count is None:
        raise NeedMore(f"How much {_said(action)} did you buy?")
    if count <= 0:
        raise NeedMore(f"How much {_said(action)} did you buy? The amount must be more than zero.")
    if not unit_key or unit_key in PACK_WORDS:
        return (count * pack[0], pack[1]) if pack else (count, BaseUnit.pcs)
    try:
        return normalize(count, unit_key)
    except UnitError as exc:
        raise NeedMore(str(exc)) from exc


def _measure(session: Session, product: Product, size: float, base: BaseUnit, changes: Changes) -> bool:
    """Give a product counted in pieces a size: "one bottle of milk is 1 litre". Its stock (and its
    history) is converted, 2 pcs -> 2 L. Returns whether it was converted."""
    if product.base_unit != BaseUnit.pcs or base == BaseUnit.pcs:
        if product.base_unit != base:
            raise NeedMore(f"{display_name(product)} is measured in {product.base_unit.value}; "
                           f"one can't be {base.value}.")
        changes.remember_product(product)
        product.package_size = size
        session.add(product)
        return False
    if _in_use(session, product.id, ignore={"stocklot", "shoppingitem", "productalias", "draftitem"}):
        raise NeedMore(f"{display_name(product)} has purchases or prices in pieces; change its size on "
                       "the product page instead.")
    changes.remember_product(product)
    changes.remember_lots(session, product, finished_too=True)
    lots = _all_lots(session, product)
    for event in session.exec(select(StockEvent).where(col(StockEvent.lot_id).in_([lot.id for lot in lots]))):
        changes.events_before.setdefault(str(event.id), event.amount)
        if event.amount is not None:
            event.amount *= size
            session.add(event)
    for lot in lots:
        lot.quantity *= size
        lot.remaining *= size
        session.add(lot)
    product.base_unit, product.package_size = base, size
    session.add(product)
    session.flush()
    return True


# ---------- the actions (each checks first, then writes without committing) ----------

def _add_stock(session: Session, action: Action, changes: Changes) -> Done:
    if not action.name and action.product_id is None:
        raise NeedMore("What did you buy?")
    product = resolve(session, action)
    created = product is None
    pack = _pack_size(action)
    if created:
        quantity, base = _new_amount(action, pack)
        product = Product(name=_cap(action.name), brand=action.brand, category=action.category, base_unit=base,
                          package_size=pack[0] if pack and pack[1] == base else None)
        session.add(product)
        session.flush()
        changes.products_created.append(product.id)
    elif pack is not None and not product.package_size:
        # "2 bottles of milk, 1 litre each": the size is new; check the amount, then give it the size
        quantity, base = _new_amount(action, pack)
        if base != pack[1]:
            raise NeedMore(f"How much {display_name(product)} did you buy?")
        _measure(session, product, pack[0], pack[1], changes)
    else:
        if action.amount is None and not product.package_size and product.base_unit != BaseUnit.pcs:
            raise NeedMore(f"How much {display_name(product)} did you buy?")
        amount = 1.0 if action.amount is None else action.amount
        quantity = _base_amount(product, amount, action.unit, f"{display_name(product)} did you buy")
    on_list = changes.remember_shopping(session, product)  # buying it ticks these off
    lot = add_lot(session, product, quantity, product.base_unit.value, note="voice", commit=False)
    changes.lots_created.append(lot.id)
    what = f"{format_quantity(quantity, product.base_unit)} of {display_name(product)}"
    new = " (new product)" if created else ""
    message = f"Added {what}{new}." + (" Ticked it off the shopping list." if on_list else "")
    return Done(action.kind.value, message, True, product.id, display_name(product), plan=f"add {what}{new}")


def _use(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action, in_stock_only=True)
    if product is None or not _active_lots(session, product):
        return Done(action.kind.value, f"I couldn't find {_said(action)} in stock.")
    quantity = _base_amount(product, action.amount, action.unit, f"{display_name(product)} was used")
    changes.remember_lots(session, product)
    result = use_product(session, product, quantity, product.base_unit.value, note="voice", commit=False)
    left = _left(session, product)
    what = f"{format_quantity(result.used, product.base_unit)} of {display_name(product)}"
    message, plan = f"Used {what}", f"use {what}"
    if left > 0:
        message += f"; {format_quantity(left, product.base_unit)} left."
    else:
        listed, plan_listed = _put_on_list(session, product, changes)
        message += "; none left." + listed
        plan += plan_listed
    return Done(action.kind.value, message, True, product.id, display_name(product), plan=plan)


def _set_left(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action, in_stock_only=True)
    lot = _current_lot(session, product) if product else None
    if lot is None:
        return Done(action.kind.value, f"I couldn't find {_said(action)} in stock.")
    if action.fraction is not None:
        fraction, quantity = max(0.0, min(action.fraction, 1.0)), None
    elif action.amount is not None:
        fraction = None
        quantity = _base_amount(product, action.amount, action.unit, f"{display_name(product)} is left")
    else:
        raise NeedMore(f"How much {display_name(product)} is left?")
    changes.remember_lots(session, product)
    if fraction is not None:
        set_remaining(session, lot, product, fraction=fraction, note="voice", commit=False)
    else:
        set_remaining(session, lot, product, amount=quantity, unit=product.base_unit.value, note="voice",
                      commit=False)
    left = _left(session, product)
    name = display_name(product)
    if left <= 0:
        listed, plan_listed = _put_on_list(session, product, changes)
        return Done(action.kind.value, f"Marked {name} as finished." + listed, True, product.id, name,
                    plan=f"mark {name} as finished" + plan_listed)
    amount = format_quantity(left, product.base_unit)
    return Done(action.kind.value, f"Noted: {amount} of {name} left.", True, product.id, name,
                plan=f"note that {amount} of {name} is left")


def _finished(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action, in_stock_only=True)
    lot = _current_lot(session, product) if product else None
    if lot is None:
        if product is None:
            if not action.name:
                return Done(action.kind.value, "What has run out?")
            name = _cap(_said(action))
            if _find_entry(session, action, None) is not None:
                return Done(action.kind.value, f"{name} isn't in stock. It's on the shopping list.")
            entry = ShoppingItem(name=name, source="finished")
            session.add(entry)
            session.flush()
            changes.shopping_created.append(entry.id)
            return Done(action.kind.value, f"{name} isn't in stock. Added it to the shopping list.", True,
                        None, name, plan=f"put {name} on the shopping list")
        name = display_name(product)
        listed, plan_listed = _put_on_list(session, product, changes)
        changed = bool(plan_listed)
        return Done(action.kind.value, f"{name} isn't in stock." + listed, changed, product.id, name,
                    plan=f"put {name} on the shopping list (it isn't in stock)" if changed else None)
    changes.remember_lots(session, product)
    finish(session, lot, note="voice", commit=False)
    left = _left(session, product)
    name = display_name(product)
    if left > 0:
        amount = format_quantity(left, product.base_unit)
        return Done(action.kind.value, f"Marked one {name} as finished; {amount} still in stock.", True,
                    product.id, name, plan=f"mark one {name} as finished ({amount} stays in stock)")
    listed, plan_listed = _put_on_list(session, product, changes)
    return Done(action.kind.value, f"Marked {name} as finished." + listed, True, product.id, name,
                plan=f"mark {name} as finished" + plan_listed)


def _put_on_list(session: Session, product: Product, changes: Changes) -> tuple[str, str]:
    """Something ran out: put it on the shopping list (once). Returns the message and plan parts."""
    if session.exec(select(ShoppingItem).where(ShoppingItem.product_id == product.id,
                                               col(ShoppingItem.done_at).is_(None))).first():
        return " It's on the shopping list.", ""
    entry = ShoppingItem(product_id=product.id, name=display_name(product), source="finished")
    session.add(entry)
    session.flush()
    changes.shopping_created.append(entry.id)
    return " Added it to the shopping list.", " and put it on the shopping list"


def _open_entries(session: Session) -> list[ShoppingItem]:
    return list(session.exec(select(ShoppingItem).where(col(ShoppingItem.done_at).is_(None))
                             .order_by(ShoppingItem.created_at)).all())


def _find_entry(session: Session, action: Action, product: Optional[Product]) -> Optional[ShoppingItem]:
    entries = _open_entries(session)
    if product is not None:
        for entry in entries:
            if entry.product_id == product.id:
                return entry
    said = _words(_said(action))
    hits = [e for e in entries if said and sum(any(_close(s, w) for w in _words(e.name)) for s in said) == len(said)]
    return hits[0] if len(hits) == 1 else None


def _list_add(session: Session, action: Action, changes: Changes) -> Done:
    if not action.name and action.product_id is None:
        raise NeedMore("What should I add to the shopping list?")
    product = resolve(session, action)
    existing = _find_entry(session, action, product)
    name = display_name(product) if product else _cap(_said(action))
    if existing is not None:
        return Done(action.kind.value, f"{existing.name} is already on the shopping list.",
                    product_id=product.id if product else None, product=name)
    note = action.note
    if note is None and action.amount is not None:
        note = f"{action.amount:g} {action.unit or ''}".strip()
    entry = ShoppingItem(product_id=product.id if product else None, name=name, quantity_note=note, source="voice")
    session.add(entry)
    session.flush()
    changes.shopping_created.append(entry.id)
    detail = f" ({note})" if note else ""
    return Done(action.kind.value, f"Added {name} to the shopping list.", True,
                product.id if product else None, name, plan=f"add {name}{detail} to the shopping list")


def _list_remove(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action)
    entry = _find_entry(session, action, product)
    if entry is None:
        return Done(action.kind.value, f"{_cap(_said(action))} isn't on the shopping list.")
    changes.shopping_before.setdefault(str(entry.id), None)
    entry.done_at = utcnow()
    session.add(entry)
    session.flush()
    return Done(action.kind.value, f"Took {entry.name} off the shopping list.", True, entry.product_id, entry.name,
                plan=f"take {entry.name} off the shopping list")


def _names(items: list[str]) -> str:
    shown = ", ".join(items[:LIST_IN_REPLY])
    return shown + (f" and {len(items) - LIST_IN_REPLY} more" if len(items) > LIST_IN_REPLY else "")


def _day(value: date) -> str:
    today = date.today()
    if value < today:
        return "expired"
    if value == today:
        return "today"
    if (value - today).days == 1:
        return "tomorrow"
    return value.strftime("%-d %b")


def _ask_stock(session: Session, action: Action, changes: Changes) -> Done:
    if action.name or action.product_id is not None:
        product = resolve(session, action, in_stock_only=True)
        if product is None or not _active_lots(session, product):
            return Done(action.kind.value, f"No {_said(action)} in stock.")
        lots = _active_lots(session, product)
        expiry = min((lot.expires_on for lot in lots if lot.expires_on), default=None)
        message = f"{format_quantity(_left(session, product), product.base_unit)} of {display_name(product)} left"
        message += f", expires {_day(expiry)}." if expiry else "."
        return Done(action.kind.value, message, product_id=product.id, product=display_name(product))
    lines = inventory_summary(session)
    if not lines:
        return Done(action.kind.value, "Nothing is in stock yet.")
    return Done(action.kind.value, "In stock: " + _names(
        [f"{display_name(line.product)} {format_quantity(line.remaining, line.product.base_unit)}"
         for line in lines]) + ".")


def _ask_list(session: Session, action: Action, changes: Changes) -> Done:
    entries = _open_entries(session)
    if not entries:
        return Done(action.kind.value, "The shopping list is empty.")
    return Done(action.kind.value, "Shopping list: " + _names(
        [e.name + (f" ({e.quantity_note})" if e.quantity_note else "") for e in entries]) + ".")


def _ask_expiring(session: Session, action: Action, changes: Changes) -> Done:
    soon = expiring_lots(session, EXPIRING_DAYS)
    if not soon:
        return Done(action.kind.value, f"Nothing expires in the next {EXPIRING_DAYS} days.")
    seen, items = set(), []
    for lot, product in soon:
        if product.id not in seen:
            seen.add(product.id)
            items.append(f"{display_name(product)} ({_day(lot.expires_on)})")
    return Done(action.kind.value, "Expiring soon: " + _names(items) + ".")


def _set_pack(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action)
    if product is None:
        return Done(action.kind.value, f"I don't know {_said(action)} yet.")
    name = display_name(product)
    pack = _pack_size(action)
    if pack is None:
        raise NeedMore(f"How big is one {name}? Say, for example, \"one bottle of {name} is 1 litre\".")
    size = format_quantity(*pack)
    converted = _measure(session, product, pack[0], pack[1], changes)
    left = _left(session, product)
    message = f"Noted: one {name} is {size}."
    plan = f"note that one {name} is {size}"
    if converted:
        message += f" {name} is now measured in {pack[1].value}"
        message += f"; {format_quantity(left, pack[1])} in stock." if left else "."
        plan += f" and measure it in {pack[1].value}" + (f" ({format_quantity(left, pack[1])} in stock)" if left else "")
    return Done(action.kind.value, message, True, product.id, name, plan=plan)


def _nothing_waiting(session: Session, action: Action, changes: Changes) -> Done:
    return Done(action.kind.value, "There's nothing waiting for a yes or no.")


_HANDLERS = {
    ActionKind.add_stock: _add_stock, ActionKind.use: _use, ActionKind.left: _set_left,
    ActionKind.finished: _finished, ActionKind.list_add: _list_add, ActionKind.list_remove: _list_remove,
    ActionKind.ask_stock: _ask_stock, ActionKind.ask_list: _ask_list, ActionKind.ask_expiring: _ask_expiring,
    ActionKind.set_pack: _set_pack, ActionKind.confirm: _nothing_waiting, ActionKind.cancel: _nothing_waiting,
}


_QUESTIONS = {ActionKind.ask_stock, ActionKind.ask_list, ActionKind.ask_expiring}


def _run(session: Session, actions: list[Action], changes: Changes,
         questions_first: bool = False) -> list[tuple[Action, Done]]:
    """Run the actions without committing. Undo goes first (it commits on its own); with
    questions_first, questions are answered before any change is tried, so a preview's answers
    describe what is really saved."""
    def order(action: Action) -> int:
        if action.kind == ActionKind.undo:
            return 0
        return 1 if questions_first and action.kind in _QUESTIONS else 2

    results = []
    for action in sorted(actions, key=order):
        if action.kind == ActionKind.undo:
            results.append((action, Done(action.kind.value, undo_last(session))))
            continue
        handler = _HANDLERS.get(action.kind)
        if handler is None:
            continue
        try:
            results.append((action, handler(session, action, changes)))
        except NeedMore as exc:  # raised before writing anything
            results.append((action, Done(action.kind.value, str(exc))))
        except (StockError, UnitError) as exc:
            results.append((action, Done(action.kind.value, f"Couldn't do that: {exc}")))
    return results


def _finish_changes(session: Session, changes: Changes) -> None:
    touched = {int(k) for k in changes.lots_before} | set(changes.lots_created)
    if touched:
        changes.events_created = list(session.exec(select(StockEvent.id).where(
            StockEvent.id > changes.max_event_before, col(StockEvent.lot_id).in_(touched))).all())


def _question(done: list[Done]) -> str:
    plans = [d.plan for d in done if d.changed and d.plan]
    return f"{_cap(_and(plans))}? {ASK_TO_CONFIRM}"


@dataclass
class Outcome:
    reply: str
    done: list[Done]
    command: VoiceCommand

    @property
    def pending(self) -> bool:
        return self.command.status == PENDING


def carry_out(session: Session, text: str, english: Optional[str], actions: list[Action], *,
              confirm: bool = True, source: str = "voice", model_id: Optional[str] = None,
              latency_ms: Optional[int] = None) -> Outcome:
    """Do what was asked, or (confirm=True) check it and ask before changing anything. Logged."""
    changes = Changes(max_event_before=session.exec(select(func.max(StockEvent.id))).one() or 0)
    results = _run(session, actions, changes, questions_first=confirm)
    done = [d for _, d in results]
    if not done:
        done.append(Done(ActionKind.unclear.value, "Sorry, I can't do that yet." if text else ""))
    changing = [a for a, d in results if d.changed]
    command = VoiceCommand(source=source, text=text, english=english, model_id=model_id, latency_ms=latency_ms,
                           actions=json.dumps([a.model_dump(mode="json") for a in actions]))
    if confirm and changing:
        session.rollback()  # nothing is saved until "yes"
        answers = [d.message for d in done if not d.changed and d.message]
        command.status = PENDING
        command.pending_actions = json.dumps([a.model_dump(mode="json") for a in changing])
        command.reply = " ".join(answers + [_question(done)])
        done = [Done(d.kind, d.plan, d.changed, d.product_id, d.product, d.plan) if d.changed else d for d in done]
    else:
        if not changing:
            session.rollback()  # nothing to keep (and nothing half-done from an action that asked back)
        _finish_changes(session, changes)
        command.status = DONE
        command.reply = " ".join(d.message for d in done if d.message)
        command.changed = bool(changing)
        command.changes = changes.to_json()
    session.add(command)
    session.commit()
    session.refresh(command)
    return Outcome(reply=command.reply, done=done, command=command)


# ---------- yes / no ----------

_YES = {"yes", "yeah", "yep", "yup", "ya", "haan", "han", "haa", "haanji", "hanji", "ha", "ok", "okay", "okey",
        "theek", "thik", "sahi", "correct", "right", "confirm", "confirmed", "sure", "bilkul", "done"}
_NO = {"no", "nope", "nah", "nahi", "nahin", "nai", "na", "mat", "cancel", "galat", "wrong", "undo",
       "stop", "chhodo", "rehne", "rahne"}
_FILLER = {"please", "it", "that", "ji", "bhai", "sara", "hai", "kar", "karo", "kardo", "do", "de", "dena",
           "go", "ahead", "add", "ho", "is", "the", "thank", "thanks", "you"}


def yes_or_no(text: str) -> Optional[bool]:
    """A short yes or no ("haan", "theek hai", "no, cancel"), recognised without a model. None if unsure."""
    words = re.findall(r"[a-z]+", text.lower())
    if not words or len(words) > 5:
        return None
    if any(w in _NO for w in words):
        return False
    if any(w in _YES for w in words) and all(w in _YES or w in _FILLER for w in words):
        return True
    return None


def pending_command(session: Session, max_age_seconds: float) -> Optional[VoiceCommand]:
    """The command waiting for a yes or no, if any. Older ones expire."""
    waiting = session.exec(select(VoiceCommand).where(VoiceCommand.status == PENDING)
                           .order_by(col(VoiceCommand.id).desc())).all()
    newest, cutoff = None, utcnow() - timedelta(seconds=max_age_seconds)
    for command in waiting:
        if newest is None and as_utc(command.created_at) >= cutoff:
            newest = command
        else:
            command.status = EXPIRED
            session.add(command)
    session.commit()
    return newest


def confirm_command(session: Session, command: VoiceCommand) -> Outcome:
    """Yes: run the waiting command for real (it is checked again, as things may have changed)."""
    actions = [Action.model_validate(a) for a in json.loads(command.pending_actions or "[]")]
    changes = Changes(max_event_before=session.exec(select(func.max(StockEvent.id))).one() or 0)
    done = [d for _, d in _run(session, actions, changes)]
    _finish_changes(session, changes)
    command.status = DONE
    command.changed = any(d.changed for d in done)
    command.changes = changes.to_json()
    command.reply = " ".join(d.message for d in done if d.message) or "Done."
    session.add(command)
    session.commit()
    session.refresh(command)
    return Outcome(reply=command.reply, done=done, command=command)


def cancel_command(session: Session, command: VoiceCommand, status: str = CANCELLED) -> Outcome:
    """No (or replaced by a new command): drop the waiting command. Nothing was changed."""
    command.status = status
    session.add(command)
    session.commit()
    session.refresh(command)
    reply = "Cancelled, nothing changed."
    return Outcome(reply=reply, done=[Done(ActionKind.cancel.value, reply)], command=command)


# ---------- undo ----------

def _in_use(session: Session, product_id: int, ignore: frozenset[str] | set[str] = frozenset()) -> bool:
    """Whether any row in any table (except `ignore`) points at this product."""
    for table in SQLModel.metadata.sorted_tables:
        if table.name in ignore:
            continue
        for fk in table.foreign_keys:
            if fk.column.table.name == "product" and session.exec(
                    select(func.count()).select_from(table).where(fk.parent == product_id)).one():
                return True
    return False


def undo_last(session: Session) -> str:
    """Put back what the last command changed. Refused when that stock changed since."""
    command = session.exec(select(VoiceCommand).where(VoiceCommand.changed == True,  # noqa: E712
                                                      VoiceCommand.status == DONE,
                                                      col(VoiceCommand.undone_at).is_(None))
                           .order_by(col(VoiceCommand.id).desc())).first()
    if command is None:
        return "There's nothing to undo."
    changes = json.loads(command.changes or "{}")
    events = set(changes.get("events_created", []))
    lots_before = changes.get("lots_before", {})
    lots_created = changes.get("lots_created", [])
    touched = {int(k) for k in lots_before} | set(lots_created)
    since = changes.get("max_event_before", 0)
    if touched and any(e not in events for e in session.exec(select(StockEvent.id).where(
            StockEvent.id > since, col(StockEvent.lot_id).in_(touched))).all()):
        return f"I can't undo \"{command.text}\": that stock has changed since."

    for event_id in events:
        event = session.get(StockEvent, event_id)
        if event is not None:
            session.delete(event)
    session.flush()
    for event_id, amount in changes.get("events_before", {}).items():
        event = session.get(StockEvent, int(event_id))
        if event is not None:
            event.amount = amount
            session.add(event)
    for product_id, before in changes.get("products_before", {}).items():
        product = session.get(Product, int(product_id))
        if product is not None:
            product.base_unit, product.package_size = BaseUnit(before["base_unit"]), before["package_size"]
            session.add(product)
    for lot_id, before in lots_before.items():
        lot = session.get(StockLot, int(lot_id))
        if lot is not None:
            lot.quantity = before.get("quantity", lot.quantity)
            lot.remaining = before["remaining"]
            lot.remaining_at = _time(before["remaining_at"])
            lot.opened_at = _time(before["opened_at"])
            lot.finished_at = _time(before["finished_at"])
            session.add(lot)
    for lot_id in lots_created:
        lot = session.get(StockLot, lot_id)
        if lot is not None:
            session.delete(lot)
    for entry_id in changes.get("shopping_created", []):
        entry = session.get(ShoppingItem, entry_id)
        if entry is not None:
            session.delete(entry)
    for entry_id, done_at in changes.get("shopping_before", {}).items():
        entry = session.get(ShoppingItem, int(entry_id))
        if entry is not None:
            entry.done_at = _time(done_at)
            session.add(entry)
    session.flush()
    for product_id in changes.get("products_created", []):
        product = session.get(Product, product_id)
        if product is not None and not _in_use(session, product_id):
            session.delete(product)  # kept if anything else uses it by now
    command.undone_at = utcnow()
    session.add(command)
    session.commit()
    return f"Undone: {command.reply}" if command.reply else "Undone."
