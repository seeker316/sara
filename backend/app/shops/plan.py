"""The cheapest sensible way to buy the shopping list.

For every item it gathers the ways to get it:
- each shopping app that is switched on: today's price, for the packs needed (live);
- every store you have bought it at (your bills and noted prices): delivery apps without a live
  connection (Blinkit...) and shops or markets "outside" (estimates, newer prices count more).

Then it splits the list over at most `max_places` places so the total is lowest, counting what
each order costs on top of the items (delivery, packaging, handling, small-cart fees: an item
moved to an app can make delivery free). A trip outside is suggested only when it saves at least
`outside_min_saving` in total.

Choosing is not only price (app.prefs.score): a product that breaks someone's diet rule, or that
someone it's for hates, is never picked; a liked one wins over a slightly cheaper one, a mildly
disliked one counts dearer; another brand than usual counts a little dearer (`unfamiliar_markup`),
and one the public rates poorly (below `min_rating`) is left out. With an allergy, a product
that can't be confirmed safe is picked only when there is no safe one.

The last plan is kept (`last_plan()`), with why each product was picked or left out, so
"why Britannia?" and "why not Amul?" can be answered.
"""

import itertools
import json
import logging
from dataclasses import dataclass, field
from typing import Optional

from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app.ai.base import Provider, ProviderError
from app.config import get_settings
from app.db.models import BaseUnit, Person, Product, Setting, ShoppingItem, Store, StoreKind, utcnow
from app.inventory.service import shopping_label
from app.inventory.units import UnitError, format_money, format_unit_price, parse_quantity
from app.prefs.score import Tastes, load_tastes, taste, weigh
from app.prefs.traits import NO, YES, TraitChecker
from app.prices.compare import where_to_buy
from app.prices.sources import PriceSource
from app.reviews.service import best_rating, keep_app_ratings, latest, look_up, review_key
from app.shops import fees as fee_rules
from app.shops.base import Fee, Offer, ShopError
from app.shops.match import Candidate, candidates, choice_for, query_for, search
from app.shops.registry import FeeRules, PlannerConfig, ShopRegistry

log = logging.getLogger("sara.shops")

APP, DELIVERY, OUTSIDE = "app", "delivery", "outside"  # live app, delivery app known from bills, shop or market
_MISSING = 1_000_000.0  # cost of leaving an item out, so plans that cover more items always win
_CANDIDATES = 5  # an app's products looked at per item


class Choice(BaseModel):
    """One way to get one item: at one place, this product, so many packs."""

    entry_id: int
    label: str  # the shopping list entry: "Milk (1 L)"
    place: str  # store name: "Zepto", "Local shop"
    kind: str  # app, delivery, outside
    app_id: Optional[str] = None
    product_id: Optional[int] = None  # ours, when known
    name: str  # what would be bought
    brand: Optional[str] = None
    packs: int = 1
    pack: Optional[str] = None
    cost: float
    unit_price: Optional[str] = None  # "₹56/kg"
    estimate: bool = False  # from past prices, not today's
    substitute: bool = False  # not the product or brand on the list
    rating: Optional[float] = None
    rating_count: Optional[int] = None
    notes: list[str] = []
    offer: Optional[Offer] = None  # the app's product, for its bill
    weight: float = Field(1.0, exclude=True)  # how much dearer it counts when choosing (likes, ratings)
    unsure: Optional[str] = Field(None, exclude=True)  # may break someone's allergy rule: why
    wants: list = Field(default_factory=list, exclude=True)  # Opinion.wants: qualities it has or lacks
    style: str = Field("balanced", exclude=True)  # the budget style for it
    liked: float = Field(0.0, exclude=True)  # how much the people it is for like it (Opinion.score)
    skipped: Optional[str] = Field(None, exclude=True)  # "Parle-G Biscuits (₹15 less): not low sugar"

    @property
    def effective(self) -> float:
        return self.cost * self.weight


class Group(BaseModel):
    place: str
    kind: str
    app_id: Optional[str] = None
    items: list[Choice]
    items_total: float
    fees: list[Fee]
    total: float
    estimate: bool  # any price or fee here is an estimate


class Alternative(BaseModel):
    label: str  # "Everything on Zepto"
    total: float
    covers: int
    of: int


class Plan(BaseModel):
    groups: list[Group]
    total: float
    items_total: float
    fees_total: float
    estimate: bool
    missing: list[str]  # list entries with no price anywhere
    alternatives: list[Alternative]  # one place for everything, for comparison
    saving: Optional[float] = None  # against the cheapest single place covering as much
    outside_saving: Optional[float] = None  # what the trip outside saves (or would have saved)
    problems: list[str] = []  # apps that could not be asked
    summary: str


@dataclass
class _Need:
    entry: ShoppingItem
    product: Optional[Product]
    label: str
    needed: Optional[float]
    unit: Optional[BaseUnit]
    options: list[Choice] = field(default_factory=list)
    left_out: list[tuple[str, str, str]] = field(default_factory=list)  # (name, place, why)
    skipped: list[tuple[Choice, str]] = field(default_factory=list)  # left out for a wish: (option, why)
    unmet: list[str] = field(default_factory=list)  # wished-for qualities no option has: "low sugar biscuits"


@dataclass
class _Place:
    name: str
    kind: str
    app_id: Optional[str]
    rules: FeeRules
    usual: Optional[float] = None


def _needed(entry: ShoppingItem, product: Optional[Product]) -> tuple[Optional[float], Optional[BaseUnit]]:
    if product is None:
        return None, None
    if entry.quantity_note:
        try:
            amount, unit = parse_quantity(entry.quantity_note)
            if unit == product.base_unit:
                return amount, unit
        except UnitError:
            pass
    return product.package_size, product.base_unit


def _rated(session: Session, offer: Offer, max_age_days: int) -> tuple[Optional[float], Optional[int]]:
    if offer.rating is not None:
        return offer.rating, offer.rating_count
    stars, count, _ = best_rating(latest(session, review_key(offer.brand, offer.name), max_age_days))
    return stars, count


def _app_options(session: Session, need: _Need, place: _Place, offers: list[Offer], config: PlannerConfig,
                 provider: Optional[Provider], budget: list[int], tastes: Tastes) -> list[Choice]:
    settings = get_settings()
    found = candidates(offers, need.product, need.entry.name, need.needed, need.unit,
                       choice_for(session, place.app_id, need.product))[:_CANDIDATES]
    if any(c.chosen_before for c in found):  # someone picked this app's product for ours
        found = [c for c in found if c.chosen_before]
    usual_cost = min((c.cost for c in found if c.same_brand), default=None)
    options = []
    for candidate in found:
        offer = candidate.offer
        substitute = not candidate.same_brand or candidate.missing_word is not None
        opinion = taste(tastes, need.entry.for_id, product=need.product if candidate.same_brand else None,
                        brand=offer.brand, name=offer.name,
                        category=need.product.category if need.product else None)
        rating, count = _rated(session, offer, settings.review_max_age_days)
        if (substitute and rating is None and provider is not None and budget[0] > 0
                and (usual_cost is None or candidate.cost < usual_cost or opinion.style == "best")):
            budget[0] -= 1
            try:
                review = look_up(session, provider, offer.brand, offer.name)
                rating, count = review.rating, review.rating_count
            except ProviderError as exc:
                log.warning("review lookup failed: %s", exc)
        weighed = weigh(opinion, config, substitute=substitute, rating=rating, count=count)
        if weighed.weight is None:
            need.left_out.append((offer.name, place.name, weighed.left_out or "left out"))
            continue
        weight, notes = weighed.weight, weighed.notes
        if not candidate.sure:
            weight += 0.02
            notes.append("pack size unclear")
        weight += 0.02 * min(candidate.extra_words, 5)
        if candidate.missing_word:
            weight += 0.02
            notes.append(f"a close match: not \"{candidate.missing_word}\"")
        if candidate.chosen_before:
            weight -= 0.01
            notes.append("your pick on " + place.name)
        choice = _choice(need, place, candidate, substitute, rating, count, notes, weight)
        choice.unsure = opinion.unsure_rule if weighed.unsure else None
        choice.wants, choice.style, choice.liked = opinion.wants, opinion.style, opinion.score
        options.append(choice)
    return options


def _choice(need: _Need, place: _Place, candidate: Candidate, substitute: bool, rating, count, notes,
            weight) -> Choice:
    offer = candidate.offer
    return Choice(entry_id=need.entry.id, label=need.label, place=place.name, kind=place.kind, app_id=place.app_id,
                  product_id=need.product.id if need.product and not substitute else None, name=offer.name,
                  brand=offer.brand, packs=candidate.packs, pack=offer.pack, cost=candidate.cost,
                  unit_price=format_unit_price(candidate.per_unit, need.unit) if candidate.per_unit and need.unit else None,
                  substitute=substitute, rating=rating, rating_count=count, notes=notes, offer=offer, weight=weight)


def _history_options(session: Session, need: _Need, places: dict[str, _Place], live_stores: set[str],
                     sources: list[PriceSource], config: PlannerConfig, registry: ShopRegistry,
                     tastes: Tastes) -> list[Choice]:
    product = need.product
    if product is None:
        return []
    settings = get_settings()
    found = where_to_buy(session, product, sources, half_life_days=settings.price_half_life_days,
                         max_age_days=settings.price_max_age_days)
    amount = need.needed
    options = []
    rows = [(product, option.store_id, option.store_name, option.unit_price, option.last_quantity, False)
            for option in found.options]
    for sub in found.substitutes:
        other = session.get(Product, sub.product_id)
        if other is not None:
            rows.append((other, sub.store_id, sub.store_name, sub.unit_price, None, True))
    for item, store_id, store_name, unit_price, last_quantity, substitute in rows:
        if store_name in live_stores:
            continue  # today's price from the app wins over an old one
        opinion = taste(tastes, need.entry.for_id, product=item)
        # bought before: only half as unfamiliar as an app's other brand
        weighed = weigh(opinion, config, substitute=substitute, markup_share=0.5)
        if weighed.weight is None:
            need.left_out.append((f"{item.brand} {item.name}" if item.brand else item.name, store_name,
                                  weighed.left_out or "left out"))
            continue
        weight, notes = weighed.weight, weighed.notes
        quantity = amount or item.package_size or last_quantity
        if not quantity:
            continue
        place = places.get(store_name) or _store_place(session, registry, store_id)
        places[place.name] = place
        label = f"{item.brand} {item.name}" if item.brand else item.name
        options.append(Choice(entry_id=need.entry.id, label=need.label, place=place.name, kind=place.kind,
                              product_id=item.id, name=label, brand=item.brand, cost=round(unit_price * quantity, 2),
                              pack=None, unit_price=format_unit_price(unit_price, item.base_unit), estimate=True,
                              substitute=substitute, notes=notes, weight=weight,
                              unsure=opinion.unsure_rule if weighed.unsure else None,
                              wants=opinion.wants, style=opinion.style, liked=opinion.score))
    return options


def _safe_first(need: _Need) -> None:
    """With an allergy rule: a product that couldn't be confirmed safe only if there is no safe one."""
    unsure = [o for o in need.options if o.unsure]
    if unsure and len(unsure) < len(need.options):
        for option in unsure:
            need.left_out.append((option.name, option.place, option.unsure))
        need.options = [o for o in need.options if not o.unsure]


def _drop(need: _Need, keep: list[Choice], why) -> None:
    """Keep only `keep`; the rest are left out for a wish (`why(option)` says why)."""
    kept = {id(o) for o in keep}
    for option in need.options:
        if id(option) not in kept:
            reason = why(option)
            need.left_out.append((option.name, option.place, reason))
            need.skipped.append((option, reason))
    need.options = keep


def _wishes_first(need: _Need, config: PlannerConfig) -> None:
    """Wished-for qualities and the "best" style choose, not just nudge: with "low sugar
    biscuits" only the options known to be low sugar compete (all of them when none is); with
    "no palm oil" those known to have it are left out (unless every one has it); with "the
    best coffee" your liked one, else the best-rated, up to best_max_times the cheapest."""
    if not need.options:
        return
    qualities = {(q, want): kind for o in need.options for q, want, _, kind in o.wants}
    for (quality, want), kind in qualities.items():
        def has(option: Choice) -> bool:
            return any(q == quality and w == want and value == YES for q, w, value, _ in option.wants)
        having = [o for o in need.options if has(o)]
        if want > 0:
            if having and len(having) < len(need.options):
                _drop(need, having, lambda o: f"not known to be {quality}" if not any(
                    q == quality and value == NO for q, _, value, _ in o.wants) else f"not {quality}")
            elif not having and kind:
                need.unmet.append(f"{quality} {kind}")
        elif having and len(having) < len(need.options):
            _drop(need, [o for o in need.options if not has(o)], lambda o: f"has {quality}, which is avoided")
    if not any(o.style == "best" for o in need.options):
        return
    cap = min(o.cost for o in need.options) * config.best_max_times
    within = [o for o in need.options if o.cost <= cap + 0.5]
    liked = [o for o in within if o.liked > 0]
    rated = [o for o in within if o.rating is not None and (o.rating_count or 0) >= config.min_ratings]
    if liked:
        top = max(o.liked for o in liked)
        keep = [o for o in liked if o.liked >= top - 0.25]
        _drop(need, keep, lambda o: f"you want the best, and {keep[0].name} is liked more")
    elif rated:
        top = max(o.rating for o in rated)
        keep = [o for o in rated if o.rating >= top - 0.05]
        _drop(need, keep, lambda o: (f"more than {config.best_max_times:g}× the cheapest" if o.cost > cap + 0.5
                                     else f"rated {o.rating:.1f}, {keep[0].name} {top:.1f}" if o.rating is not None
                                     else f"not rated; {keep[0].name} is rated {top:.1f}") + ", and you want the best")


def _note_skipped(needs: list[_Need], chosen: list[Optional[Choice]]) -> None:
    """Say what a wish cost: the cheapest option left out for it, and how much less it was."""
    for need, choice in zip(needs, chosen):
        if choice is None:
            continue
        cheaper = [(o, why) for o, why in need.skipped if o.cost < choice.cost - 0.5]
        if cheaper:
            option, why = min(cheaper, key=lambda pair: pair[0].cost)
            choice.skipped = f"{option.name} ({format_money(choice.cost - option.cost)} less): {why}"
            choice.notes.append(f"skipped {choice.skipped}")
        if need.unmet:
            choice.notes.append(f"couldn't find {_names(need.unmet)}")


def _store_place(session: Session, registry: ShopRegistry, store_id: int) -> _Place:
    store = session.get(Store, store_id)
    kind = DELIVERY if store.kind == StoreKind.delivery_app else OUTSIDE
    rules = registry.fee_rules(store.name) if kind == DELIVERY else FeeRules()
    usual = fee_rules.usual_charges(session, store) if kind == DELIVERY and not fee_rules.known(rules) else None
    return _Place(name=store.name, kind=kind, app_id=None, rules=rules, usual=usual)


# ---------- choosing the split ----------

def _group_cost(place: _Place, items_total: float) -> tuple[list[Fee], float]:
    if place.kind == OUTSIDE:
        return [], 0.0
    fees = fee_rules.estimate(place.rules, items_total, place.usual)
    extra = sum(f.amount for f in fees)
    if place.rules.minimum_order and items_total < place.rules.minimum_order:
        extra += _MISSING / 10  # can't order this little
    return fees, extra


def _objective(assignment: list[Optional[Choice]], places: dict[str, _Place], effective: bool = True) -> float:
    totals: dict[str, float] = {}
    cost = 0.0
    for choice in assignment:
        if choice is None:
            cost += _MISSING
            continue
        totals[choice.place] = totals.get(choice.place, 0.0) + choice.cost
        cost += choice.effective if effective else choice.cost
    return cost + sum(_group_cost(places[name], total)[1] for name, total in totals.items())


def _best_within(needs: list[_Need], allowed: set[str], places: dict[str, _Place]) -> list[Optional[Choice]]:
    """Each item at its cheapest allowed place, then moves that lower the total (fees included)."""
    options = [[o for o in need.options if o.place in allowed] for need in needs]
    assignment = [min(opts, key=lambda o: o.effective) if opts else None for opts in options]
    best = _objective(assignment, places)
    for _ in range(50):
        improved = False
        for i, opts in enumerate(options):
            for option in opts:
                if option is assignment[i]:
                    continue
                trial = assignment[:i] + [option] + assignment[i + 1:]
                value = _objective(trial, places)
                if value < best - 1e-6:
                    assignment, best, improved = trial, value, True
        if not improved:
            break
    return assignment


def _search_space(needs: list[_Need], places: dict[str, _Place], limit: int = 8) -> list[str]:
    """The places worth trying: those that have the most items, then the cheapest."""
    covers: dict[str, int] = {}
    cheapest: dict[str, int] = {}
    for need in needs:
        seen = {o.place for o in need.options}
        for name in seen:
            covers[name] = covers.get(name, 0) + 1
        if need.options:
            top = min(need.options, key=lambda o: o.effective).place
            cheapest[top] = cheapest.get(top, 0) + 1
    ranked = sorted(covers, key=lambda n: (-cheapest.get(n, 0), -covers[n], n))
    return [n for n in ranked if n in places][:limit]


def _solve(needs: list[_Need], places: dict[str, _Place], names: list[str], max_places: int):
    best, best_value = None, None
    for size in range(1, min(max_places, len(names)) + 1):
        for subset in itertools.combinations(names, size):
            assignment = _best_within(needs, set(subset), places)
            value = _objective(assignment, places)
            if best_value is None or value < best_value - 1e-6:
                best, best_value = assignment, value
    return best


def _groups(assignment: list[Optional[Choice]], places: dict[str, _Place]) -> list[Group]:
    by_place: dict[str, list[Choice]] = {}
    for choice in assignment:
        if choice is not None:
            by_place.setdefault(choice.place, []).append(choice)
    groups = []
    for name, items in by_place.items():
        place = places[name]
        items_total = round(sum(c.cost for c in items), 2)
        fees, _ = _group_cost(place, items_total)
        total = round(items_total + sum(f.amount for f in fees), 2)
        groups.append(Group(place=name, kind=place.kind, app_id=place.app_id, items=items, items_total=items_total,
                            fees=fees, total=total,
                            estimate=any(c.estimate for c in items) or (place.kind != OUTSIDE and place.app_id is None)))
    order = {APP: 0, DELIVERY: 1, OUTSIDE: 2}
    return sorted(groups, key=lambda g: (order[g.kind], -g.total))


def _total(groups: list[Group]) -> float:
    return round(sum(g.total for g in groups), 2)


def _covered(assignment) -> int:
    return sum(choice is not None for choice in assignment)


# ---------- the plan ----------

def plan_shopping(session: Session, registry: ShopRegistry, sources: list[PriceSource], *,
                  entry_ids: Optional[list[int]] = None, refresh: bool = False,
                  provider: Optional[Provider] = None, look_up_reviews: int = 0,
                  trait_provider: Optional[Provider] = None, look_up_traits: int = 5) -> Plan:
    """`provider` looks up public reviews (at most look_up_reviews); `trait_provider` checks
    products against diet rules and wanted qualities when labels and names don't tell (at most
    look_up_traits products)."""
    config = registry.planner
    settings = get_settings()
    tastes = load_tastes(session, TraitChecker(session, trait_provider, look_up_traits if trait_provider else 0,
                                               settings.trait_max_age_days))
    query = select(ShoppingItem).where(col(ShoppingItem.done_at).is_(None)).order_by(ShoppingItem.created_at)
    entries = [e for e in session.exec(query).all() if entry_ids is None or e.id in entry_ids]
    needs = []
    for entry in entries:
        product = session.get(Product, entry.product_id) if entry.product_id else None
        needed, unit = _needed(entry, product)
        whose = session.get(Person, entry.for_id) if entry.for_id is not None else None
        needs.append(_Need(entry=entry, product=product, label=shopping_label(entry, whose), needed=needed, unit=unit))
    if not needs:
        return Plan(groups=[], total=0, items_total=0, fees_total=0, estimate=False, missing=[], alternatives=[],
                    summary="The shopping list is empty.")

    places: dict[str, _Place] = {}
    problems: list[str] = []
    live_stores: set[str] = set()
    budget = [look_up_reviews]
    searched = []
    for app in registry.active(session):
        if not app.signed_in():
            problems.append(f"{app.name}: not signed in")
            continue
        queries = {need.entry.id: query_for(need.product, need.entry.name) for need in needs}
        try:
            found = search(session, app, list(queries.values()), settings.shop_cache_minutes, refresh)
        except ShopError as exc:
            problems.append(f"{app.name}: {exc}")
            log.warning("shopping app %s: %s", app.id, exc)
            continue
        rules = fee_rules.learned(session, registry.spec(app.id).fees, app.id)
        place = _Place(name=app.store_name, kind=APP, app_id=app.id, rules=rules)
        places[place.name] = place
        live_stores.add(app.store_name)
        searched.append((place, queries, found))
    # every app's ratings first: a rating on one app counts for the same product on another
    keep_app_ratings(session, [o for _, _, found in searched for offers in found.values() for o in offers])
    for place, queries, found in searched:
        for need in needs:
            need.options += _app_options(session, need, place, found.get(queries[need.entry.id], []), config,
                                         provider, budget, tastes)
    for need in needs:
        need.options += _history_options(session, need, places, live_stores, sources, config, registry, tastes)
        _safe_first(need)
        _wishes_first(need, config)
    session.commit()  # trait answers found on the way are kept

    names = _search_space(needs, places)
    best = _solve(needs, places, names, config.max_places)
    inside = [n for n in names if places[n].kind != OUTSIDE]
    without = _solve(needs, places, inside, config.max_places) if inside else None

    outside_saving = None
    chosen = best
    uses_outside = any(c is not None and c.kind == OUTSIDE for c in best)
    if uses_outside and without is not None and _covered(without) == _covered(best):
        outside_saving = round(_objective(without, places, False) - _objective(best, places, False), 2)
        if outside_saving < config.outside_min_saving:
            chosen = without

    _note_skipped(needs, chosen)
    groups = _groups(chosen, places)
    total = _total(groups)
    items_total = round(sum(g.items_total for g in groups), 2)
    alternatives = []
    for name in names:
        if places[name].kind == OUTSIDE:
            continue
        alone = _best_within(needs, {name}, places)
        alternatives.append(Alternative(label=f"Everything on {name}" if places[name].kind == APP
                                        else f"Everything from {name}", total=_total(_groups(alone, places)),
                                        covers=_covered(alone), of=len(needs)))
    alternatives.sort(key=lambda a: (-a.covers, a.total))
    covered = _covered(chosen)
    saving = None
    if alternatives and alternatives[0].covers >= covered:
        saving = round(alternatives[0].total - total, 2)
    missing = [need.label for need, choice in zip(needs, chosen) if choice is None]
    plan = Plan(groups=groups, total=total, items_total=items_total, fees_total=round(total - items_total, 2),
                estimate=any(g.estimate for g in groups), missing=missing, alternatives=alternatives,
                saving=saving, outside_saving=outside_saving, problems=problems, summary="")
    plan.summary = summarize(plan, chosen is not best, config)
    _explain(needs, chosen, plan, places)
    _keep(session, needs, chosen, plan)
    return plan


# ---------- why ----------

def _explain(needs: list[_Need], chosen: list[Optional[Choice]], plan: Plan, places: dict[str, _Place]) -> None:
    """Add the price reasons to each pick: cheapest, or what it costs more and why that's fine."""
    groups = {g.place: g for g in plan.groups}
    for need, choice in zip(needs, chosen):
        if choice is None or not need.options:
            continue
        cheapest = min(need.options, key=lambda o: o.cost)
        if cheapest is choice or cheapest.cost >= choice.cost - 0.5:
            if not choice.skipped:  # something cheaper was left out for a wish: not "cheapest"
                choice.notes.append("cheapest option" if len(need.options) > 1 or not need.skipped
                                    else "the only option left")
            continue
        more = format_money(choice.cost - cheapest.cost)
        reason = f"{more} more than {cheapest.name} on {cheapest.place}" if cheapest.kind == APP else \
            f"{more} more than {cheapest.name} from {cheapest.place}"
        group = groups.get(choice.place)
        if cheapest.place != choice.place and group is not None and group.kind != OUTSIDE:
            rules = places[choice.place].rules
            if rules.free_delivery_from and group.items_total >= rules.free_delivery_from:
                reason += f", but it keeps the {choice.place} order above {format_money(rules.free_delivery_from)} " \
                          "for free delivery"
            else:
                reason += f", but one order on {choice.place} saves another order's fees"
        choice.notes.append(reason)
        if choice.rating and choice.rating_count:
            choice.notes.append(f"rated {choice.rating:.1f} by {choice.rating_count}")


class WhyItem(BaseModel):
    label: str
    picked: Optional[Choice] = None
    offer_key: Optional[str] = None  # the app's product picked
    others: list[dict] = []  # {"name", "place", "cost"}: other ways it could be had
    left_out: list[dict] = []  # {"name", "place", "why"}


class LastPlan(BaseModel):
    made_at: str
    summary: str
    items: list[WhyItem]


_LAST_PLAN = "last_plan"


def _keep(session: Session, needs: list[_Need], chosen: list[Optional[Choice]], plan: Plan) -> None:
    items = []
    for need, choice in zip(needs, chosen):
        others = sorted((o for o in need.options if o is not choice), key=lambda o: o.cost)[:4]
        items.append(WhyItem(label=need.label, picked=choice, offer_key=choice.offer.key if choice and choice.offer else None,
                             others=[{"name": o.name, "place": o.place, "cost": o.cost} for o in others],
                             left_out=[{"name": n, "place": p, "why": w} for n, p, w in need.left_out[:6]]))
    last = LastPlan(made_at=utcnow().isoformat(), summary=plan.summary, items=items)
    row = session.get(Setting, _LAST_PLAN) or Setting(key=_LAST_PLAN, value="")
    row.value, row.updated_at = last.model_dump_json(exclude={"items": {"__all__": {"picked": {"offer"}}}}), utcnow()
    session.add(row)
    session.commit()


def last_plan(session: Session) -> Optional[LastPlan]:
    row = session.get(Setting, _LAST_PLAN)
    if row is None or not row.value:
        return None
    try:
        return LastPlan.model_validate(json.loads(row.value))
    except ValueError:
        return None


# ---------- in words ----------

def _names(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _bought(choice: Choice) -> str:
    """What is bought, as said: "Harvest Gold Brown Bread", "2 packs of Amul Milk"."""
    return f"{choice.packs} packs of {choice.name}" if choice.packs > 1 else choice.name


def _fee_words(group: Group) -> str:
    charged = [f for f in group.fees if f.amount]
    if group.kind == OUTSIDE:
        return ""
    if not charged:
        waived = any(f.was for f in group.fees)
        return ", free delivery" if waived else ""
    return ", with " + format_money(sum(f.amount for f in charged)) + " in fees"


def summarize(plan: Plan, skipped_outside: bool, config: PlannerConfig) -> str:
    if not plan.groups:
        text = "I have no prices for anything on the list yet."
        if plan.problems:
            text += " " + "; ".join(plan.problems) + "."
        return text
    parts = []
    for group in plan.groups:
        about = "about " if group.estimate else ""
        what = _names([_bought(c) for c in group.items])
        where = f"get {what} from {group.place}" if group.kind == OUTSIDE else f"order {what} on {group.place}"
        parts.append(f"{where}, {about}{format_money(group.total)}{_fee_words(group)}")
    text = "Cheapest way: " + "; ".join(parts) + "."
    if len(plan.groups) > 1:
        text += f" Total {'about ' if plan.estimate else ''}{format_money(plan.total)}."
    if plan.saving and plan.saving >= 1 and plan.alternatives:
        text += f" That's {format_money(plan.saving)} less than {plan.alternatives[0].label.lower()}."
    swaps = [f"{choice.name} instead of {choice.label.split(' (')[0]}"
             + (f" (rated {choice.rating:.1f} stars)" if choice.rating else "")
             for group in plan.groups for choice in group.items if choice.substitute]
    if swaps:
        text += f" I went for {_names(swaps)}."
    for group in plan.groups:
        for choice in group.items:
            if choice.skipped:
                text += f" I skipped {choice.skipped}."
            unmet = [n[len("couldn't find "):] for n in choice.notes if n.startswith("couldn't find ")]
            if unmet:
                text += f" I couldn't find {unmet[0]}, so I got {choice.name}."
    if skipped_outside and plan.outside_saving is not None and plan.outside_saving > 0:
        text += (f" Going out would save only {format_money(plan.outside_saving)}, less than "
                 f"{format_money(config.outside_min_saving)}, so it's all delivered.")
    if plan.missing:
        text += f" No price for {_names(plan.missing)}."
    if plan.problems:
        text += " Couldn't check " + _names([p.split(':')[0] for p in plan.problems]) + "."
    return text


def _matches(said: set[str], text: Optional[str]) -> bool:
    from app.prefs.score import words
    found = words(text)
    return bool(said) and bool(found) and (said <= found or found <= said)


_YOU = {"hates": "hate", "doesn't like": "don't like", "likes": "like", "loves": "love", "prefers": "prefer"}


def _to_you(reasons: list[str], speaker: Optional[str]) -> list[str]:
    """"Prateek loves Harvest Gold" is "you love Harvest Gold" when said to Prateek."""
    if not speaker:
        return reasons
    out = []
    for reason in reasons:
        for verb, you in _YOU.items():
            if reason.startswith(f"{speaker} {verb} "):
                reason = f"you {you} " + reason[len(speaker) + len(verb) + 2:]
                break
        else:
            reason = reason.replace(f"({speaker})", "(you)")
        out.append(reason)
    return out


def why(session: Session, about: str, speaker: Optional[str] = None) -> str:
    """Why the last plan picked something, or left it out ("why Britannia?", "why not Amul?").
    `speaker`: the name of who asks, said as "you"."""
    from app.prefs.score import words
    last = last_plan(session)
    if last is None:
        return "I haven't planned the shopping yet. Ask me for the cheapest way to buy the list."
    said = words(about)
    if not said and len(last.items) == 1:
        said = words(last.items[0].label)

    def picked_answer(picked: Choice) -> str:
        reasons = _to_you([n for n in picked.notes if n], speaker) or ["it was the best value"]
        return f"I picked {picked.name} on {picked.place} for {format_money(picked.cost)}: {'; '.join(reasons)}."

    # by the product's own name first: "why not Parle-G?" is about Parle-G, not the biscuits picked
    for item in last.items:
        if item.picked is not None and _matches(said, item.picked.name):
            return picked_answer(item.picked)
    for item in last.items:
        picked = item.picked
        if picked is None:
            continue
        for other in item.others:
            if _matches(said, other["name"]):
                reasons = _to_you([n for n in picked.notes if n], speaker) or ["it was better value"]
                return (f"{other['name']} on {other['place']} was {format_money(other['cost'])}. I picked "
                        f"{picked.name} for {format_money(picked.cost)} instead: {'; '.join(reasons)}.")
    for item in last.items:
        for out in item.left_out:
            if _matches(said, out["name"]):
                return f"I left out {out['name']} on {out['place']}: {_to_you([out['why']], speaker)[0]}."
    for item in last.items:  # "why bread?": what was picked for that list entry
        if item.picked is not None and _matches(said, item.label):
            return picked_answer(item.picked)
    return f"{about.strip() or 'That'} wasn't in my last shopping plan."
