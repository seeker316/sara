"""Carrying out what a command asks for, and undoing the last change.

Every action either changes the stock or shopping list, answers a question, or asks back
("How much milk did you buy?") instead of guessing. Each command is logged as a VoiceCommand
with the rows it created and the values it replaced, so "undo" puts things back exactly. Undo
is refused when the same stock has changed since.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Optional

from sqlalchemy import func
from sqlmodel import Session, SQLModel, col, select

from app.commands.understand import Action, ActionKind, display_name
from app.db.models import BaseUnit, Product, ShoppingItem, StockEvent, StockLot, VoiceCommand, utcnow
from app.ingest.catalog import find_product
from app.inventory.service import (StockError, add_lot, expiring_lots, finish, inventory_summary,
                                   set_remaining, use_product)
from app.inventory.units import UnitError, format_quantity, normalize

PACK_WORDS = {"pack", "packs", "packet", "packets", "package", "packages", "bottle", "bottles", "box",
              "boxes", "can", "cans", "jar", "jars", "bag", "bags", "pouch", "pouches", "tube", "tubes"}
EXPIRING_DAYS = 5
LIST_IN_REPLY = 6  # names read out before "and N more"


@dataclass
class Done:
    """What happened for one action, shown to the user as `message`."""

    kind: str
    message: str
    changed: bool = False
    product_id: Optional[int] = None
    product: Optional[str] = None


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

    def remember_lots(self, session: Session, product: Product) -> None:
        for lot in _active_lots(session, product):
            self.lots_before.setdefault(str(lot.id), {
                "remaining": lot.remaining, "remaining_at": _iso(lot.remaining_at),
                "opened_at": _iso(lot.opened_at), "finished_at": _iso(lot.finished_at)})

    def remember_shopping(self, session: Session, product: Product) -> int:
        """Remember the product's open shopping-list entries; returns how many there are."""
        entries = session.exec(select(ShoppingItem).where(
            ShoppingItem.product_id == product.id, col(ShoppingItem.done_at).is_(None))).all()
        for entry in entries:
            self.shopping_before.setdefault(str(entry.id), None)
        return len(entries)

    def mark(self) -> dict:
        return {k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v)
                for k, v in self.__dict__.items()}

    def reset(self, mark: dict) -> None:
        """Forget what a failed action recorded (its rows were rolled back)."""
        self.__dict__.update(mark)

    def to_json(self) -> str:
        return json.dumps(self.__dict__)


class NeedMore(Exception):
    """Not enough was said to act; the message asks for what's missing."""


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


def _current_lot(session: Session, product: Product) -> Optional[StockLot]:
    """The pack in use: the one already opened (or partly used), else the one that goes first."""
    lots = _active_lots(session, product)
    opened = [lot for lot in lots if lot.opened_at is not None or lot.remaining < lot.quantity]
    return (opened or lots or [None])[0]


def _left(session: Session, product: Product) -> float:
    return sum(lot.remaining for lot in _active_lots(session, product))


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


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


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
        raise NeedMore(f"{display_name(product)} is measured in {product.base_unit.value}, not {unit}.")
    return value


def _new_product(session: Session, action: Action, changes: Changes) -> Product:
    unit_key = (action.unit or "").strip().lower()
    base = BaseUnit.pcs
    if unit_key and unit_key not in PACK_WORDS:
        try:
            base = normalize(1, unit_key)[1]
        except UnitError as exc:
            raise NeedMore(str(exc)) from exc
    product = Product(name=_cap(action.name), brand=action.brand, category=action.category, base_unit=base)
    session.add(product)
    session.flush()
    changes.products_created.append(product.id)
    return product


# ---------- the actions ----------

def _add_stock(session: Session, action: Action, changes: Changes) -> Done:
    if not action.name and action.product_id is None:
        raise NeedMore("What did you buy?")
    product = resolve(session, action)
    created = product is None
    if created:
        if action.amount is None:
            raise NeedMore(f"How much {_said(action)} did you buy?")
        product = _new_product(session, action, changes)
    if action.amount is None and not product.package_size and product.base_unit != BaseUnit.pcs:
        raise NeedMore(f"How much {display_name(product)} did you buy?")
    amount = 1.0 if action.amount is None else action.amount
    quantity = _base_amount(product, amount, action.unit, f"{display_name(product)} did you buy")
    on_list = changes.remember_shopping(session, product)  # buying it ticks these off
    lot = add_lot(session, product, quantity, product.base_unit.value, note="voice", commit=False)
    session.commit()
    changes.lots_created.append(lot.id)
    message = f"Added {format_quantity(quantity, product.base_unit)} of {display_name(product)}"
    message += " (new product)." if created else "."
    if on_list:
        message += " Ticked it off the shopping list."
    return Done(action.kind.value, message, True, product.id, display_name(product))


def _use(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action, in_stock_only=True)
    if product is None or not _active_lots(session, product):
        return Done(action.kind.value, f"I couldn't find {_said(action)} in stock.")
    quantity = _base_amount(product, action.amount, action.unit, f"{display_name(product)} was used")
    changes.remember_lots(session, product)
    result = use_product(session, product, quantity, product.base_unit.value, note="voice")
    left = _left(session, product)
    message = f"Used {format_quantity(result.used, product.base_unit)} of {display_name(product)}"
    if left > 0:
        message += f"; {format_quantity(left, product.base_unit)} left."
    else:
        message += "; none left." + _put_on_list(session, product, changes)
    return Done(action.kind.value, message, True, product.id, display_name(product))


def _set_left(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action, in_stock_only=True)
    lot = _current_lot(session, product) if product else None
    if lot is None:
        return Done(action.kind.value, f"I couldn't find {_said(action)} in stock.")
    changes.remember_lots(session, product)
    if action.fraction is not None:
        set_remaining(session, lot, product, fraction=max(0.0, min(action.fraction, 1.0)), note="voice")
    elif action.amount is not None:
        quantity = _base_amount(product, action.amount, action.unit, f"{display_name(product)} is left")
        set_remaining(session, lot, product, amount=quantity, unit=product.base_unit.value, note="voice")
    else:
        raise NeedMore(f"How much {display_name(product)} is left?")
    left = _left(session, product)
    if left <= 0:
        return Done(action.kind.value, f"Marked {display_name(product)} as finished."
                    + _put_on_list(session, product, changes), True, product.id, display_name(product))
    return Done(action.kind.value, f"Noted: {format_quantity(left, product.base_unit)} of {display_name(product)} "
                "left.", True, product.id, display_name(product))


def _finished(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action, in_stock_only=True)
    lot = _current_lot(session, product) if product else None
    if lot is None:
        if product is not None:
            return Done(action.kind.value, f"{display_name(product)} isn't in stock."
                        + _put_on_list(session, product, changes), bool(changes.shopping_created),
                        product.id, display_name(product))
        return Done(action.kind.value, f"I couldn't find {_said(action)} in stock.")
    changes.remember_lots(session, product)
    finish(session, lot, note="voice")
    left = _left(session, product)
    if left > 0:
        return Done(action.kind.value, f"Marked one {display_name(product)} as finished; "
                    f"{format_quantity(left, product.base_unit)} still in stock.", True, product.id,
                    display_name(product))
    return Done(action.kind.value, f"Marked {display_name(product)} as finished."
                + _put_on_list(session, product, changes), True, product.id, display_name(product))


def _put_on_list(session: Session, product: Product, changes: Changes) -> str:
    """Something ran out: put it on the shopping list (once)."""
    if session.exec(select(ShoppingItem).where(ShoppingItem.product_id == product.id,
                                               col(ShoppingItem.done_at).is_(None))).first():
        return " It's on the shopping list."
    entry = ShoppingItem(product_id=product.id, name=display_name(product), source="finished")
    session.add(entry)
    session.commit()
    changes.shopping_created.append(entry.id)
    return " Added it to the shopping list."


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
    session.commit()
    changes.shopping_created.append(entry.id)
    return Done(action.kind.value, f"Added {name} to the shopping list.", True,
                product.id if product else None, name)


def _list_remove(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action)
    entry = _find_entry(session, action, product)
    if entry is None:
        return Done(action.kind.value, f"{_cap(_said(action))} isn't on the shopping list.")
    changes.shopping_before.setdefault(str(entry.id), None)
    entry.done_at = utcnow()
    session.add(entry)
    session.commit()
    return Done(action.kind.value, f"Took {entry.name} off the shopping list.", True, entry.product_id, entry.name)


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


_HANDLERS = {
    ActionKind.add_stock: _add_stock, ActionKind.use: _use, ActionKind.left: _set_left,
    ActionKind.finished: _finished, ActionKind.list_add: _list_add, ActionKind.list_remove: _list_remove,
    ActionKind.ask_stock: _ask_stock, ActionKind.ask_list: _ask_list, ActionKind.ask_expiring: _ask_expiring,
}


@dataclass
class Outcome:
    reply: str
    done: list[Done]
    command: VoiceCommand


def carry_out(session: Session, text: str, english: Optional[str], actions: list[Action], *,
              source: str = "voice", model_id: Optional[str] = None, latency_ms: Optional[int] = None) -> Outcome:
    """Do what was asked, log it, and say what happened."""
    changes = Changes(max_event_before=session.exec(select(func.max(StockEvent.id))).one() or 0)
    done: list[Done] = []
    for action in actions:
        if action.kind == ActionKind.undo:
            done.append(Done(action.kind.value, undo_last(session)))
            continue
        handler = _HANDLERS.get(action.kind)
        if handler is None:
            continue
        mark = changes.mark()
        try:
            done.append(handler(session, action, changes))
        except NeedMore as exc:
            session.rollback()
            changes.reset(mark)
            done.append(Done(action.kind.value, str(exc)))
        except (StockError, UnitError) as exc:
            session.rollback()
            changes.reset(mark)
            done.append(Done(action.kind.value, f"Couldn't do that: {exc}"))
    if not done:
        done.append(Done(ActionKind.unclear.value, "Sorry, I can't do that yet." if text else ""))
    touched = {int(k) for k in changes.lots_before} | set(changes.lots_created)
    if touched:
        changes.events_created = list(session.exec(select(StockEvent.id).where(
            StockEvent.id > changes.max_event_before, col(StockEvent.lot_id).in_(touched))).all())
    reply = " ".join(d.message for d in done if d.message)
    command = VoiceCommand(
        source=source, text=text, english=english, reply=reply, model_id=model_id, latency_ms=latency_ms,
        actions=json.dumps([a.model_dump(mode="json") for a in actions]),
        changed=any(d.changed for d in done), changes=changes.to_json())
    session.add(command)
    session.commit()
    session.refresh(command)
    return Outcome(reply=reply, done=done, command=command)


def _in_use(session: Session, product_id: int) -> bool:
    """Whether any row in any table points at this product."""
    for table in SQLModel.metadata.sorted_tables:
        for fk in table.foreign_keys:
            if fk.column.table.name == "product" and session.exec(
                    select(func.count()).select_from(table).where(fk.parent == product_id)).one():
                return True
    return False


def undo_last(session: Session) -> str:
    """Put back what the last command changed. Refused when that stock changed since."""
    command = session.exec(select(VoiceCommand).where(VoiceCommand.changed == True,  # noqa: E712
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
    for lot_id, before in lots_before.items():
        lot = session.get(StockLot, int(lot_id))
        if lot is not None:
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
