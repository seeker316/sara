"""Carrying out what a command asks for, confirming it first, and undoing the last change.

Every action either changes the stock or shopping list, answers a question, or asks back
("How much milk did you buy?") instead of guessing. Each action checks what it needs before it
writes anything, and writes without committing, so a whole command is saved or dropped as one.

With confirmation on (the default), a command that would change something is first run and
rolled back: the reply asks "Add 2 L of Milk? Say yes or no." and the command waits as
`pending`. "Yes" (spoken, typed, or a button) runs it for real; "no" drops it. Some questions
are either-or, and there "no" is an answer: "Juice is shared by everyone. Should it be just
yours?" Yes makes it personal and yours; no adds it to the shared stock ("cancel" still drops it).

Personal products (soap, shampoo) have stock per person: the owner is whoever it was said to be
("Raj's soap", "my soap"), else the speaker or the only person with stock; SARA asks "Whose
soap?" rather than guess. Who bought something doesn't make it theirs.

Each command that ran is logged as a VoiceCommand with the rows it created and the values it
replaced, so "undo" puts things back exactly. Undo is refused when that stock changed since.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any, Optional

from sqlalchemy import func
from sqlmodel import Session, SQLModel, col, select

from app import choices
from app import people as people_names
from app.ai.schema import CATEGORIES
from app.commands.understand import Action, ActionKind, display_name
from app.config import get_settings
from app.db.models import (BaseUnit, Bond, CategoryStyle, DietRule, MealPlan, Person, PersonFact, Preference, Product,
                           ProfileChat, QualityWant, Reminder, Routine, ShoppingItem, StockEvent, StockEventKind, StockLot,
                           TasteQuestion, VoiceCommand, VoiceSample, as_utc, utcnow)
from app.ingest.catalog import find_product
from app.inventory.service import (ANY_OWNER, StockError, add_lot, expiring_lots, finish_one, inventory_summary,
                                   open_entries_for, remove_stock, set_remaining, shopping_label, use_product)
from app.inventory.units import UnitError, format_quantity, normalize
from app.predict.service import OUT, days_text, find_routine, forecast, needs_attention, save_routine

PACK_WORDS = {"pack", "packs", "packet", "packets", "package", "packages", "bottle", "bottles", "box",
              "boxes", "can", "cans", "jar", "jars", "bag", "bags", "pouch", "pouches", "tube", "tubes"}
EXPIRING_DAYS = 5
CHECK_SHARE = 0.5  # ran out in under half its usual time: ask "are you sure?"
CHECK_MIN_DAYS = 3  # ...unless one usually lasts only a few days anyway (a bottle of milk)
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
    check: Optional[str] = None  # something that looks wrong, said before asking ("usually lasts 4 weeks...")
    expected: bool = False  # a change SARA saw coming (ran out on time): no need to ask
    # a question whose "no" is an answer, not "cancel": "Juice is shared by everyone. Should it be
    # just yours?" Yes runs `if_yes`, no runs `if_no` (this action changed accordingly)
    ask: Optional[str] = None
    if_yes: Optional[Action] = None
    if_no: Optional[Action] = None
    whose: Optional[str] = None  # for `ask`: "yours" or "Raj's"
    person_id: Optional[int] = None  # get_to_know: whom to get to know
    # talking rather than doing (app.persona answers it her way): greeting, chat, question,
    # cant_do, unclear, weather or look_up; `message` is what is said if her reply fails
    talk: Optional[str] = None
    facts: Optional[str] = None  # what a lookup found, for her to answer from
    details: Optional[str] = None  # a fuller answer for the screen (the morning summary's lines)
    needs_speaker: Optional[Action] = None  # NeedSpeaker: the action to do once it's known who spoke
    music: Optional[dict] = None  # what the HMI should play or press (it has the player): see _play_music
    # more actions to run after the others (a dish's missing things to put on the list): asked about
    # and saved like any change, so a yes runs exactly these
    then: list = field(default_factory=list)


@dataclass
class Changes:
    """Rows created and values replaced by one command, for undo."""

    max_event_before: int = 0
    unsure: bool = False  # the voice sounded like someone, but SARA wasn't sure who (app.voiceid)
    lots_created: list[int] = field(default_factory=list)
    events_created: list[int] = field(default_factory=list)
    products_created: list[int] = field(default_factory=list)
    shopping_created: list[int] = field(default_factory=list)
    lots_before: dict[str, dict] = field(default_factory=dict)
    shopping_before: dict[str, Optional[str]] = field(default_factory=dict)
    shopping_notes_before: dict[str, Optional[str]] = field(default_factory=dict)  # amount changed on the list
    products_before: dict[str, dict] = field(default_factory=dict)
    events_before: dict[str, Optional[float]] = field(default_factory=dict)
    people_created: list[int] = field(default_factory=list)
    routines_created: list[int] = field(default_factory=list)
    routines_before: dict[str, dict] = field(default_factory=dict)
    settings_before: dict[str, Optional[str]] = field(default_factory=dict)
    preferences_created: list[int] = field(default_factory=list)
    preferences_before: list[dict] = field(default_factory=list)  # replaced by a new one
    # diet rules, qualities and styles: [table, id] created and [table, row] replaced or forgotten
    taste_created: list[list] = field(default_factory=list)
    taste_before: list[list] = field(default_factory=list)
    questions_answered: list[int] = field(default_factory=list)  # "how did you like it?" answered
    reminders_created: list[int] = field(default_factory=list)
    reminders_before: dict[str, dict] = field(default_factory=dict)  # cancelled or done: status, due_at
    people_before: dict[str, dict] = field(default_factory=dict)  # morning_at changed
    meals_before: dict[str, dict] = field(default_factory=dict)  # planned meals marked cooked: their status
    speaker_id: Optional[int] = None  # who is speaking, if known (not saved with the changes)
    chat_id: Optional[int] = None  # the getting-to-know chat this answers, if any (not saved)
    registry: Any = None  # the models and voices, for switching them (not saved)
    shops: Any = None  # the shopping apps (app.shops.registry.ShopRegistry; not saved)
    music: bool = False  # the device that asked can play music (not saved)

    def remember_lots(self, session: Session, product: Product, finished_too: bool = False) -> None:
        lots = _all_lots(session, product) if finished_too else _active_lots(session, product)
        for lot in lots:
            self.lots_before.setdefault(str(lot.id), {
                "quantity": lot.quantity, "remaining": lot.remaining, "remaining_at": _iso(lot.remaining_at),
                "opened_at": _iso(lot.opened_at), "finished_at": _iso(lot.finished_at), "owner_id": lot.owner_id})

    def remember_product(self, product: Product) -> None:
        self.products_before.setdefault(str(product.id), {
            "base_unit": product.base_unit.value, "package_size": product.package_size,
            "personal": product.personal, "lead_days": product.lead_days})

    def remember_routine(self, routine: Routine) -> None:
        self.routines_before.setdefault(str(routine.id), {
            "per_day": routine.per_day, "note": routine.note, "updated_at": _iso(routine.updated_at)})

    def remember_shopping(self, session: Session, product: Product, owner_id: Optional[int] = None) -> int:
        """Remember the open shopping-list entries that buying this (for `owner_id`) ticks off;
        returns how many there are."""
        entries = open_entries_for(session, product, owner_id)
        for entry in entries:
            self.shopping_before.setdefault(str(entry.id), None)
        return len(entries)

    def to_json(self) -> str:
        return json.dumps({k: v for k, v in self.__dict__.items() if k not in ("speaker_id", "chat_id", "registry", "shops")})


class NeedMore(Exception):
    """Not enough was said to act; the message asks for what's missing. Raised before any write."""


class NeedSpeaker(NeedMore):
    """It depends on who is speaking, and nobody knows ("my soap" from the shared screen). When
    SARA wasn't sure of the voice, she asks who it was instead (app.api.voice), then does it."""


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


def _current_lot(lots: list[StockLot]) -> Optional[StockLot]:
    """The pack in use: the one already opened (or partly used), else the one that goes first."""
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


# ---------- whose it is ----------

_ME = {"me", "my", "mine", "myself", "i", "mera", "meri", "mere", "main", "mujhe", "apna", "apni"}


def _person(session: Session, said: str, changes: Changes) -> Person:
    """The person meant: "me" is the speaker; otherwise a name (or first name) in the household."""
    key = said.strip().lower()
    if key in _ME:
        speaker = session.get(Person, changes.speaker_id) if changes.speaker_id is not None else None
        if speaker is None:
            raise NeedSpeaker("Who is speaking? Say the name, for example \"Raj's soap\".")
        return speaker
    found = people_names.matching(session, said)
    if len(found) > 1:
        raise NeedMore(people_names.which(found))  # "Which Raj: Raj Kumar or Raj Sharma?"
    if found:
        return found[0]
    everyone = list(session.exec(select(Person)).all())
    close = [p for p in everyone if key in _words(p.name) or _close(key, p.name.lower())]
    if len(close) == 1:
        return close[0]
    if len(close) > 1 and len({people_names.first_name(p).lower() for p in close}) == 1:
        raise NeedMore(people_names.which(close))
    raise NeedMore(f"I don't know {_cap(said)} yet. Say \"add {_cap(said)}\" first.")


def _whose(person: Optional[Person], product: Product) -> str:
    return f"{people_names.called(person)}'s {display_name(product)}" if person else display_name(product)


def _owner_for_new(session: Session, action: Action, product: Product, changes: Changes) -> Optional[Person]:
    """Whose new stock of a personal product is: as said, else the only person; otherwise ask."""
    if not product.personal:
        return None
    if action.person:
        return _person(session, action.person, changes)
    people = list(session.exec(select(Person).order_by(Person.name)).all())
    if len(people) == 1:
        return people[0]
    if not people:
        raise NeedMore(f"{display_name(product)} is personal, but nobody has been added yet. "
                       "Say \"add\" and a name first.")
    return _ask_whose(product, people)


def _ask_whose(product: Product, people: list[Person]) -> Person:
    names = [people_names.called(p) for p in people]
    choice = f" {', '.join(names[:-1])} or {names[-1]}?" if 1 < len(names) <= 4 else ""
    raise NeedMore(f"Whose {display_name(product)} is it?{choice}")


def _stock_of(session: Session, action: Action, product: Product,
              changes: Changes) -> tuple[list[StockLot], Optional[Person]]:
    """The stock meant. For a personal product: the named person's (or stock nobody has claimed
    yet), else the speaker's or the only person's with stock; otherwise ask whose."""
    lots = _active_lots(session, product)
    if not product.personal:
        return lots, None
    if action.person:
        person = _person(session, action.person, changes)
        mine = [lot for lot in lots if lot.owner_id == person.id]
        return mine or [lot for lot in lots if lot.owner_id is None], person
    owners = {lot.owner_id for lot in lots}
    if len(owners) <= 1:
        owner = next(iter(owners), None)
    elif changes.speaker_id in owners:
        owner = changes.speaker_id
    else:
        _ask_whose(product, [p for p in session.exec(select(Person).order_by(Person.name)).all() if p.id in owners])
    return [lot for lot in lots if lot.owner_id == owner], session.get(Person, owner) if owner is not None else None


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

def _yours(person: Person, changes: Changes) -> str:
    return "yours" if person.id == changes.speaker_id else f"{people_names.called(person)}'s"


def _ask_if_personal(session: Session, action: Action, product: Optional[Product],
                     changes: Changes) -> Optional[tuple[Person, str]]:
    """Bought "for me" / "for Raj", but the product is shared, or new: is it just theirs? Returns
    the person and the question, or None when there's nothing to ask (no one was named, it is
    already personal, or the answer was given: action.personal)."""
    if not action.person or action.personal is not None or (product is not None and product.personal):
        return None
    person = _person(session, action.person, changes)
    whose = _yours(person, changes)
    name = display_name(product) if product else _cap(action.name or "that")
    if product is None:
        return person, f"{name} is new. Should it be just {whose}, or shared by everyone?"
    return person, f"{name} is shared by everyone. Should it be just {whose}?"


def _add_stock(session: Session, action: Action, changes: Changes) -> Done:
    if not action.name and action.product_id is None:
        raise NeedMore("What did you buy?")
    product = resolve(session, action)
    created = product is None
    pack = _pack_size(action)
    asking = _ask_if_personal(session, action, product, changes)
    if asking or action.personal is False:
        owner = None  # shared, for now: "yes" makes it theirs
    elif action.personal and action.person:
        owner = _person(session, action.person, changes)
    else:
        owner = None if created else _owner_for_new(session, action, product, changes)
    if created:
        quantity, base = _new_amount(action, pack)
        category = action.category if action.category in CATEGORIES else None
        product = Product(name=_cap(action.name), brand=action.brand, category=category, base_unit=base,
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
    made_personal = owner is not None and not product.personal
    if made_personal:  # "yes, just mine"
        if not created:
            changes.remember_product(product)
        product.personal = True
        session.add(product)
        session.flush()
    on_list = changes.remember_shopping(session, product, owner.id if owner else None)  # buying it ticks these off
    lot = add_lot(session, product, quantity, product.base_unit.value, note="voice", commit=False,
                  owner_id=owner.id if owner else None, person_id=changes.speaker_id)
    changes.lots_created.append(lot.id)
    name = display_name(product)
    what = f"{format_quantity(quantity, product.base_unit)} of {name}"
    new = " (new product)" if created else ""
    whose = f" for {people_names.called(owner)}" if owner else ""
    shared = " to the shared stock" if action.personal is False else ""
    message = f"Added {what}{whose}{shared}{new}."
    if made_personal:
        message += f" {name} is personal now."
    message += " Ticked it off the shopping list." if on_list else ""
    plan = f"add {what}{whose}{shared}{new}"
    if asking is None:
        return Done(action.kind.value, message, True, product.id, name, plan=plan)
    person, question = asking
    return Done(action.kind.value, message, True, product.id, name, plan=plan, ask=question,
                if_yes=action.model_copy(update={"personal": True}),
                if_no=action.model_copy(update={"personal": False}), whose=_yours(person, changes))


def _use(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action, in_stock_only=True)
    if product is None or not _active_lots(session, product):
        return Done(action.kind.value, f"I couldn't find {_said(action)} in stock.")
    lots, person = _stock_of(session, action, product, changes)
    if not lots:
        return Done(action.kind.value, f"I couldn't find {_whose(person, product)} in stock.")
    quantity = _base_amount(product, action.amount, action.unit, f"{display_name(product)} was used")
    changes.remember_lots(session, product)
    result = use_product(session, product, quantity, product.base_unit.value, note="voice", commit=False,
                         person_id=changes.speaker_id,
                         owner_id=lots[0].owner_id if product.personal else ANY_OWNER)
    left = sum(lot.remaining for lot in lots)
    what = f"{format_quantity(result.used, product.base_unit)} of {_whose(person, product)}"
    message, plan = f"Used {what}", f"use {what}"
    if left > 0:
        message += f"; {format_quantity(left, product.base_unit)} left."
    else:
        listed, plan_listed = _put_on_list(session, product, changes, person)
        message += "; none left." + listed
        plan += plan_listed
    return Done(action.kind.value, message, True, product.id, display_name(product), plan=plan)


def _remove_stock(session: Session, action: Action, changes: Changes) -> Done:
    """Take something out of the stock without it being used ("remove the milk from the
    inventory", "the bread was added by mistake", "threw away 2 eggs"): all of it unless an amount
    is said. Not counted as use, and not put on the shopping list."""
    product = resolve(session, action, in_stock_only=True)
    if product is None or not _active_lots(session, product):
        return Done(action.kind.value, f"I couldn't find {_said(action)} in stock.")
    lots, person = _stock_of(session, action, product, changes)
    if not lots:
        return Done(action.kind.value, f"I couldn't find {_whose(person, product)} in stock.")
    have = sum(lot.remaining for lot in lots)
    amount = None
    if action.amount is not None:
        amount = min(_base_amount(product, action.amount, action.unit,
                                  f"{display_name(product)} should I remove"), have)
    changes.remember_lots(session, product)
    removed = remove_stock(session, product, lots, amount, person_id=changes.speaker_id, note="voice", commit=False)
    left = sum(lot.remaining for lot in lots)
    name = _whose(person, product)
    what = f"{'all ' if left <= 1e-9 else ''}{format_quantity(removed, product.base_unit)} of {name}"
    rest = f"; {format_quantity(left, product.base_unit)} left." if left > 1e-9 else "; none left."
    return Done(action.kind.value, f"Removed {what} from the stock{rest}", True, product.id,
                display_name(product), plan=f"remove {what} from the stock")


def _unit(product: Product, lot: StockLot) -> float:
    """One piece or pack, in base units; a whole lot when the pack size isn't known."""
    if product.base_unit == BaseUnit.pcs:
        return 1.0
    return product.package_size or lot.quantity


def _ago(days: float) -> str:
    if days < 1:
        return "today"
    return "yesterday" if days < 2 else f"{round(days)} days ago"


def _judge_finish(session: Session, product: Product, lot: StockLot,
                  person: Optional[Person]) -> tuple[bool, Optional[str]]:
    """Does "it's finished" fit how fast this is usually used? Returns (expected, check):
    - on time (or later, or something that only lasts a day or two): (True, None), saved
      without asking;
    - much sooner than usual: (False, "Just checking: one Dove Soap usually lasts Raj about 4
      weeks, but this one was bought 10 days ago."), said before the yes/no, even with
      confirming turned off;
    - no usual rate yet: (False, None), the ordinary yes/no."""
    owner = lot.owner_id if product.personal else None
    item = next((f for f in _forecasts(session, product) if f.owner_id == owner), None)
    if item is None or not item.per_day:
        return False, None
    unit = _unit(product, lot)
    usual = unit / item.per_day
    group = [x for x in _all_lots(session, product) if not product.personal or x.owner_id == owner]
    ends = [as_utc(t) for t in session.exec(select(StockEvent.at).where(
        col(StockEvent.lot_id).in_([x.id for x in group]), StockEvent.kind == StockEventKind.finish)).all()]
    ends += [as_utc(x.finished_at) for x in group if x.finished_at]
    last_end, bought = max(ends, default=None), as_utc(lot.purchased_at)
    start = last_end if last_end and last_end > bought else bought
    took = (utcnow() - start).total_seconds() / 86400
    if usual < CHECK_MIN_DAYS or took >= usual * CHECK_SHARE:
        return True, None
    since = f"the last one ran out {_ago(took)}" if start is last_end else f"this one was bought {_ago(took)}"
    who = f" {people_names.called(person)}" if person else ""
    piece = "pack of " if product.base_unit != BaseUnit.pcs and product.package_size else ""
    return False, (f"Just checking: one {piece}{display_name(product)} usually lasts{who} {days_text(usual)}, "
                   f"but {since}.")


def _set_left(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action, in_stock_only=True)
    lots, person = _stock_of(session, action, product, changes) if product else ([], None)
    lot = _current_lot(lots)
    if lot is None:
        return Done(action.kind.value, f"I couldn't find {_whose(person, product) if product else _said(action)} "
                                       "in stock.")
    if action.fraction is not None:
        fraction, quantity = max(0.0, min(action.fraction, 1.0)), None
    elif action.amount is not None:
        fraction = None
        quantity = _base_amount(product, action.amount, action.unit, f"{display_name(product)} is left")
    else:
        raise NeedMore(f"How much {display_name(product)} is left?")
    empties = (fraction if fraction is not None else quantity) <= 0
    expected, check = _judge_finish(session, product, lot, person) if empties else (False, None)
    changes.remember_lots(session, product)
    if fraction is not None:
        set_remaining(session, lot, product, fraction=fraction, note="voice", commit=False,
                      person_id=changes.speaker_id)
    else:
        set_remaining(session, lot, product, amount=quantity, unit=product.base_unit.value, note="voice",
                      commit=False, person_id=changes.speaker_id)
    left = sum(x.remaining for x in lots)
    name = _whose(person, product)
    if left <= 0:
        listed, plan_listed = _put_on_list(session, product, changes, person)
        return Done(action.kind.value, f"Marked {name} as finished." + listed, True, product.id, name,
                    plan=f"mark {name} as finished" + plan_listed, check=check, expected=expected)
    amount = format_quantity(left, product.base_unit)
    return Done(action.kind.value, f"Noted: {amount} of {name} left.", True, product.id, name,
                plan=f"note that {amount} of {name} is left", check=check, expected=expected)


def _finished(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action, in_stock_only=True)
    lots, person = _stock_of(session, action, product, changes) if product else ([], None)
    lot = _current_lot(lots)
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
        name = _whose(person, product)
        listed, plan_listed = _put_on_list(session, product, changes, person)
        changed = bool(plan_listed)
        return Done(action.kind.value, f"{name} isn't in stock." + listed, changed, product.id, name,
                    plan=f"put {name} on the shopping list (it isn't in stock)" if changed else None)
    expected, check = _judge_finish(session, product, lot, person)
    changes.remember_lots(session, product)
    finish_one(session, lot, _unit(product, lot), note="voice", commit=False, person_id=changes.speaker_id)
    left = sum(x.remaining for x in lots)
    name = _whose(person, product)
    if left > 0:
        amount = format_quantity(left, product.base_unit)
        one = f"{people_names.called(person)}'s current {display_name(product)}" if person else f"one {name}"
        return Done(action.kind.value, f"Marked {one} as finished; {amount} still in stock.", True,
                    product.id, name, plan=f"mark {one} as finished ({amount} stays in stock)", check=check,
                    expected=expected)
    listed, plan_listed = _put_on_list(session, product, changes, person)
    return Done(action.kind.value, f"Marked {name} as finished." + listed + _ask_taste(session, product, person, changes),
                True, product.id, name, plan=f"mark {name} as finished" + plan_listed, check=check, expected=expected)


def _ask_taste(session: Session, product: Product, person: Optional[Person], changes: Changes) -> str:
    """After the first pack of something new: "How did you like the new Colgate?" (asked once)."""
    from app.prefs.service import maybe_ask
    if not get_settings().ask_after_trying:
        return ""
    asker = person.id if person else changes.speaker_id
    if maybe_ask(session, product, asker) is None:
        return ""
    return f" How did you like the new {display_name(product)}?"


def _put_on_list(session: Session, product: Product, changes: Changes,
                 owner: Optional[Person] = None) -> tuple[str, str]:
    """Something ran out: put it on the shopping list (once; "for Raj" when it is personal).
    Returns the message and plan parts."""
    if open_entries_for(session, product, owner.id if owner else None):
        return " It's on the shopping list.", ""
    entry = ShoppingItem(product_id=product.id, name=display_name(product), source="finished",
                         for_id=owner.id if owner and product.personal else None, added_by=changes.speaker_id)
    session.add(entry)
    session.flush()
    changes.shopping_created.append(entry.id)
    return " Added it to the shopping list.", " and put it on the shopping list"


def _open_entries(session: Session) -> list[ShoppingItem]:
    return list(session.exec(select(ShoppingItem).where(col(ShoppingItem.done_at).is_(None))
                             .order_by(ShoppingItem.created_at)).all())


def _label(session: Session, entry: ShoppingItem) -> str:
    """"Juice (2 L, for Prateek)"."""
    return shopping_label(entry, session.get(Person, entry.for_id) if entry.for_id is not None else None)


def _find_entry(session: Session, action: Action, product: Optional[Product],
                for_id: Any = ANY_OWNER) -> Optional[ShoppingItem]:
    """The open entry meant. `for_id`: only one for that person (or for nobody in particular)."""
    entries = _open_entries(session)
    if for_id is not ANY_OWNER:
        entries = [e for e in entries if e.for_id is None or e.for_id == for_id]
    if product is not None:
        for entry in entries:
            if entry.product_id == product.id:
                return entry
    said = _words(_said(action))
    hits = [e for e in entries if said and sum(any(_close(s, w) for w in _words(e.name)) for s in said) == len(said)]
    return hits[0] if len(hits) == 1 else None


def _list_for(session: Session, action: Action, product: Optional[Product], changes: Changes) -> Optional[Person]:
    """Whose a shopping-list entry is: whoever it was said to be for ("juice for me", "Raj's soap");
    for a personal product nobody named, the speaker. Otherwise nobody in particular."""
    if action.person:
        return _person(session, action.person, changes)
    if product is not None and product.personal and changes.speaker_id is not None:
        return session.get(Person, changes.speaker_id)
    return None


def _list_add(session: Session, action: Action, changes: Changes) -> Done:
    if not action.name and action.product_id is None:
        raise NeedMore("What should I add to the shopping list?")
    product = resolve(session, action)
    person = _list_for(session, action, product, changes)
    # a personal product can be on the list once per person; anything else once
    existing = _find_entry(session, action, product,
                           person.id if person and product is not None and product.personal else ANY_OWNER)
    name = display_name(product) if product else _cap(_said(action))
    note = action.note
    if note is None and action.amount is not None:
        note = f"{action.amount:g} {action.unit or ''}".strip()
    if existing is not None:
        if note and (existing.quantity_note or "").strip().lower() != note.lower():
            changes.shopping_notes_before.setdefault(str(existing.id), existing.quantity_note)
            existing.quantity_note = note
            session.add(existing)
            return Done(action.kind.value, f"{existing.name} on the shopping list is now {note}.", True,
                        product.id if product else None, name, plan=f"change {existing.name} on the list to {note}")
        return Done(action.kind.value, f"{_label(session, existing)} is already on the shopping list.",
                    product_id=product.id if product else None, product=name)
    entry = ShoppingItem(product_id=product.id if product else None, name=name, quantity_note=note, source="voice",
                         for_id=person.id if person else None, added_by=changes.speaker_id)
    session.add(entry)
    session.flush()
    changes.shopping_created.append(entry.id)
    label = shopping_label(entry, person)
    return Done(action.kind.value, f"Added {label} to the shopping list.", True,
                product.id if product else None, name, plan=f"add {label} to the shopping list")


def _list_remove(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action)
    person = _person(session, action.person, changes) if action.person else None
    entry = _find_entry(session, action, product, person.id if person else ANY_OWNER)
    if entry is None:
        message = f"{_cap(_said(action))} isn't on the shopping list."
        if product is not None and _active_lots(session, product):
            message += f' To take it out of the stock, say "remove {_said(action)} from the stock".'
        return Done(action.kind.value, message)
    changes.shopping_before.setdefault(str(entry.id), None)
    entry.done_at = utcnow()
    session.add(entry)
    session.flush()
    label = _label(session, entry)
    return Done(action.kind.value, f"Took {label} off the shopping list.", True, entry.product_id, entry.name,
                plan=f"take {label} off the shopping list")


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


def _forecasts(session: Session, product: Product):
    return forecast(session, product_ids=[product.id], default_lead_days=get_settings().alert_days)


def _amount_now(item, product: Product) -> str:
    """'about 600 ml' (estimated from the usual rate), or the last count when there is no rate."""
    counted_ago = (utcnow() - item.last_counted).total_seconds() / 86400 if item.last_counted else 0
    if item.per_day and counted_ago >= 0.5:
        return "about " + format_quantity(item.estimated, product.base_unit)
    return format_quantity(item.remaining, product.base_unit)


def _lasts(item) -> str:
    if item.status == OUT:
        return "may have run out"
    return f"enough for {days_text(item.days_left)}" if item.days_left is not None else ""


def _ask_stock(session: Session, action: Action, changes: Changes) -> Done:
    if action.name or action.product_id is not None:
        product = resolve(session, action, in_stock_only=True)
        if product is None or not _active_lots(session, product):
            return Done(action.kind.value, f"No {_said(action)} in stock.")
        name = display_name(product)
        items = [f for f in _forecasts(session, product) if f.in_stock]
        if product.personal:
            if action.person:
                person = _person(session, action.person, changes)
                items = [f for f in items if f.owner_id == person.id]
                if not items:
                    return Done(action.kind.value, f"No {_whose(person, product)} in stock.", product_id=product.id,
                                product=name)
            parts = []
            for item in items:
                lasts, owner = _lasts(item), item.owner or "nobody's yet"
                parts.append(f"{owner} {_amount_now(item, product)}" + (f" ({lasts})" if lasts else ""))
            return Done(action.kind.value, f"{name}: {', '.join(parts)}.", product_id=product.id, product=name)
        lots = _active_lots(session, product)
        expiry = min((lot.expires_on for lot in lots if lot.expires_on), default=None)
        item = items[0] if items else None
        amount = _amount_now(item, product) if item else format_quantity(_left(session, product), product.base_unit)
        message = f"{_cap(amount)} of {name} left"
        lasts = _lasts(item) if item else ""
        message += f", {lasts}" if lasts else ""
        message += f", expires {_day(expiry)}." if expiry else "."
        return Done(action.kind.value, message, product_id=product.id, product=name)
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
    return Done(action.kind.value, "Shopping list: " + _names([_label(session, e) for e in entries]) + ".")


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


def _ask_low(session: Session, action: Action, changes: Changes) -> Done:
    items = needs_attention(forecast(session, default_lead_days=get_settings().alert_days))
    if not items:
        return Done(action.kind.value, "Nothing is running low.")

    def short(item) -> str:
        name = f"{item.owner}'s {display_name(item.product)}" if item.owner else display_name(item.product)
        if item.status == OUT:
            return f"{name} ({'may be out' if item.in_stock else 'out'})"
        return f"{name} ({days_text(item.days_left)})"

    return Done(action.kind.value, "Running low: " + _names([short(f) for f in items]) + ".")


def _every(days: float) -> str:
    if abs(days - 1) < 1e-9:
        return "a day"
    if abs(days - 7) < 1e-9:
        return "a week"
    if 28 <= days <= 31:
        return "a month"
    if days >= 14 and abs(days / 7 - round(days / 7)) < 1e-9:
        return f"every {round(days / 7)} weeks"
    return f"every {days:g} days"


def _set_routine(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action)
    if product is None:
        if not action.name and action.product_id is None:
            raise NeedMore("What is used that fast?")
        return Done(action.kind.value, f"I don't know {_said(action)} yet. Tell me when you buy some.")
    name = display_name(product)
    period = 1.0 if action.period_days is None else action.period_days
    if period <= 0:
        raise NeedMore(f"How often is {name} used?")
    person = None
    if action.person:
        person = _person(session, action.person, changes)
    elif product.personal:
        people = list(session.exec(select(Person).order_by(Person.name)).all())
        if len(people) != 1:
            raise NeedMore(f"Whose {name}? Say, for example, \"my {product.name.lower()} lasts 3 weeks\".")
        person = people[0]
    quantity = _base_amount(product, action.amount, action.unit, f"{name} is used")
    existing = find_routine(session, product.id, person.id if person else None)
    if existing is not None:
        changes.remember_routine(existing)
    routine = save_routine(session, product, person.id if person else None, quantity / period, action.note,
                           commit=False)
    if existing is None:
        changes.routines_created.append(routine.id)
    who = people_names.called(person) if person else "the household"
    what = f"{who} uses {format_quantity(quantity, product.base_unit)} of {name} {_every(period)}"
    detail = f" ({action.note})" if action.note else ""
    return Done(action.kind.value, f"Noted: {what}{detail}.", True, product.id, name,
                plan=f"note that {what}{detail}")


def _set_personal(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action)
    if product is None:
        return Done(action.kind.value, f"I don't know {_said(action)} yet.")
    name = display_name(product)
    if action.personal is None:
        raise NeedMore(f"Is {name} personal (each person has their own) or shared?")
    person = _person(session, action.person, changes) if action.personal and action.person else None
    unowned = [lot for lot in _active_lots(session, product) if lot.owner_id is None] if person else []
    was_personal = product.personal
    if was_personal == action.personal and not unowned:
        kind = "personal" if was_personal else "shared"
        return Done(action.kind.value, f"{name} is already {kind}.", product_id=product.id, product=name)
    changes.remember_product(product)
    product.personal = action.personal
    session.add(product)
    if unowned:
        changes.remember_lots(session, product)
        for lot in unowned:
            lot.owner_id = person.id
            session.add(lot)
    session.flush()
    if not action.personal:
        return Done(action.kind.value, f"{name} is shared now.", True, product.id, name, plan=f"make {name} shared")
    plans, messages = [], []
    if not was_personal:
        plans.append(f"make {name} personal (each person has their own)")
        messages.append(f"{name} is personal now.")
    if unowned:
        amount = format_quantity(sum(lot.remaining for lot in unowned), product.base_unit)
        plans.append(f"give the {amount} of {name} in stock to {people_names.called(person)}")
        messages.append(f"The {amount} in stock is {people_names.called(person)}'s.")
    elif any(lot.owner_id is None for lot in _active_lots(session, product)):
        messages.append(f"Say whose the {name} at home is, for example \"the {product.name.lower()} in stock "
                        "is mine\".")
    return Done(action.kind.value, " ".join(messages), True, product.id, name, plan=" and ".join(plans))


def _set_warning(session: Session, action: Action, changes: Changes) -> Done:
    product = resolve(session, action)
    if product is None:
        return Done(action.kind.value, f"I don't know {_said(action)} yet.")
    name = display_name(product)
    days = action.period_days if action.period_days is not None else action.amount
    if days is None or days < 0 or days > 365:
        raise NeedMore(f"How many days before {name} runs out should I warn?")
    changes.remember_product(product)
    product.lead_days = round(days)
    session.add(product)
    session.flush()
    when = f"{product.lead_days} day{'s' if product.lead_days != 1 else ''}"
    return Done(action.kind.value, f"I'll warn {when} before {name} runs out.", True, product.id, name,
                plan=f"warn {when} before {name} runs out")


def _add_person(session: Session, action: Action, changes: Changes) -> Done:
    said = action.person or action.name
    if not said or said.lower() in _ME:
        raise NeedMore("What's their name?")
    first, last = people_names.split_name(said)
    if not last:  # so two Rajs are never mixed up
        raise NeedMore(f"What's {first}'s last name?")
    name = people_names.full_name(first, last)
    if people_names.named(session, name):
        return Done(action.kind.value, f"{name} is already in the household.")
    person = Person()
    people_names.set_name(person, first, last)
    session.add(person)
    session.flush()
    changes.people_created.append(person.id)
    return Done(action.kind.value, f"Added {name} to the household.", True, plan=f"add {name} to the household")


_USES = {"commands": choices.COMMAND_MODEL, "listening": choices.SPEECH_MODEL, "photos": choices.PHOTO_MODEL}


def _switch(session: Session, changes: Changes, key: str, value: str, plan: str, message: str) -> Done:
    now = choices.resolved(session, changes.registry, key)
    if (changes.registry.menu_voice(now) if key == choices.VOICE else now) == value:
        return Done(ActionKind.set_voice.value if key == choices.VOICE else ActionKind.set_model.value,
                    f"Already using {value} for that." if key != choices.VOICE else f"I'm already using the {value} voice.")
    changes.settings_before.setdefault(key, choices.stored(session, key))
    choices.choose(session, changes.registry, key, value, commit=False)
    kind = ActionKind.set_voice.value if key == choices.VOICE else ActionKind.set_model.value
    return Done(kind, message, True, plan=plan)


def _set_voice(session: Session, action: Action, changes: Changes) -> Done:
    registry = changes.registry
    ids = [v.id for v in registry.menu_voices()] if registry else []
    if not action.name:
        raise NeedMore("Which voice? I have " + _and(ids) + ".") if ids else NeedMore("Which voice?")
    if action.name not in ids and action.name in {v.id for v in registry.voice_specs()}:
        # a voice she picks on her own (the Hindi one): it speaks whenever that language is spoken
        return Done(action.kind.value, f"No need: I answer in the language you speak, so the {action.name} "
                                       "voice speaks whenever you talk to me in it.")
    if action.name not in ids:
        return Done(action.kind.value, f"I don't have a voice called {action.name}. I have " + _and(ids) + ".")
    problem = registry.speech_engine(action.name).problem()
    if problem:
        return Done(action.kind.value, f"The {action.name} voice isn't ready yet.")
    return _switch(session, changes, choices.VOICE, action.name, f"switch to the {action.name} voice",
                   f"Switched to the {action.name} voice.")


def _set_model(session: Session, action: Action, changes: Changes) -> Done:
    registry = changes.registry
    ids = [m.id for m in registry.specs()] if registry else []
    use = action.use_for or "commands"
    if not action.name:
        raise NeedMore(f"Which model should I use for {use}? I have " + _and(ids) + ".")
    if action.name not in ids:
        return Done(action.kind.value, f"I don't have a model called {action.name}. I have " + _and(ids) + ".")
    spec = registry.spec(action.name)
    if registry.key_status(spec) is False:
        return Done(action.kind.value, f"{action.name} needs {spec.api_key_env}, which isn't set up.")
    if use == "listening" and not registry.can_listen(action.name):
        return Done(action.kind.value, f"{action.name} can't listen to recordings.")
    return _switch(session, changes, _USES[use], action.name, f"use {action.name} for {use}",
                   f"Now using {action.name} for {use}.")


# ---------- shopping apps, the cheapest way to buy, likes ----------

def _shops(changes: Changes):
    if changes.shops is None:
        from app.shops.registry import get_shop_registry
        changes.shops = get_shop_registry()
    return changes.shops


def _plan_shopping(session: Session, action: Action, changes: Changes) -> Done:
    from app.prices.sources import get_price_sources
    from app.shops.plan import plan_shopping
    from app.prefs.traits import trait_provider
    # by voice, at most 2 products are checked by a model (about a second each); the rest next time
    plan = plan_shopping(session, _shops(changes), get_price_sources(),
                         trait_provider=trait_provider(session, changes.registry), look_up_traits=2)
    return Done(action.kind.value, plan.summary)


def _set_app(session: Session, action: Action, changes: Changes) -> Done:
    shops = _shops(changes)
    names = _and([spec.name for spec in shops.specs()])
    if not shops.specs():
        return Done(action.kind.value, "No shopping apps are set up yet.")
    spec = shops.by_name(action.name or "")
    if spec is None:
        raise NeedMore(f"Which app? I know {names}.")
    on = action.enabled if action.enabled is not None else True
    if shops.enabled(session, spec.id) == on:
        return Done(action.kind.value, f"I'm already {'using' if on else 'leaving out'} {spec.name}.")
    key = f"shop:{spec.id}"
    changes.settings_before.setdefault(key, choices.stored(session, key))
    shops.set_enabled(session, spec.id, on, commit=False)
    plan = f"{'use' if on else 'stop using'} {spec.name} for prices"
    message = f"{'Now comparing prices on' if on else 'Stopped checking'} {spec.name}."
    if on and not shops.app(spec.id).signed_in():
        message += " It still needs a sign-in before I can see its prices."
    return Done(action.kind.value, message, True, plan=plan)


def _subject(session: Session, action: Action, changes: Changes) -> Optional[Person]:
    """Whose taste it is. "me" from an unknown speaker (the shared screen) means the home."""
    if not action.person:
        return None
    if action.person.strip().lower() in _ME and changes.speaker_id is None:
        if changes.unsure:  # someone's voice, not sure whose: ask rather than make it the home's
            raise NeedSpeaker("Whose taste is that? Say the name, for example \"Raj likes Amul\".")
        return None
    return _person(session, action.person, changes)


def _who_words(person: Optional[Person], changes: Changes) -> tuple[str, bool]:
    """("you", True) for the speaker, else the name or "everyone"."""
    if person is not None and person.id == changes.speaker_id:
        return "you", True
    return (people_names.called(person) if person else "everyone"), False


def _old_one(session: Session, product: Product) -> Optional[Product]:
    """"The old one": what was bought before this, in the same category."""
    if not product.category:
        return None
    best = None
    for lot in session.exec(select(StockLot).order_by(col(StockLot.purchased_at).desc())).all():
        other = session.get(Product, lot.product_id)
        if other is not None and other.id != product.id and (other.category or "") == product.category:
            best = other
            break
    return best


def _better_than(session: Session, said: Optional[str], product: Optional[Product]) -> tuple[Optional[int], Optional[str]]:
    if not said:
        return None, None
    if said.lower() in ("the old one", "old one", "the old", "old", "purana", "purana wala", "pehle wala",
                        "the previous one", "the last one") and product is not None:
        old = _old_one(session, product)
        return (old.id, None) if old else (None, None)
    other = resolve(session, Action(kind=ActionKind.like, name=said))
    if other is not None and (product is None or other.id != product.id):
        return other.id, None
    return None, said


def _answer_questions(session: Session, product: Optional[Product], pref: Preference, changes: Changes) -> None:
    from app.prefs.service import answer_question
    if product is None:
        return
    for question in session.exec(select(TasteQuestion).where(TasteQuestion.product_id == product.id,
                                                             col(TasteQuestion.answered_at).is_(None))).all():
        answer_question(session, question, pref)
        changes.questions_answered.append(question.id)


def _like(session: Session, action: Action, changes: Changes) -> Done:
    from app.prefs.service import LIKINGS, save_preference
    if action.liking is None:
        raise NeedMore(f"Do you like {_said(action)} or not?")
    person = _subject(session, action, changes)
    product = resolve(session, action) if (action.product_id or action.name) else None
    brand = action.brand
    if product is not None and brand and (product.brand or "").lower() != brand.lower():
        product = None  # a brand we haven't bought: about the brand
    if product is not None:
        brand = None
    category = action.category if product is None and not brand else None
    if product is None and not brand and not category:
        raise NeedMore(f"Which product or brand do you mean by {_said(action)}?")
    worse_id, worse_brand = _better_than(session, action.better_than, product)
    pref, replaced = save_preference(session, liking=action.liking, person_id=person.id if person else None,
                                     product_id=product.id if product else None, brand=brand, category=category,
                                     note=action.note, replaces_product_id=worse_id, replaces_brand=worse_brand,
                                     source="voice")
    changes.preferences_created.append(pref.id)
    changes.preferences_before += [{k: v for k, v in old.model_dump(mode="json").items() if k != "id"}
                                   for old in replaced]
    _answer_questions(session, product, pref, changes)
    who, you = _who_words(person, changes)
    verb = LIKINGS[action.liking]
    if you:
        verb = {"hates": "hate", "doesn't like": "don't like", "likes": "like", "loves": "love"}[verb]
    elif person is None and action.liking == -1:
        who, verb = "nobody here", "likes"  # not "everyone doesn't like"
    about = display_name(product) if product else (brand or category)
    note = f" ({pref.note})" if pref.note else ""
    over = ""
    if worse_id and (worse := session.get(Product, worse_id)):
        over = f", more than {display_name(worse)}"
    elif worse_brand:
        over = f", more than {worse_brand}"
    return Done(action.kind.value, f"Noted: {who} {verb} {about}{over}{note}.", True,
                product_id=product.id if product else None, product=about,
                plan=f"note that {who} {verb} {about}", expected=True)


def _taste_row(changes: Changes, row, replaced: list) -> None:
    changes.taste_created.append([type(row).__name__, row.id])
    changes.taste_before += [[type(old).__name__, old.model_dump(mode="json")] for old in replaced]


def _rule_words(rule: str, strict: bool, who: str, you: bool) -> str:
    be = "are" if you else "is"
    whom = "anyone" if who == "everyone" else who
    if rule.startswith("avoid:"):
        what = rule.split(":", 1)[1]
        return f"{who} {be} allergic to {what}" if strict else f"no {what} for {whom}"
    if rule == "eggless":
        return f"no eggs for {whom}"
    return f"{who} {be} {rule}"


def _set_diet(session: Session, action: Action, changes: Changes) -> Done:
    from app.prefs.service import PreferenceError, normal_rule, save_rule
    if not action.name:
        raise NeedMore("Which diet or allergy? For example vegetarian, or allergic to peanuts.")
    try:
        rule = normal_rule(action.name)
    except PreferenceError as exc:
        raise NeedMore(str(exc)) from exc
    person = _subject(session, action, changes)
    who, you = _who_words(person, changes)
    person_id = person.id if person else None
    if action.enabled is False:
        rows = [r for r in session.exec(select(DietRule).where(DietRule.rule == rule)).all() if r.person_id == person_id]
        if not rows:
            return Done(action.kind.value, f"I have no such rule for {'you' if you else who}.")
        for row in rows:
            changes.taste_before.append(["DietRule", row.model_dump(mode="json")])
            session.delete(row)
        words = _rule_words(rule, rows[0].strict, who, you)
        return Done(action.kind.value, f"Removed: {words}.", True, plan=f"forget that {words}")
    strict = bool(action.strict)
    row, replaced = save_rule(session, rule=rule, person_id=person_id, strict=strict, note=action.note,
                              source="voice")
    _taste_row(changes, row, replaced)
    words = _rule_words(rule, strict, who, you)
    then = (" I'll only pick things I can confirm are safe." if strict
            else " I won't pick anything that breaks it.")
    plan = f"note: {words}" if words.startswith("no ") else f"note that {words}"  # not "note that no eggs for you"
    return Done(action.kind.value, f"Noted: {words}.{then}", True, plan=plan)


def _want_quality(session: Session, action: Action, changes: Changes) -> Done:
    from app.prefs.service import save_quality
    if not action.name:
        raise NeedMore("Which quality? For example low sugar or organic.")
    quality = " ".join(action.name.lower().replace("-", " ").split())
    person = _subject(session, action, changes)
    who, you = _who_words(person, changes)
    person_id = person.id if person else None
    where = f" in {action.category}" if action.category else ""
    if action.enabled is False:
        rows = [q for q in session.exec(select(QualityWant).where(QualityWant.quality == quality)).all()
                if q.person_id == person_id]
        if not rows:
            return Done(action.kind.value, f"I had nothing saved about {quality}.")
        for row in rows:
            changes.taste_before.append(["QualityWant", row.model_dump(mode="json")])
            session.delete(row)
        return Done(action.kind.value, f"Forgot about {quality}.", True, plan=f"forget about {quality}",
                    expected=True)
    want = -1 if (action.liking or 1) < 0 else 1
    row, replaced = save_quality(session, quality=quality, want=want, person_id=person_id,
                                 category=action.category, source="voice")
    _taste_row(changes, row, replaced)
    verb = ("look" if you else "looks") + " for" if want > 0 else ("avoid" if you else "avoids")
    return Done(action.kind.value, f"Noted: {who} {verb} {quality}{where}.", True,
                plan=f"note that {who} {verb} {quality}{where}", expected=True)


_STYLE_WORDS = {"cheapest": "the cheapest {c}", "best": "the best {c}", "balanced": "a balance of price and quality for {c}"}


def _set_budget(session: Session, action: Action, changes: Changes) -> Done:
    from app.prefs.service import save_style
    if not action.style:
        raise NeedMore("Should I get the cheapest, the best, or a balance?")
    if not action.category:
        raise NeedMore(f"For which kind of things should I get the {action.style}?")
    person = _subject(session, action, changes)
    row, replaced = save_style(session, category=action.category, style=action.style,
                               person_id=person.id if person else None, source="voice")
    _taste_row(changes, row, replaced)
    words = _STYLE_WORDS[action.style].format(c=action.category)
    return Done(action.kind.value, f"Noted: {words} from now on.", True, plan=f"get {words}", expected=True)


def _forget_pref(session: Session, action: Action, changes: Changes) -> Done:
    from app.prefs.score import words as taste_words
    from app.prefs.service import PreferenceError, normal_rule
    said = taste_words(f"{action.brand or ''} {action.name or ''}")
    if not said:
        raise NeedMore("What should I forget?")
    person = _subject(session, action, changes)
    scope = (lambda pid: pid == person.id) if person else (lambda pid: True)
    product = resolve(session, action) if action.name else None
    forgotten = []
    for pref in session.exec(select(Preference)).all():
        if not scope(pref.person_id):
            continue
        about = session.get(Product, pref.product_id) if pref.product_id else None
        names = taste_words(f"{about.brand or ''} {about.name}") if about else taste_words(pref.brand or pref.category)
        if (product is not None and pref.product_id == product.id) or (names and names <= said) or (
                names and said <= names):
            forgotten.append(("pref", pref, display_name(about) if about else (pref.brand or pref.category)))
    try:
        rule = normal_rule(" ".join(sorted(said)))
    except PreferenceError:
        rule = None
    for row in session.exec(select(DietRule)).all():
        if scope(row.person_id) and (row.rule == rule or taste_words(row.rule.replace("avoid:", "")) <= said):
            forgotten.append(("DietRule", row, row.rule.replace("avoid:", "")))
    for row in session.exec(select(QualityWant)).all():
        if scope(row.person_id) and taste_words(row.quality) <= said:
            forgotten.append(("QualityWant", row, row.quality))
    for row in session.exec(select(PersonFact)).all():
        known = taste_words(row.fact)
        if scope(row.person_id) and known and (known <= said or said <= known):
            forgotten.append(("PersonFact", row, row.fact))
    if not forgotten:
        return Done(action.kind.value, f"I have nothing saved about {_said(action)}.")
    for kind, row, _ in forgotten:
        if kind == "pref":
            changes.preferences_before.append({k: v for k, v in row.model_dump(mode="json").items() if k != "id"})
        else:
            changes.taste_before.append([kind, row.model_dump(mode="json")])
        session.delete(row)
    what = _and(list(dict.fromkeys(name for _, _, name in forgotten)))
    return Done(action.kind.value, f"Forgot what I knew about {what}.", True, plan=f"forget what I know about {what}")


def _ask_prefs(session: Session, action: Action, changes: Changes) -> Done:
    from app.context.builder import preference_lines
    person = _subject(session, action, changes)
    sign = None if action.liking is None else (1 if action.liking > 0 else -1)
    lines = preference_lines(session, person.id if person else None, max_chars=360, sign=sign,
                             speaker_id=changes.speaker_id)
    who, _ = _who_words(person, changes)
    if not lines:
        return Done(action.kind.value, f"I don't know {'your' if who == 'you' else who + chr(39) + 's'} tastes yet."
                    if who != "everyone" else "I don't know anyone's tastes yet.")
    return Done(action.kind.value, " ".join(lines))


def _ask_why(session: Session, action: Action, changes: Changes) -> Done:
    from app.shops.plan import why
    speaker = session.get(Person, changes.speaker_id) if changes.speaker_id is not None else None
    return Done(action.kind.value, why(session, f"{action.brand or ''} {action.name or ''}".strip(),
                                       speaker.name if speaker else None))


FACT_TOPICS = ("work", "routine", "food", "drink", "cooking", "hobby", "health", "other")


def _note_fact(session: Session, action: Action, changes: Changes) -> Done:
    """Something about someone that isn't a taste: "college till 5 on weekdays", "plays badminton"."""
    fact = " ".join((action.note or action.name or "").split()).rstrip(".")
    if not fact:
        raise NeedMore("What should I remember?")
    person = _person(session, action.person or "me", changes)
    topic = action.category if action.category in FACT_TOPICS else "other"
    same = session.exec(select(PersonFact).where(PersonFact.person_id == person.id,
                                                 func.lower(PersonFact.fact) == fact.lower())).first()
    if same is not None:
        return Done(action.kind.value, f"I already know that about {people_names.called(person)}.")
    row = PersonFact(person_id=person.id, topic=topic, fact=fact[:200], chat_id=changes.chat_id,
                     source="chat" if changes.chat_id else "voice")
    session.add(row)
    session.flush()
    _taste_row(changes, row, [])
    who, you = _who_words(person, changes)
    about = "you" if you else people_names.called(person)
    return Done(action.kind.value, f"Noted about {about}: {fact}.", True,
                plan=f"remember about {about}: {fact}", expected=True)


def _get_to_know(session: Session, action: Action, changes: Changes) -> Done:
    """Start the getting-to-know chat (app.profile.chat starts it once this is done)."""
    said = action.person or "me"
    if said.strip().lower() in _ME and changes.speaker_id is None:
        raise NeedSpeaker("Who should I get to know? Say \"get to know Raj\", with the name.")
    person = _person(session, said, changes)
    return Done(action.kind.value, "", person_id=person.id)


def _ask_people(session: Session, action: Action, changes: Changes) -> Done:
    everyone = session.exec(select(Person).order_by(Person.first_name, Person.name)).all()
    if not everyone:
        return Done(action.kind.value, "Nobody is in the household yet. Say \"add\" and a full name to add someone.")
    names = [people_names.called(p) for p in everyone]
    if len(names) == 1:
        return Done(action.kind.value, f"Just {names[0]} lives here.")
    return Done(action.kind.value, f"{_and(names)} live here, {len(names)} people.")


def _clear_stock(session: Session, action: Action, changes: Changes) -> Done:
    """Everything out of the stock (not counted as use). Always asked about first."""
    products = session.exec(select(Product).where(col(Product.id).in_(
        select(StockLot.product_id).where(col(StockLot.finished_at).is_(None))))).all()
    products = [p for p in products if _active_lots(session, p)]
    if not products:
        return Done(action.kind.value, "The stock is already empty.")
    for product in products:
        changes.remember_lots(session, product)
        remove_stock(session, product, _active_lots(session, product), None, person_id=changes.speaker_id,
                     note="voice", commit=False)
    what = f"all {len(products)} things" if len(products) > 1 else display_name(products[0])
    return Done(action.kind.value, f"Removed everything from the stock ({what}).", True,
                plan="empty the whole stock", check=f"This removes {what} from the stock.")


TALK_KINDS = ("greeting", "chat", "question")
# Said only when her own reply fails (app.persona), so never "Sorry, I can't do that yet."
FALLBACK = {"greeting": "Haan, bolo? I'm here.", "chat": "My brain's lagging a bit, say that again?",
            "question": "My brain's lagging a bit, ask me again?"}
NOT_CAUGHT = "Sorry, I didn't catch that. Say it again?"


def _talk(session: Session, action: Action, changes: Changes) -> Done:
    note = (action.note or "").strip().lower()
    kind = next((k for k in TALK_KINDS if note == k), None)
    if kind is None:  # the model put their words there instead: a question if it asks one
        kind = "question" if "?" in note else "chat"
    return Done(action.kind.value, FALLBACK[kind], talk=kind)


def _cant_do(session: Session, action: Action, changes: Changes) -> Done:
    reason = (action.note or "").strip().rstrip(".")
    return Done(action.kind.value, f"{_cap(reason)}." if reason else "I can't do that yet.", talk="cant_do")


NO_MUSIC = "I can't play music from here"
MUSIC_KINDS = ("song", "artist", "album", "playlist")
MUSIC_CONTROLS = {"pause": "Okay, music off.", "resume": "Music's back on.", "next": "Next one.",
                  "previous": "Going back one.", "louder": "A bit louder.", "quieter": "A bit quieter."}


def _play_music(session: Session, action: Action, changes: Changes) -> Done:
    """The HMI has the player, so it finds and plays this. The reply doesn't promise that it was found."""
    if not changes.music:
        return Done(action.kind.value, f"{NO_MUSIC}.", talk="cant_do")
    if not action.name:
        return Done(action.kind.value, "Okay, music on.", music={"do": "resume"})
    kind = action.category if action.category in MUSIC_KINDS else None
    return Done(action.kind.value, f"Okay, {action.name}.", music={
        "do": "play", "name": action.name, "artist": action.brand, "kind": kind, "mine": action.person == "me"})


def _control_music(session: Session, action: Action, changes: Changes) -> Done:
    if not changes.music:
        return Done(action.kind.value, f"{NO_MUSIC}.", talk="cant_do")
    press = (action.name or "").lower()
    if press == "volume" and action.amount is not None:
        level = round(min(max(action.amount, 0), 100))
        return Done(action.kind.value, f"Volume {level}.", music={"do": "volume", "level": level})
    if press not in MUSIC_CONTROLS:
        return Done(action.kind.value, "What should I do with the music?", talk="unclear")
    return Done(action.kind.value, MUSIC_CONTROLS[press], music={"do": press})


def _unclear(session: Session, action: Action, changes: Changes) -> Done:
    ask = (action.note or "").strip()
    if ask and not ask.endswith("?"):
        ask += "?"
    return Done(action.kind.value, f"Sorry, I missed part of that. {_cap(ask)}" if ask else NOT_CAUGHT,
                talk="unclear")


def _weather(session: Session, action: Action, changes: Changes) -> Done:
    from app.lookup import Unavailable
    from app.lookup import weather
    if not get_settings().lookups:
        return Done(action.kind.value, "I can't check the weather yet.", talk="cant_do")
    place = action.name or weather.home_place(session)
    try:
        line = weather.report(place, weather.day_offset(action.period_days))
    except weather.NotFound:
        return Done(action.kind.value, f"I couldn't find a place called {place}.", talk="weather")
    except Unavailable:
        return Done(action.kind.value, "I couldn't check the weather just now.", talk="weather")
    return Done(action.kind.value, line, talk="weather", facts=line)


def _look_up(session: Session, action: Action, changes: Changes) -> Done:
    from app.lookup import Unavailable
    from app.lookup import wiki
    topic = action.name or action.note or ""
    if not get_settings().lookups or not topic:
        return Done(action.kind.value, FALLBACK["question"], talk="question")
    try:
        found = wiki.summary(topic)
    except Unavailable:
        return Done(action.kind.value, f"I couldn't look up {topic} just now.", talk="look_up")
    if found is None:
        return Done(action.kind.value, f"I couldn't find anything about {topic}.", talk="look_up")
    title, text = found
    first = re.split(r"(?<=[.!?])\s+", text)[0]
    return Done(action.kind.value, first, talk="look_up", facts=f"{title}: {text}")


# ---------- reminders and the morning summary (app.planner) ----------

def _whom(session: Session, action: Action, changes: Changes, ask: str) -> Optional[Person]:
    """Whom a reminder or summary is for: "me" (or nobody said) is the speaker, a name is them.
    None when nobody is known: everyone's, or `ask` raised when "me" was said from the screen."""
    said = (action.person or "").strip()
    if not said or said.lower() in _ME:
        if changes.speaker_id is not None:
            return session.get(Person, changes.speaker_id)
        if said and ask:
            raise NeedSpeaker(ask)
        if said and changes.unsure:  # "what's my day?": theirs, once she knows who
            raise NeedSpeaker("Who is asking? Say the name.")
        return None
    return _person(session, said, changes)


def _for_words(person: Optional[Person], changes: Changes) -> str:
    """'you', 'Raj' or 'everyone'."""
    if person is None:
        return "everyone"
    return "you" if person.id == changes.speaker_id else people_names.first_name(person)


def _remind(session: Session, action: Action, changes: Changes) -> Done:
    from app.planner import reminders as plan
    what = " ".join((action.name or action.note or "").split()).rstrip(".")
    for lead in ("to ", "me to ", "remind me to "):
        what = what[len(lead):] if what.lower().startswith(lead) else what
    if not what:
        raise NeedMore("What should I remind you about?")
    what = re.sub(r"\b(my|myself)\b", lambda m: {"my": "your", "myself": "yourself"}[m.group(1).lower()], what,
                  flags=re.I)  # "take my vitamins" is said to them: "take your vitamins"
    said = (action.person or "").strip()
    if said.lower() in _ME and changes.speaker_id is None:
        raise NeedSpeaker(f"Who should I remind to {what}? Say the name, for example \"remind Raj to {what}\".")
    person = _person(session, said, changes) if said else None
    if not action.when:
        raise NeedMore(f"When should I remind {_for_words(person, changes)} to {what}?")
    at = plan.now()
    due = plan.parse_when(action.when, at)
    if due is None:
        raise NeedMore(f"When should I remind {_for_words(person, changes)} to {what}?")
    if (due.hour, due.minute) == (at.hour, at.minute) and due.date() != at.date():
        due = due.replace(hour=plan.DEFAULT_HOUR, minute=0)  # a day without a time: the model copied "now"
    repeat = plan.valid_repeat(action.repeat) or "none"
    anchor = due.day if repeat in ("monthly", "yearly") else None
    if anchor is None and due <= at and at - due < timedelta(days=1):
        due += timedelta(days=1)  # "at 6" said at 7 pm: tomorrow at 6
    while repeat != "none" and due <= at:  # "every month on the 5th", said on the 20th
        due = plan.following(due, repeat, anchor)
    if due <= at:
        raise NeedMore(f"That time has passed. When should I remind {_for_words(person, changes)}?")
    due = plan.on_a_repeat_day(due, repeat)
    reminder = Reminder(person_id=person.id if person else None, text=what[:200], due_at=as_utc(due),
                        repeat=repeat, anchor_day=anchor,
                        important=bool(action.strict), created_by=changes.speaker_id)
    session.add(reminder)
    session.flush()
    changes.reminders_created.append(reminder.id)
    when = plan.words_for(reminder, at)
    who = _for_words(person, changes)
    keep = ", and keep asking until it's done" if reminder.important else ""
    return Done(action.kind.value, f"I'll remind {who} to {what} {when}{keep}.", True,
                plan=f"remind {who} to {what} {when}{keep}")


def _reminders_of(session: Session, action: Action, changes: Changes) -> tuple[Optional[Person], list[Reminder]]:
    """The open reminders asked about: someone's (and everyone's), or all when nobody is known."""
    from app.planner import reminders as plan
    person = _whom(session, action, changes, "")
    return person, plan.open_reminders(session, person.id if person else None)


def _ask_reminders(session: Session, action: Action, changes: Changes) -> Done:
    from app.planner import reminders as plan
    from app.planner.summary import for_someone
    person, open_ones = _reminders_of(session, action, changes)
    you = person is not None and person.id == changes.speaker_id
    whose = "you" if you or person is None else people_names.first_name(person)
    if not open_ones:
        return Done(action.kind.value, f"No reminders for {whose}." if person else "There are no reminders.")
    at = plan.now()
    items = [f"{r.text} {plan.words_for(r, at)}{for_someone(session, r, person)}"
             + (" (not done yet)" if r.status == plan.SAID else "") for r in open_ones]
    head = ("Your reminders" if you else f"{whose}'s reminders") if person else "Reminders"
    return Done(action.kind.value, f"{head}: {_names(items)}.")


def _remember_reminder(changes: Changes, reminder: Reminder) -> None:
    changes.reminders_before.setdefault(str(reminder.id), {
        "status": reminder.status, "due_at": _iso(reminder.due_at), "words": reminder.words, "text": reminder.text,
        "repeat": reminder.repeat, "anchor_day": reminder.anchor_day, "nags": reminder.nags,
        "nag_at": _iso(reminder.nag_at), "told_at": _iso(reminder.told_at)})


def _find_reminder(session: Session, action: Action, changes: Changes, nothing: str,
                   just_said: bool = False) -> Reminder:
    """The reminder meant: matched by its words, or (with nothing said, `just_said`) the one SARA
    just gave, or the only one."""
    _, open_ones = _reminders_of(session, action, changes)
    said = _words(action.name or "")
    last = _just_announced(session, changes.speaker_id) if just_said else None
    if last is not None and not said:
        return last
    if last is not None and last not in open_ones:  # said already, so no longer open
        open_ones = open_ones + [last]
    if not open_ones:
        raise NeedMore(nothing)

    def score(reminder: Reminder) -> float:
        words = _words(reminder.text)
        return sum(1 for w in said if any(w == x or _close(w, x) for x in words))

    best = max((score(r) for r in open_ones), default=0)
    found = [r for r in open_ones if score(r) == best] if best else []
    if len(open_ones) == 1 and not said:
        found = open_ones
    if not found:
        raise NeedMore(f"Which reminder? {_cap(_names([r.text for r in open_ones]))}?")
    if len(found) > 1:
        raise NeedMore(f"Which one: {_and([r.text for r in found])}?")
    return found[0]


JUST_SAID_MINUTES = 30


def _just_announced(session: Session, speaker_id: Optional[int] = None) -> Optional[Reminder]:
    """The reminder SARA said on her own in the last half hour (app.api.announcements), if any:
    the speaker's or everyone's, when the speaker is known."""
    since = utcnow() - timedelta(minutes=JUST_SAID_MINUTES)
    for row in session.exec(select(VoiceCommand).where(VoiceCommand.source == "announcement")
                            .order_by(col(VoiceCommand.id).desc()).limit(5)).all():
        if as_utc(row.created_at) < since:
            break
        note = next((a.get("note") for a in json.loads(row.actions or "[]")), "") or ""
        if re.fullmatch(r"r\d+", note):
            reminder = session.get(Reminder, int(note[1:]))
            if reminder is not None and (speaker_id is None or reminder.person_id in (None, speaker_id)):
                return reminder
    return None


def _forget_reminder(session: Session, action: Action, changes: Changes) -> Done:
    from app.planner import reminders as plan
    reminder = _find_reminder(session, action, changes, "There are no reminders to cancel.",
                              just_said=bool(action.enabled))
    _remember_reminder(changes, reminder)
    if action.enabled:  # "I've called mom", "le li": done (a repeating one comes back next time)
        plan.done(session, reminder)
        session.flush()
        message = (f"Done. I'll remind you again {plan.words_for(reminder)}." if reminder.repeat != "none"
                   else f"Nice, {reminder.text} is done.")
        return Done(action.kind.value, message, True, plan=f"mark \"{reminder.text}\" done", expected=True)
    reminder.status, reminder.nag_at = plan.CANCELLED, None
    session.add(reminder)
    session.flush()
    return Done(action.kind.value, f"Cancelled the reminder to {reminder.text}.", True,
                plan=f"cancel the reminder to {reminder.text}")


def _snooze(session: Session, action: Action, changes: Changes) -> Done:
    """"Baad mein", "10 minute baad": the reminder just given (or the one named) comes back later."""
    from app.planner import reminders as plan
    reminder = _find_reminder(session, action, changes, "Which reminder should I give you later?", just_said=True)
    at = plan.now()
    until = plan.parse_when(action.when, at) if action.when else None
    if until is None or until <= at:
        until = at + plan.SNOOZE
    _remember_reminder(changes, reminder)
    copy = plan.snooze(session, reminder, until)
    session.flush()
    if copy is not None:
        changes.reminders_created.append(copy.id)
    when = plan.when_words(as_utc(until), at=at)
    return Done(action.kind.value, f"Okay, I'll remind you to {reminder.text} again {when}.", True,
                plan=f"remind you to {reminder.text} again {when}", expected=True)


def _change_reminder(session: Session, action: Action, changes: Changes) -> Done:
    """"Move the gym reminder to 8", "make it every day": a new time and/or repeat."""
    from app.planner import reminders as plan
    reminder = _find_reminder(session, action, changes, "There are no reminders to change.")
    repeat = plan.valid_repeat(action.repeat) if action.repeat else None
    if not action.when and repeat is None:
        raise NeedMore(f"What should I change the reminder to {reminder.text} to?")
    at = plan.now()
    _remember_reminder(changes, reminder)
    if action.when:
        due = plan.parse_when(action.when, at)
        if due is None or due <= at:
            raise NeedMore(f"When should the reminder to {reminder.text} be?")
        reminder.due_at, reminder.anchor_day = as_utc(due), None
    if repeat is not None:
        reminder.repeat = repeat
    due = plan.on_a_repeat_day(plan.local(reminder.due_at), reminder.repeat)
    reminder.due_at = as_utc(due)
    reminder.anchor_day = due.day if reminder.repeat in ("monthly", "yearly") else None
    reminder.status, reminder.words, reminder.nags, reminder.nag_at = plan.OPEN, None, 0, None
    session.add(reminder)
    session.flush()
    when = plan.words_for(reminder, at)
    return Done(action.kind.value, f"The reminder to {reminder.text} is now {when}.", True,
                plan=f"make the reminder to {reminder.text} {when}")


def _my_day(session: Session, action: Action, changes: Changes) -> Done:
    from app.planner import summary
    person = _whom(session, action, changes, "")
    lines = summary.facts(session, person, registry=changes.registry)
    details = "\n".join(lines)
    return Done(action.kind.value, summary.plain(person, lines), talk="summary", facts=details, details=details)


def _set_morning(session: Session, action: Action, changes: Changes) -> Done:
    from app.planner import reminders as plan
    from app.planner.summary import UNTIL_HOUR
    person = _whom(session, action, changes, "Whose morning summary? Say the name, for example \"Raj's "
                                             "morning summary from 7\".")
    if person is None:
        raise NeedMore("Whose morning summary? Say the name, for example \"Raj's morning summary from 7\".")
    who = _for_words(person, changes)
    whose = "your" if who == "you" else f"{who}'s"
    if action.enabled is False:
        value, message = None, f"No more morning summaries for {who}."
        step = f"stop {whose} morning summaries"
    else:
        value = plan.clock_of(action.when)
        if value is None:
            raise NeedMore(f"From what time should I give {whose} morning summary?")
        if int(value[:2]) >= UNTIL_HOUR:
            raise NeedMore("The morning summary is for mornings: what time before 12?")
        at = plan.now().replace(hour=int(value[:2]), minute=int(value[3:]))
        message = (f"I'll give {who} {'your' if who == 'you' else 'their'} morning summary the first time "
                   f"{'you talk' if who == 'you' else 'they talk'} to me after {plan.time_words(at)}.")
        step = message.removeprefix("I'll ").rstrip(".")
    if person.morning_at == value:
        return Done(action.kind.value, "It's already set like that.")
    changes.people_before.setdefault(str(person.id), {"morning_at": person.morning_at})
    person.morning_at = value
    session.add(person)
    session.flush()
    return Done(action.kind.value, message, True, plan=step, expected=True)


def _nothing_waiting(session: Session, action: Action, changes: Changes) -> Done:
    """A yes or no with no question of hers waiting. Right after she asked whether an important
    reminder is done ("Is it done?"), "haan le li" is a yes to that: it's done."""
    from app.planner import reminders as plan
    asked = _just_announced(session, changes.speaker_id) if action.kind == ActionKind.confirm else None
    if asked is not None and asked.status == plan.SAID and asked.nag_at is not None:
        return _forget_reminder(session, Action(kind=ActionKind.forget_reminder, enabled=True), changes)
    return Done(action.kind.value, "There's nothing waiting for a yes or no.")


# ---------- cooking (app.meals) ----------

def _meal_eaters(session: Session, action: Action, changes: Changes):
    """Who the food is for: one person when said ("for me"), else everyone at home."""
    from app import meals
    person = None
    if action.person:
        try:
            person = _person(session, action.person, changes)
        except NeedMore:  # "me" from a voice she doesn't know: cook for everyone
            person = None
    return meals.eaters(session, person, action.amount, changes.speaker_id)


def _day_of(when: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat((when or "")[:10])
    except ValueError:
        return None


def _to_list(needs, dish_name: str, notes: Optional[list] = None) -> list[Action]:
    from app import meals
    actions = []
    for i, need in enumerate(needs):
        note = ", ".join(x for x in (meals.note_for_list(need, dish_name), notes[i] if notes else None) if x)
        actions.append(Action(kind=ActionKind.list_add, product_id=need.product.id if need.product else None,
                              name=need.ingredient.name, note=note or None))
    return actions


def _meal_talk(action: Action, message: str, details: Optional[str] = None) -> Done:
    return Done(action.kind.value, message, talk="meal", facts=details or message, details=details)


def _meal_ideas(session: Session, action: Action, changes: Changes) -> Done:
    from app import meals
    who = _meal_eaters(session, action, changes)
    meal = meals.meal_of(action.category)
    try:
        found = meals.ideas(session, changes.registry, who, meal, action.note)
    except meals.Unavailable as exc:
        return _meal_talk(action, str(exc))
    if not found:
        return _meal_talk(action, "I couldn't find a dish that fits from what's at home.")
    best, others = found[0], found[1:]
    minutes = f" (about {best.dish.minutes} minutes)" if best.dish.minutes else ""
    message = _join([f"For {meal} you could make {best.name}{minutes}.", meals.words(best),
                     f"Or {_and([c.name for c in others])}." if others else ""])
    return _meal_talk(action, message, "\n".join(meals.line(c) for c in found))


def _meal_check(session: Session, action: Action, changes: Changes) -> Done:
    from app import meals
    if not action.name:
        raise NeedMore("Which dish do you want to make?")
    who = _meal_eaters(session, action, changes)
    try:
        found = meals.dish(session, changes.registry, action.name, who)
    except meals.Unavailable as exc:
        return _meal_talk(action, str(exc))
    message, buy = meals.words(found), found.to_buy()
    if not buy:
        return _meal_talk(action, message, meals.line(found))
    return Done(action.kind.value, message, details=meals.line(found), then=_to_list(buy, found.name))


def _recipe(session: Session, action: Action, changes: Changes) -> Done:
    from app import meals
    if not action.name:
        raise NeedMore('Which dish? Say, for example, "how do I make rajma?"')
    who = _meal_eaters(session, action, changes)
    try:
        found = meals.dish(session, changes.registry, action.name, who, steps=True)
    except meals.Unavailable as exc:
        return _meal_talk(action, str(exc))
    minutes = f", about {found.dish.minutes} minutes" if found.dish.minutes else ""
    first = f"First, {found.dish.steps[0][0].lower()}{found.dish.steps[0][1:]}" if found.dish.steps else ""
    message = _join([f"Here's {found.name} for {found.servings}{minutes}.", meals.words(found),
                     first.rstrip(".") + "." if first else "", "The rest is on the screen."])
    return _meal_talk(action, message, meals.recipe_text(found))


def _cooked(session: Session, action: Action, changes: Changes) -> Done:
    """"We made rajma": what it used comes out of the stock (asked about like any change)."""
    from app import meals
    from app.meals import plan
    from app.planner.reminders import now
    if not action.name:
        raise NeedMore("What did you make?")
    who = _meal_eaters(session, action, changes)
    try:
        found = meals.dish(session, changes.registry, action.name, who)
    except meals.Unavailable as exc:
        return _meal_talk(action, str(exc))
    then = []
    for need in found.have + found.short:
        amount = min(need.need, need.left) if need.product is not None and need.need else 0
        if amount > 0:
            then.append(Action(kind=ActionKind.use, product_id=need.product.id, name=display_name(need.product),
                               amount=round(amount, 1), unit=need.product.base_unit.value))
    if not then:
        return Done(action.kind.value, f"Nice! Nothing in the stock was used for {found.name}, so nothing "
                                       "to take out.")
    planned = plan.cooked_today(session, found.name, now().date(), who.person.id if who.person else None)
    if planned is not None:
        then.append(Action(kind=ActionKind.meal_done, product_id=planned.id))
    return Done(action.kind.value, "", then=then)


def _meal_done(session: Session, action: Action, changes: Changes) -> Done:
    """A planned meal was cooked (the row's id is in product_id)."""
    from app.meals import plan
    row = session.get(MealPlan, action.product_id) if action.product_id is not None else None
    if row is None or row.status == plan.COOKED:
        return Done(action.kind.value, "")
    changes.meals_before.setdefault(str(row.id), {"status": row.status})
    plan.mark(session, row, plan.COOKED)
    session.flush()
    return Done(action.kind.value, "", True, expected=True)


def _plan_meals(session: Session, action: Action, changes: Changes) -> Done:
    """A few days of meals, saved straight away; what they need from the shop is asked about."""
    from app import meals
    from app.meals import plan
    from app.planner.reminders import now
    who = _meal_eaters(session, action, changes)
    chosen = [m for m in meals.MEALS if m in (action.category or "").lower()] or ["dinner"]
    at = now()
    start = at.date() + timedelta(days=1 if at.hour >= 20 else 0)
    try:
        planned = plan.make(session, changes.registry, who, start, int(action.period_days or 7), chosen)
    except meals.Unavailable as exc:
        return _meal_talk(action, str(exc))
    today = at.date()

    def when(item) -> str:
        return plan.day_words(item.row.day, today) + ("" if len(chosen) == 1 else f" {item.row.meal}")

    details = "\n".join(f"{when(p)[0].upper()}{when(p)[1:]}: {meals.line(p.checked)}" for p in planned)
    message = f"Here's the plan: {_and([f'{when(p)} {p.row.dish}' for p in planned])}."
    buy = plan.shopping(session, planned, today)
    if not buy:
        return _meal_talk(action, message + " You've got what it all needs.", details)
    return Done(action.kind.value, message, details=details,
                then=_to_list([b.need for b in buy], "", [b.note for b in buy]))


def _ask_meal_plan(session: Session, action: Action, changes: Changes) -> Done:
    from app import meals
    from app.meals import plan
    from app.planner.reminders import now
    today = now().date()
    start = _day_of(action.when) or today
    days = max(1, min(int(action.period_days), plan.MAX_DAYS)) if action.period_days else (1 if action.when else 7)
    meal = meals.meal_of(action.category) if action.category else None
    found = plan.rows(session, start, days, changes.speaker_id, meal)
    if not found:
        any_plan = plan.rows(session, today, plan.MAX_DAYS, changes.speaker_id)
        return _meal_talk(action, "Nothing's planned then." if any_plan else
                          'There\'s no meal plan yet. Say "plan this week\'s dinners" and I\'ll make one.')
    lines, said = [], []
    for row in found:
        checked = plan.checked(session, row)
        when = f"{plan.whose_day(row.day, today)} {row.meal}"
        lines.append(f"{_cap(when)}: " + (meals.line(checked) if checked else row.dish))
        said.append(f"{when} is {row.dish}")
    if len(found) == 1:
        checked = plan.checked(session, found[0])
        message = _join([f"{_cap(said[0])}.", meals.words(checked) if checked else ""])
    else:
        message = f"Planned: {_and(said)}."
    return _meal_talk(action, message, "\n".join(lines))


def _change_meal(session: Session, action: Action, changes: Changes) -> Done:
    """Another dish for a planned meal, or skip it. Saved straight away, like the plan."""
    from app import meals
    from app.meals import plan
    from app.planner.reminders import now
    day = _day_of(action.when)
    if day is None:
        raise NeedMore('Which day\'s meal? Say, for example, "make Wednesday\'s dinner rajma".')
    who = _meal_eaters(session, action, changes)
    if action.category:
        meal = meals.meal_of(action.category)
    else:
        that_day = plan.rows(session, day, 1, who.person.id if who.person else None, everyone_too=False)
        meal = that_day[0].meal if len(that_day) == 1 else "dinner"
    whose = plan.whose_day(day, now().date())
    try:
        if action.enabled is False:
            plan.change(session, who, day, meal, None)
            return Done(action.kind.value, f"Okay, {whose} {meal} is off the plan.")
        if not action.name:
            raise NeedMore(f"What should {whose} {meal} be?")
        found = meals.dish(session, changes.registry, action.name, who)
        plan.change(session, who, day, meal, found)
    except meals.Unavailable as exc:
        return _meal_talk(action, str(exc))
    message = f"{_cap(whose)} {meal} is now {found.name}. {meals.words(found)}"
    buy = found.to_buy()
    if not buy:
        return Done(action.kind.value, message, details=meals.line(found))
    return Done(action.kind.value, message, details=meals.line(found), then=_to_list(buy, found.name))


_HANDLERS = {
    ActionKind.add_stock: _add_stock, ActionKind.use: _use, ActionKind.left: _set_left,
    ActionKind.finished: _finished, ActionKind.remove_stock: _remove_stock, ActionKind.list_add: _list_add, ActionKind.list_remove: _list_remove,
    ActionKind.ask_stock: _ask_stock, ActionKind.ask_list: _ask_list, ActionKind.ask_expiring: _ask_expiring,
    ActionKind.set_pack: _set_pack, ActionKind.set_routine: _set_routine, ActionKind.set_personal: _set_personal,
    ActionKind.set_warning: _set_warning, ActionKind.add_person: _add_person, ActionKind.ask_low: _ask_low,
    ActionKind.set_voice: _set_voice, ActionKind.set_model: _set_model,
    ActionKind.plan_shopping: _plan_shopping, ActionKind.set_app: _set_app, ActionKind.like: _like,
    ActionKind.set_diet: _set_diet, ActionKind.want_quality: _want_quality, ActionKind.set_budget: _set_budget,
    ActionKind.forget_pref: _forget_pref, ActionKind.ask_prefs: _ask_prefs, ActionKind.ask_why: _ask_why,
    ActionKind.note_fact: _note_fact, ActionKind.get_to_know: _get_to_know,
    ActionKind.confirm: _nothing_waiting, ActionKind.cancel: _nothing_waiting,
    ActionKind.ask_people: _ask_people, ActionKind.clear_stock: _clear_stock, ActionKind.talk: _talk,
    ActionKind.play_music: _play_music, ActionKind.control_music: _control_music,
    ActionKind.cant_do: _cant_do, ActionKind.unclear: _unclear, ActionKind.weather: _weather,
    ActionKind.look_up: _look_up, ActionKind.remind: _remind, ActionKind.ask_reminders: _ask_reminders,
    ActionKind.forget_reminder: _forget_reminder, ActionKind.my_day: _my_day, ActionKind.set_morning: _set_morning,
    ActionKind.snooze: _snooze, ActionKind.change_reminder: _change_reminder,
    ActionKind.meal_ideas: _meal_ideas, ActionKind.meal_check: _meal_check, ActionKind.recipe: _recipe,
    ActionKind.cooked: _cooked, ActionKind.meal_done: _meal_done, ActionKind.plan_meals: _plan_meals,
    ActionKind.ask_meal_plan: _ask_meal_plan, ActionKind.change_meal: _change_meal,
}
# they ask a model and keep what it said (committed), so they go before any change is tried
_MEALS = {ActionKind.meal_ideas, ActionKind.meal_check, ActionKind.recipe, ActionKind.cooked,
          ActionKind.plan_meals, ActionKind.ask_meal_plan, ActionKind.change_meal}


_QUESTIONS = {ActionKind.ask_stock, ActionKind.ask_list, ActionKind.ask_expiring, ActionKind.ask_low,
              ActionKind.plan_shopping, ActionKind.ask_prefs, ActionKind.ask_why, ActionKind.ask_people,
              ActionKind.weather, ActionKind.look_up, ActionKind.ask_reminders, ActionKind.my_day}


def _run(session: Session, actions: list[Action], changes: Changes,
         questions_first: bool = False) -> list[tuple[Action, Done]]:
    """Run the actions without committing. Undo goes first (it commits on its own); with
    questions_first, questions are answered before any change is tried, so a preview's answers
    describe what is really saved."""
    def order(action: Action) -> int:
        if action.kind == ActionKind.undo:
            return 0
        if action.kind == ActionKind.plan_shopping or action.kind in _MEALS:
            return 1  # always first: they keep what they fetched or were told (commits)
        return 1 if questions_first and action.kind in _QUESTIONS else 2

    results: list[tuple[Action, Done]] = []
    later: list[Action] = []

    def run(action: Action) -> None:
        if action.kind == ActionKind.undo:
            results.append((action, Done(action.kind.value, undo_last(session))))
            return
        handler = _HANDLERS.get(action.kind)
        if handler is None:
            return
        try:
            done = handler(session, action, changes)
        except NeedSpeaker as exc:  # raised before writing anything
            done = Done(action.kind.value, str(exc), needs_speaker=action)
        except NeedMore as exc:  # raised before writing anything
            done = Done(action.kind.value, str(exc))
        except (StockError, UnitError) as exc:
            done = Done(action.kind.value, f"Couldn't do that: {exc}")
        results.append((action, done))
        later.extend(done.then)

    for action in sorted(actions, key=order):
        run(action)
    for action in later:  # after everything else; theirs aren't run again
        run(action)
    return results


def _merge(actions: list[Action]) -> list[Action]:
    """The model sometimes splits one request in two ("soap is personal" and "the soap in stock is
    mine"): keep one set_personal per product, the one that says whose."""
    kept: list[Action] = []
    for action in actions:
        if action.kind == ActionKind.set_personal:
            same = next((i for i, k in enumerate(kept) if k.kind == action.kind and k.personal == action.personal
                         and (k.product_id, k.name) == (action.product_id, action.name)), None)
            if same is not None:
                if action.person and not kept[same].person:
                    kept[same] = action
                continue
        kept.append(action)
    return kept


_BUY = re.compile(r"^(?:buy|order|kharid\w*)\s+(?:some |more |the |a |an )?(.+)$", re.I)


def _with_shopping(actions: list[Action]) -> list[Action]:
    """"Remind me to buy milk at 6": milk goes on the shopping list too (the command model is told
    so; this catches it when it doesn't)."""
    if any(a.kind == ActionKind.list_add for a in actions):
        return actions
    extra = []
    for action in actions:
        found = _BUY.match((action.name or "").strip()) if action.kind == ActionKind.remind else None
        if found:
            extra.append(Action(kind=ActionKind.list_add, name=found.group(1).strip(" .")))
    return actions + extra


def _join(messages: list[str]) -> str:
    """The messages as one reply, each said once."""
    return " ".join(dict.fromkeys(m for m in messages if m))


def _finish_changes(session: Session, changes: Changes) -> None:
    touched = {int(k) for k in changes.lots_before} | set(changes.lots_created)
    if touched:
        changes.events_created = list(session.exec(select(StockEvent.id).where(
            StockEvent.id > changes.max_event_before, col(StockEvent.lot_id).in_(touched))).all())


_ADD_PLAN = re.compile(r"^add (.+) to the shopping list$")
_ADDED = re.compile(r"^Added (.+) to the shopping list\.$")
_USE_PLAN = re.compile(r"^use (.+)$")


def _grouped(parts: list[str], pattern: re.Pattern, build) -> list[str]:
    """Parts that say the same about different things, said once, where the first was: "add A to
    the shopping list", "add B to the shopping list" -> "add A and B to the shopping list"."""
    hits = [(i, m.group(1)) for i, m in ((i, pattern.match(p)) for i, p in enumerate(parts))
            if m and " and " not in m.group(1)]
    if len(hits) < 2:
        return parts
    skip = {i for i, _ in hits}
    return [build(_and([n for _, n in hits])) if i == hits[0][0] else p
            for i, p in enumerate(parts) if i == hits[0][0] or i not in skip]


_USED = re.compile(r"^Used (.+?); [^;]+ left\.$")


def _said_once(messages: list[str]) -> list[str]:
    """Several adds (or uses) said in one sentence: "Added A and B to the shopping list."""
    messages = _grouped(messages, _ADDED, lambda names: f"Added {names} to the shopping list.")
    return _grouped(messages, _USED, lambda names: f"Used {names}.")


def _question(done: list[Done]) -> str:
    plans = [d.plan for d in done if d.changed and d.plan]
    plans = _grouped(plans, _ADD_PLAN, lambda names: f"add {names} to the shopping list")
    plans = _grouped(plans, _USE_PLAN, lambda names: f"use {names}")
    return f"{_cap(_and(plans))}? {ASK_TO_CONFIRM}"


@dataclass
class Outcome:
    reply: str
    done: list[Done]
    command: VoiceCommand
    # when "no" is an answer rather than "cancel" (Done.ask): what each answer does, for buttons
    yes_means: Optional[str] = None  # "keep Juice as yours"
    no_means: Optional[str] = None  # "add Juice to the shared stock"
    language: Optional[str] = None  # what to say the reply in (the language spoken), when known
    chat_id: Optional[int] = None  # set when this answered a getting-to-know chat (app.profile.chat)
    chat_person_id: Optional[int] = None  # ...whose chat it is (the voice is kept as theirs)
    spoken: Optional[str] = None  # the reply already in the spoken language (app.persona), to say as it is
    talk: Optional[str] = None  # how SARA should answer when it is talk, not a change (Done.talk)
    facts: Optional[str] = None  # what a lookup found
    details: Optional[str] = None  # a fuller answer for the screen (app.persona), not spoken
    music: Optional[dict] = None  # what the HMI should play or press (Done.music)

    @property
    def pending(self) -> bool:
        return self.command.status == PENDING




def carry_out(session: Session, text: str, english: Optional[str], actions: list[Action], *,
              confirm: bool = True, source: str = "voice", model_id: Optional[str] = None,
              latency_ms: Optional[int] = None, speaker_id: Optional[int] = None, registry: Any = None,
              language: Optional[str] = None, shops: Any = None, chat_id: Optional[int] = None,
              unsure: bool = False, music: bool = False) -> Outcome:
    """Do what was asked, or (confirm=True) check it and ask before changing anything. Logged.
    Not every change is asked about: something running out on time is saved straight away, and
    something that looks wrong ("finished" much sooner than usual) is always asked about.
    `speaker_id`: who is speaking, when the device or request says; "my soap" is theirs."""
    changes = Changes(max_event_before=session.exec(select(func.max(StockEvent.id))).one() or 0,
                      speaker_id=speaker_id, registry=registry, shops=shops, chat_id=chat_id, unsure=unsure,
                      music=music)
    actions = _with_shopping(_merge(actions))
    results = _run(session, actions, changes, questions_first=confirm)
    if any(d.talk is None for _, d in results):  # something was done: chat around it isn't a reply of its own
        results = [(a, d) for a, d in results if d.talk not in ("greeting", "chat", "question", "unclear")]
    elif any(d.talk not in TALK_KINDS for _, d in results):  # "you're sweet, give me money": the can't-do
        results = [(a, d) for a, d in results if d.talk not in TALK_KINDS]
    done = [d for _, d in results]
    if not done:
        done.append(Done(ActionKind.unclear.value, NOT_CAUGHT if text else "", talk="unclear" if text else None))
    talks = [d for d in done if d.talk]
    talk = talks[0].talk if talks and len(talks) == len(done) else None
    facts = "\n".join(d.facts for d in done if d.facts) or None
    details = "\n".join(d.details for d in done if d.details) or None
    changing = [a for a, d in results if d.changed]
    checks = [d.check for _, d in results if d.changed and d.check]
    asks = [d for _, d in results if d.changed and d.ask]
    # ask when confirming and something is unexpected, or when something looks wrong or is unclear
    ask_first = bool(checks) or bool(asks) or (confirm and any(not d.expected for _, d in results if d.changed))
    command = VoiceCommand(source=source, text=text, english=english, language=language, model_id=model_id,
                           latency_ms=latency_ms,
                           actions=json.dumps([a.model_dump(mode="json") for a in actions]), person_id=speaker_id)
    yes_means = no_means = None
    if ask_first and changing:
        session.rollback()  # nothing is saved until "yes"
        answers = [d.message for d in done if not d.changed and d.message] + checks
        command.status = PENDING
        if asks:  # "Juice is shared by everyone. Should it be just yours?": no is an answer too
            pairs = [(a, d) for a, d in results if d.changed]
            command.pending_actions = _dump([d.if_yes if d.ask else a for a, d in pairs])
            command.if_no = _dump([d.if_no if d.ask else a for a, d in pairs])
            it = "them" if len(asks) > 1 else "it"
            whose = list(dict.fromkeys(d.whose for d in asks))
            keep_as = f"as {whose[0]}" if len(whose) == 1 else "as said"
            names = _and(list(dict.fromkeys(d.product for d in asks if d.product)))
            yes_means, no_means = f"keep {names} {keep_as}", f"add {names} to the shared stock"
            others = [d.plan for _, d in pairs if not d.ask and d.plan]
            also = [f"I'll also {_and(others)}."] if others else []
            command.reply = _join(answers + [d.ask for d in asks] + also
                                  + [f"Say yes to keep {it} {keep_as}, or no to share {it}."])
        else:
            command.pending_actions = _dump(changing)
            command.reply = _join(answers + [_question(done)])
        done = [Done(d.kind, d.plan or "", d.changed, d.product_id, d.product, d.plan) if d.changed else d
                for d in done]
    else:
        if not changing:
            session.rollback()  # nothing to keep (and nothing half-done from an action that asked back)
        _finish_changes(session, changes)
        command.status = DONE
        command.reply = _join(_said_once([d.message for d in done]))
        command.changed = bool(changing)
        command.changes = changes.to_json()
    session.add(command)
    session.commit()
    session.refresh(command)
    return Outcome(reply=command.reply, done=done, command=command, yes_means=yes_means, no_means=no_means,
                   language=language, talk=talk, facts=facts, details=details,
                   music=next((d.music for d in done if d.music), None))


# Only her name ("SARA", "Hey SARA"): answered at once, without a model
_ONLY_NAME = re.compile(r"^\W*(?:(?:hey|hi|ok|okay|oye)\W+)?(?:sara|saara|sarah|saaraa)\W*$", re.I)
NAME_ANSWERS = ("Haan, bolo?", "Yes? I'm listening.", "Bolo, kya chahiye?", "Hmm? I'm here, go on.")


def only_my_name(text: Optional[str]) -> bool:
    return bool(text) and bool(_ONLY_NAME.match(text.strip()))


def answer_my_name(session: Session, text: str, english: Optional[str], *, source: str = "voice",
                   speaker_id: Optional[int] = None, language: Optional[str] = None) -> Outcome:
    """"Haan, bolo?": a different short line each time, and the HMI keeps listening."""
    count = session.exec(select(func.count()).select_from(VoiceCommand)).one()
    command = VoiceCommand(source=source, text=text, english=english, language=language, person_id=speaker_id,
                           actions=json.dumps([{"kind": ActionKind.talk.value, "note": "name"}]),
                           reply=NAME_ANSWERS[count % len(NAME_ANSWERS)], status=DONE)
    session.add(command)
    session.commit()
    session.refresh(command)
    return Outcome(reply=command.reply, done=[Done(ActionKind.talk.value, command.reply, talk="name")],
                   command=command, language=language, talk="name")


def recent_exchanges(session: Session, count: int = 3, minutes: float = 10) -> Optional[str]:
    """The last few things said to SARA and her replies, for follow-ups ("aur kal?")."""
    since = utcnow() - timedelta(minutes=minutes)
    rows = session.exec(select(VoiceCommand).order_by(col(VoiceCommand.id).desc()).limit(count)).all()
    lines = [f'They: "{r.text}" / SARA: "{r.reply}"' for r in reversed(rows)
             if r.reply and as_utc(r.created_at) >= since]
    return "\n".join(lines) or None


def _dump(actions: list[Action]) -> str:
    return json.dumps([a.model_dump(mode="json") for a in actions])


# ---------- yes / no ----------

_YES = {"yes", "yeah", "yep", "yup", "ya", "haan", "han", "haa", "haanji", "hanji", "ha", "ok", "okay", "okey",
        "theek", "thik", "sahi", "correct", "right", "confirm", "confirmed", "sure", "bilkul", "done"}
_STOP = {"cancel", "undo", "stop", "chhodo", "rehne", "rahne"}  # "no" to everything, even an either-or
_NO = {"no", "nope", "nah", "nahi", "nahin", "nai", "na", "mat", "galat", "wrong"} | _STOP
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


def stops(text: Optional[str]) -> bool:
    """Whether a "no" means drop everything ("cancel", "stop", "rehne do"), not "no" to the question."""
    return bool(text) and any(w in _STOP for w in re.findall(r"[a-z]+", text.lower()))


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


_TALK_ONLY = {ActionKind.meal_ideas.value, ActionKind.recipe.value, ActionKind.ask_meal_plan.value,
              ActionKind.talk.value, ActionKind.weather.value, ActionKind.look_up.value, ActionKind.cant_do.value,
              ActionKind.my_day.value, ActionKind.ask_reminders.value, ActionKind.play_music.value,
              ActionKind.control_music.value}


def _just_talk(command: VoiceCommand) -> bool:
    try:
        kinds = {a.get("kind") for a in json.loads(command.actions or "[]")}
    except (ValueError, AttributeError):
        return False
    return bool(kinds) and kinds <= _TALK_ONLY


def recent_question(session: Session, max_age_seconds: float) -> Optional[tuple[str, str]]:
    """The last command, if SARA had to ask back about it just now ("Whose Dove Soap is it?"):
    what was said and the question, so the answer can finish it."""
    last = session.exec(select(VoiceCommand).order_by(col(VoiceCommand.id).desc())).first()
    if (last is None or last.status != DONE or last.changed or not last.reply.rstrip().endswith("?")
            or last.source in ("chat", "announcement")  # a getting-to-know question (app.profile.chat), or
            # something SARA said on her own (its answer comes through the recent exchanges)
            or last.reply in NAME_ANSWERS  # "Haan, bolo?" after only her name: not a question to finish
            or _just_talk(last)  # her chat questions are followed up through the recent exchanges
            or as_utc(last.created_at) < utcnow() - timedelta(seconds=max_age_seconds)):
        return None
    return last.text, last.reply


def confirm_command(session: Session, command: VoiceCommand, registry: Any = None, answer: bool = True,
                    shops: Any = None) -> Outcome:
    """Yes: run the waiting command for real (it is checked again, as things may have changed).
    answer=False: "no" to a question whose no is an answer (VoiceCommand.if_no): run that instead."""
    if not answer and command.if_no is None:
        return cancel_command(session, command)
    chosen = command.pending_actions if answer else command.if_no
    actions = [Action.model_validate(a) for a in json.loads(chosen or "[]")]
    chat = session.exec(select(ProfileChat).where(ProfileChat.pending_command_id == command.id)).first()
    changes = Changes(max_event_before=session.exec(select(func.max(StockEvent.id))).one() or 0,
                      speaker_id=command.person_id, registry=registry, shops=shops,
                      chat_id=chat.id if chat else None)
    done = [d for _, d in _run(session, actions, changes)]
    _finish_changes(session, changes)
    command.status = DONE
    command.changed = any(d.changed for d in done)
    command.changes = changes.to_json()
    command.reply = _join(_said_once([d.message for d in done])) or "Done."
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

def _in_use(session: Session, row_id: int, ignore: frozenset[str] | set[str] = frozenset(),
            table_name: str = "product") -> bool:
    """Whether any row in any table (except `ignore`) points at this product (or person, ...)."""
    for table in SQLModel.metadata.sorted_tables:
        if table.name in ignore:
            continue
        for fk in table.foreign_keys:
            if fk.column.table.name == table_name and session.exec(
                    select(func.count()).select_from(table).where(fk.parent == row_id)).one():
                return True
    return False


def _returned(session: Session, person: Person) -> bool:
    """Whether someone was reconnected with who SARA remembers (their bond, facts or recordings
    are older than their profile)."""
    created = person.created_at
    return any(session.exec(select(table).where(table.person_id == person.id,
                                                table.created_at < created)).first() is not None
               for table in (Bond, PersonFact, VoiceSample))


_TASTE_TABLES = {"DietRule": DietRule, "QualityWant": QualityWant, "CategoryStyle": CategoryStyle,
                 "PersonFact": PersonFact}


def undo_last(session: Session) -> str:
    """Put back what the last command changed. Refused when that stock changed since."""
    from app.reset.clear import undo_barrier
    query = select(VoiceCommand).where(VoiceCommand.changed == True,  # noqa: E712
                                       VoiceCommand.status == DONE, col(VoiceCommand.undone_at).is_(None))
    barrier = undo_barrier(session)  # nothing from before a restore defaults
    if barrier is not None:
        query = query.where(VoiceCommand.id > barrier)
    command = session.exec(query.order_by(col(VoiceCommand.id).desc())).first()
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
            product.personal = before.get("personal", product.personal)
            product.lead_days = before.get("lead_days", product.lead_days)
            session.add(product)
    for key, value in changes.get("settings_before", {}).items():
        choices.put_back(session, key, value)
    for question_id in changes.get("questions_answered", []):
        question = session.get(TasteQuestion, question_id)
        if question is not None:
            question.answered_at = question.preference_id = None
            session.add(question)
    session.flush()
    for pref_id in changes.get("preferences_created", []):
        pref = session.get(Preference, pref_id)
        if pref is not None:
            session.delete(pref)
    for before in changes.get("preferences_before", []):
        if before.get("created_at"):
            before["created_at"] = _time(before["created_at"])
        session.add(Preference(**before))
    for table, row_id in changes.get("taste_created", []):
        row = session.get(_TASTE_TABLES[table], row_id)
        if row is not None:
            session.delete(row)
    session.flush()
    for table, before in changes.get("taste_before", []):
        before = dict(before)
        if before.get("created_at"):
            before["created_at"] = _time(before["created_at"])
        if before.get("person_id") is not None and session.get(Person, before["person_id"]) is None:
            continue  # deleted since
        session.add(_TASTE_TABLES[table](**before))
    for routine_id in changes.get("routines_created", []):
        routine = session.get(Routine, routine_id)
        if routine is not None:
            session.delete(routine)
    for routine_id, before in changes.get("routines_before", {}).items():
        routine = session.get(Routine, int(routine_id))
        if routine is not None:
            routine.per_day, routine.note = before["per_day"], before["note"]
            routine.updated_at = _time(before["updated_at"]) or routine.updated_at
            session.add(routine)
    for lot_id, before in lots_before.items():
        lot = session.get(StockLot, int(lot_id))
        if lot is not None:
            lot.quantity = before.get("quantity", lot.quantity)
            lot.remaining = before["remaining"]
            lot.remaining_at = _time(before["remaining_at"])
            lot.opened_at = _time(before["opened_at"])
            lot.finished_at = _time(before["finished_at"])
            owner_id = before.get("owner_id", lot.owner_id)
            lot.owner_id = owner_id if owner_id is None or session.get(Person, owner_id) else None  # deleted since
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
    for reminder_id in changes.get("reminders_created", []):
        reminder = session.get(Reminder, reminder_id)
        if reminder is not None:
            session.delete(reminder)
    for reminder_id, before in changes.get("reminders_before", {}).items():
        reminder = session.get(Reminder, int(reminder_id))
        if reminder is not None:
            reminder.status, reminder.words = before["status"], before.get("words")
            reminder.due_at = _time(before["due_at"]) or reminder.due_at
            reminder.text, reminder.repeat = before.get("text", reminder.text), before.get("repeat", reminder.repeat)
            reminder.anchor_day, reminder.nags = before.get("anchor_day"), before.get("nags", 0)
            reminder.nag_at, reminder.told_at = _time(before.get("nag_at")), _time(before.get("told_at"))
            session.add(reminder)
    for row_id, before in changes.get("meals_before", {}).items():
        row = session.get(MealPlan, int(row_id))
        if row is not None:
            row.status, row.cooked_at = before["status"], None
            session.add(row)
    for person_id, before in changes.get("people_before", {}).items():
        person = session.get(Person, int(person_id))
        if person is not None:
            person.morning_at = before["morning_at"]
            session.add(person)
    for entry_id, note in changes.get("shopping_notes_before", {}).items():
        entry = session.get(ShoppingItem, int(entry_id))
        if entry is not None:
            entry.quantity_note = note
            session.add(entry)
    session.flush()
    for product_id in changes.get("products_created", []):
        product = session.get(Product, product_id)
        if product is not None and not _in_use(session, product_id):
            session.delete(product)  # kept if anything else uses it by now
    session.flush()
    for person_id in changes.get("people_created", []):
        person = session.get(Person, person_id)
        if person is not None and _returned(session, person):
            people_names.remember(session, person)  # they had come back: SARA keeps remembering them
        if person is not None and not _in_use(session, person_id, ignore={"voicecommand", "profilechat", "voicesample",
                                                                           "bond"}, table_name="person"):
            from app.persona.bond import forget as forget_bond
            from app.profile.chat import forget_chats
            forget_chats(session, person_id)  # the chat that started when they were added, and its recordings
            forget_bond(session, person_id)
            for said in session.exec(select(VoiceCommand).where(VoiceCommand.person_id == person_id)).all():
                said.person_id = None  # what they said in it stays in the history, without the name
                session.add(said)
            session.flush()
            session.delete(person)
    command.undone_at = utcnow()
    session.add(command)
    session.commit()
    return f"Undone: {command.reply}" if command.reply else "Undone."
