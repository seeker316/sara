"""When will it run out: a per-day rate for each product, and the stock it leaves today.

The rate blends two things:
- a routine that was told ("we drink 1 L of milk a day", "a soap lasts me 3 weeks"), and
- the rate learned from the stock itself: how much was used (purchases minus what's left, as
  corrected by "half left", "finished", "used 200 g") over the time it took.
With little history the routine counts most; each pack used shifts the weight to what was
learned (weight n / (n + 2) for n packs with use recorded).

Shared products are forecast for the household. Personal products (soap, shampoo) are forecast
per owner, from that person's stock and routine, so the right person can be told.

Nothing is written: today's estimate is the last confirmed amount minus the rate times the days
since, worked out on every read.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

from sqlmodel import Session, col, or_, select

from app.db.models import BaseUnit, Person, Product, Routine, ShoppingItem, StockLot, as_utc, utcnow
from app.inventory.units import format_quantity
from app.people import called

HISTORY_DAYS = 120  # lots finished longer ago than this don't teach the rate
RECENT_OUT_DAYS = 30  # a product that ran out within this long still shows as "out"
MIN_SPAN_DAYS = 1.0  # a rate needs use spread over at least a day

OK, LOW, OUT, UNKNOWN = "ok", "low", "out", "unknown"


@dataclass
class Forecast:
    product: Product
    owner_id: Optional[int]  # personal products: whose; None = the household (or no owner yet)
    owner: Optional[str]
    remaining: float  # last confirmed, base units, stock not finished
    estimated: float  # today, after the expected use since it was confirmed
    in_stock: bool  # some stock isn't marked finished
    per_day: Optional[float]  # the blended rate, base units a day
    routine_per_day: Optional[float]
    learned_per_day: Optional[float]
    samples: int  # packs whose use taught the learned rate
    days_left: Optional[float]
    runs_out_on: Optional[date]
    last_counted: Optional[datetime]
    lead_days: int
    status: str  # ok, low (within lead_days), out, unknown (no rate yet)
    on_shopping_list: bool


def _days(later: datetime, earlier: datetime) -> float:
    return (as_utc(later) - as_utc(earlier)).total_seconds() / 86400


def learned_rate(lots: list[StockLot]) -> tuple[Optional[float], int]:
    """Base units a day used across these lots, and how many lots had use recorded.
    Counting all lots together keeps a second pack, bought while the first was in use, from
    looking slow."""
    lots = [lot for lot in lots if lot.quantity > 0]  # all of it removed: never really bought
    used_lots = [lot for lot in lots if lot.quantity - lot.remaining > 0]
    if not used_lots:
        return None, 0
    used = sum(lot.quantity - lot.remaining for lot in lots)
    start = min(as_utc(lot.purchased_at) for lot in lots)
    end = max(as_utc(lot.remaining_at) for lot in lots)
    span = _days(end, start)
    if span < MIN_SPAN_DAYS:
        return None, len(used_lots)
    return used / span, len(used_lots)


def blend(routine: Optional[float], learned: Optional[float], samples: int) -> Optional[float]:
    if routine is None:
        return learned
    if learned is None:
        return routine
    weight = samples / (samples + 2)
    return weight * learned + (1 - weight) * routine


def _routine_for(product: Product, owner_id: Optional[int], routines: list[Routine]) -> Optional[float]:
    mine = [r for r in routines if r.product_id == product.id]
    if not mine:
        return None
    if product.personal:
        own = [r for r in mine if r.person_id == owner_id]
        default = [r for r in mine if r.person_id is None]  # the same for everyone
        chosen = own or default
        return chosen[0].per_day if chosen else None
    household = [r for r in mine if r.person_id is None]
    if household:
        return household[0].per_day
    return sum(r.per_day for r in mine)  # each person's own use of a shared product, added up


def forecast(session: Session, *, now: Optional[datetime] = None, product_ids: Optional[list[int]] = None,
             default_lead_days: int = 3) -> list[Forecast]:
    """One forecast per shared product, and per (product, owner) for personal products: for
    everything in stock, everything with a routine, and what ran out recently."""
    now = as_utc(now) or utcnow()
    since = now - timedelta(days=max(HISTORY_DAYS, RECENT_OUT_DAYS))
    lot_query = select(StockLot).where(or_(col(StockLot.finished_at).is_(None), col(StockLot.finished_at) >= since))
    routine_query = select(Routine)
    if product_ids is not None:
        lot_query = lot_query.where(col(StockLot.product_id).in_(product_ids))
        routine_query = routine_query.where(col(Routine.product_id).in_(product_ids))
    lots = list(session.exec(lot_query).all())
    routines = list(session.exec(routine_query).all())
    products = {p.id: p for p in session.exec(select(Product).where(col(Product.id).in_(
        {lot.product_id for lot in lots} | {r.product_id for r in routines}))).all()}
    people = {p.id: called(p) for p in session.exec(select(Person)).all()}
    listed = set(session.exec(select(ShoppingItem.product_id).where(
        col(ShoppingItem.done_at).is_(None), col(ShoppingItem.product_id).is_not(None))).all())

    groups: dict[tuple[int, Optional[int]], list[StockLot]] = {}
    for lot in lots:
        product = products[lot.product_id]
        key = (product.id, lot.owner_id if product.personal else None)
        recent = lot.finished_at is None or as_utc(lot.finished_at) >= now - timedelta(days=RECENT_OUT_DAYS)
        if recent or key in groups:
            groups.setdefault(key, [])
    for lot in lots:  # second pass so older lots still teach the rate of a group that is shown
        product = products[lot.product_id]
        key = (product.id, lot.owner_id if product.personal else None)
        if key in groups:
            groups[key].append(lot)
    for routine in routines:
        product = products[routine.product_id]
        groups.setdefault((product.id, routine.person_id if product.personal else None), [])

    results = []
    for (product_id, owner_id), group_lots in groups.items():
        product = products[product_id]
        if product.personal and owner_id is None and not group_lots and any(
                key[0] == product_id and key[1] is not None for key in groups):
            continue  # a routine for "everyone" of a personal product: shown under each owner
        active = [lot for lot in group_lots if lot.finished_at is None]
        remaining = sum(lot.remaining for lot in active)
        last_counted = max((as_utc(lot.remaining_at) for lot in active), default=None)
        learned, samples = learned_rate([lot for lot in group_lots if lot.finished_at is None or
                                         as_utc(lot.finished_at) >= now - timedelta(days=HISTORY_DAYS)])
        routine = _routine_for(product, owner_id, routines)
        per_day = blend(routine, learned, samples)
        estimated = remaining
        if per_day and last_counted is not None:
            estimated = max(0.0, remaining - per_day * max(_days(now, last_counted), 0.0))
        days_left = estimated / per_day if per_day else None
        runs_out_on = (now + timedelta(days=days_left)).astimezone().date() if days_left is not None else None
        lead = product.lead_days if product.lead_days is not None else default_lead_days
        if not active or estimated <= 0:
            status = OUT
        elif days_left is None:
            status = UNKNOWN
        elif days_left <= lead:
            status = LOW
        else:
            status = OK
        results.append(Forecast(
            product=product, owner_id=owner_id, owner=people.get(owner_id), remaining=remaining,
            estimated=estimated, in_stock=bool(active), per_day=per_day, routine_per_day=routine,
            learned_per_day=learned, samples=samples, days_left=days_left, runs_out_on=runs_out_on,
            last_counted=last_counted, lead_days=lead, status=status, on_shopping_list=product_id in listed))
    return sorted(results, key=lambda f: (f.product.name.lower(), f.owner or ""))


def needs_attention(forecasts: list[Forecast]) -> list[Forecast]:
    """Low or out, the most urgent first."""
    urgent = [f for f in forecasts if f.status in (LOW, OUT)]
    return sorted(urgent, key=lambda f: (f.status != OUT, f.days_left if f.days_left is not None else 0,
                                         f.product.name.lower()))


def days_text(days: float) -> str:
    """'less than a day', 'about 1 day', 'about 12 days', 'about 3 weeks'."""
    if days < 1:
        return "less than a day"
    whole = round(days)
    if whole >= 21:
        return f"about {round(days / 7)} weeks"
    return f"about {whole} day" + ("s" if whole != 1 else "")


def whose(forecast_: Forecast, name: str) -> str:
    """'Raj's Dove Soap', or just the name for shared products."""
    return f"{forecast_.owner}'s {name}" if forecast_.owner else name


def describe(forecast_: Forecast, name: str) -> str:
    """One line a person can read or hear: 'Milk: about 2 days left'."""
    label = whose(forecast_, name)
    if forecast_.status == OUT:
        if forecast_.in_stock:
            return f"{label} may have run out"
        return f"{label} has run out"
    if forecast_.days_left is None:
        return f"{label}: not enough history to tell"
    return f"{label}: {days_text(forecast_.days_left)} left"


def find_routine(session: Session, product_id: int, person_id: Optional[int]) -> Optional[Routine]:
    return session.exec(select(Routine).where(Routine.product_id == product_id,
                                              Routine.person_id == person_id)).first()


def save_routine(session: Session, product: Product, person_id: Optional[int], per_day: float,
                 note: Optional[str] = None, commit: bool = True) -> Routine:
    """Set (or replace) how fast a product is used, for one person or the household."""
    if per_day <= 0:
        raise ValueError("The rate must be more than zero")
    routine = find_routine(session, product.id, person_id) or Routine(product_id=product.id, person_id=person_id,
                                                                       per_day=per_day)
    routine.per_day, routine.note, routine.updated_at = per_day, note, utcnow()
    session.add(routine)
    if commit:
        session.commit()
        session.refresh(routine)
    else:
        session.flush()
    return routine


def rate_text(per_day: float, base: BaseUnit) -> str:
    """'1 L a day', '70 g a week', '1 pcs every 21 days'."""
    if base == BaseUnit.pcs and per_day < 1:
        days = 1 / per_day
        if days >= 13.5 and abs(days / 7 - round(days / 7)) < 0.15:
            weeks = round(days / 7)
            return "1 pcs every " + (f"{weeks} weeks" if weeks != 1 else "week")
        return f"1 pcs every {round(days):g} days" if round(days) != 1 else "1 pcs a day"
    if base != BaseUnit.pcs and per_day < 1:
        return f"{format_quantity(per_day * 7, base)} a week"
    return f"{format_quantity(per_day, base)} a day"
