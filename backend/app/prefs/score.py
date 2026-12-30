"""How much the people something is for want it: one score from everything SARA knows.

What counts, for one product (ours, or an app's known by brand and name):
- what was said (Preference): about the product, else its brand, else its category (half
  weight). Old opinions fade to half their weight (SARA_PREFERENCE_HALF_LIFE_DAYS);
- what SARA learned (app.prefs.learn): only where nothing was said about the product or brand;
- diet rules (DietRule): a product that breaks one is never picked; with a strict rule (an
  allergy) one that can't be confirmed safe is "unsure" (the planner prefers a safe one);
- wanted or avoided qualities (QualityWant);
- the category's budget style (CategoryStyle): cheapest, balanced or best.

Whose opinion counts:
- for one person (a shopping list entry "for Raj"): theirs and everyone's (person empty). A
  dislike of the product or its brand blocks it, as for anything said for the whole home;
- for the home: everyone's, added up. Only a hate (-2) blocks; a mild dislike makes it count
  dearer, so the choice that suits everyone best wins.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from sqlmodel import Session, select

from app.config import get_settings
from app.db.models import CategoryStyle, DietRule, Person, Preference, Product, QualityWant, utcnow
from app.prefs.learn import Learned, learned_tastes, said_fade
from app.prefs.traits import NON_FOOD, UNKNOWN, YES, TraitChecker, rule_trait
from app.people import called

LIKINGS = {-2: "hates", -1: "doesn't like", 1: "likes", 2: "loves"}
RULE_WORDS = {"vegetarian": "vegetarian", "vegan": "vegan", "eggless": "no eggs", "jain": "jain"}


def words(text: Optional[str]) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 1}


def rule_text(rule: DietRule) -> str:
    if rule.rule.startswith("avoid:"):
        what = rule.rule.split(":", 1)[1]
        return f"allergic to {what}" if rule.strict else f"no {what}"
    return RULE_WORDS.get(rule.rule, rule.rule)


@dataclass
class Opinion:
    score: float = 0.0  # added up over everyone it is for; > 0 wanted, < 0 not
    blocked: bool = False  # someone it's for dislikes it (as said above): don't pick it
    blocked_why: Optional[str] = None
    broken_rule: Optional[str] = None  # "not vegetarian (Raj)"
    unsure_rule: Optional[str] = None  # "couldn't confirm it has no peanuts (Raj)"
    learned: bool = False  # the score comes only from what SARA learned
    specific: bool = False  # someone has an opinion on this product or brand (not only its category)
    quality: float = 0.0  # + has qualities wanted, - has qualities avoided (count)
    style: str = "balanced"
    why: list[str] = field(default_factory=list)  # "Raj doesn't like Harvest Gold (too dry)"
    # each quality that applies: (quality, want +1/-1, yes/no/unknown, the kind it was said for or None)
    wants: list[tuple[str, int, str, Optional[str]]] = field(default_factory=list)

    @property
    def liking(self) -> Optional[float]:
        return self.score or None


@dataclass
class Tastes:
    """Everything about tastes, read once (per plan or alert) and then used for many products."""

    session: Session
    prefs: list[Preference]
    learned: list[Learned]
    rules: list[DietRule]
    qualities: list[QualityWant]
    styles: list[CategoryStyle]
    names: dict[int, str]
    now: datetime
    traits: TraitChecker
    half_life_days: float = 365
    _products: dict[int, Optional[Product]] = field(default_factory=dict)

    def product(self, product_id: int) -> Optional[Product]:
        if product_id not in self._products:
            self._products[product_id] = self.session.get(Product, product_id)
        return self._products[product_id]

    def who(self, person_id: Optional[int]) -> str:
        return "Everyone" if person_id is None else self.names.get(person_id, "Someone")

    def voices(self, for_id: Optional[int]) -> list[Optional[int]]:
        """Whose opinions count: one person and everyone's, or (None) everyone at home."""
        return [for_id, None] if for_id is not None else [*self.names, None]


def load_tastes(session: Session, traits: Optional[TraitChecker] = None, now: Optional[datetime] = None) -> Tastes:
    settings = get_settings()
    now = now or utcnow()
    return Tastes(session=session, prefs=list(session.exec(select(Preference)).all()),
                  learned=learned_tastes(session, now=now, half_life_days=settings.learned_half_life_days,
                                         said_half_life_days=settings.preference_half_life_days),
                  rules=list(session.exec(select(DietRule)).all()),
                  qualities=list(session.exec(select(QualityWant)).all()),
                  styles=list(session.exec(select(CategoryStyle)).all()),
                  names={p.id: called(p) for p in session.exec(select(Person).order_by(Person.id)).all()},
                  now=now, traits=traits or TraitChecker(session, max_age_days=settings.trait_max_age_days),
                  half_life_days=settings.preference_half_life_days)


def _about(tastes: Tastes, pref: Preference) -> str:
    if pref.product_id and (product := tastes.product(pref.product_id)):
        return f"{product.brand} {product.name}" if product.brand else product.name
    return pref.brand or pref.category or "it"


def _level(tastes: Tastes, *, target_product: Optional[int], target_brand: Optional[str],
           target_category: Optional[str], product: Optional[Product], brand: Optional[str], said: set[str],
           category: Optional[str]) -> Optional[int]:
    """How a preference (or learned taste) matches: 0 the product, 1 its brand, 2 its category."""
    if target_product is not None:
        target = tastes.product(target_product)
        if target is None:
            return None
        if product is not None:
            return 0 if target.id == product.id else None
        # an app's product that names the same brand and every word of ours
        if said and words(target.name) <= said and (not target.brand or words(target.brand) <= said):
            return 0
        return None
    if target_brand:
        if target_category and category and target_category.lower() != category.lower():
            return None  # learned about a brand in one category only
        if (brand and target_brand.lower() == brand.lower()) or (words(target_brand) and words(target_brand) <= said):
            return 1
        return None
    if target_category and kind_fits(target_category, category, said):
        return 2  # the category, or a kind of thing named in it ("coffee")
    return None


def kind_fits(kind: Optional[str], category: Optional[str], said: set[str]) -> bool:
    """Whether a kind of thing named in a budget style or quality ("coffee", "biscuits",
    "snacks") covers a product: its category, or every word of the kind in its name."""
    if not kind:
        return True
    if category and kind.lower() == category.lower():
        return True
    kind_words = words(kind)
    return bool(kind_words) and kind_words <= said


def _style(tastes: Tastes, for_id: Optional[int], category: Optional[str], said: set[str]) -> str:
    found = [s for s in tastes.styles if kind_fits(s.category, category, said)]
    for person in ([for_id] if for_id is not None else []) + [None]:
        mine = [s for s in found if s.person_id == person]
        if mine:
            return max(mine, key=lambda s: s.created_at).style
    return found[-1].style if found else "balanced"


def taste(tastes: Tastes, for_id: Optional[int] = None, *, product: Optional[Product] = None,
          brand: Optional[str] = None, name: Optional[str] = None, category: Optional[str] = None,
          rules: bool = True) -> Opinion:
    """What the people it is for think of buying this. `for_id`: one person; None: the home."""
    brand = brand or (product.brand if product else None)
    category = category or (product.category if product else None)
    said = words(name) | words(product.name if product else None) | words(brand)
    voices = tastes.voices(for_id)
    opinion = Opinion(style=_style(tastes, for_id, category, said))
    match = dict(product=product, brand=brand, said=said, category=category)
    any_said = False
    for voice in voices:
        levels: dict[int, list[tuple[Preference, float]]] = {0: [], 1: [], 2: []}
        for pref in tastes.prefs:
            if pref.person_id != voice:
                continue
            level = _level(tastes, target_product=pref.product_id, target_brand=pref.brand,
                           target_category=pref.category, **match)
            if level is not None:
                levels[level].append((pref, pref.liking * said_fade(pref.created_at, tastes.now,
                                                                    tastes.half_life_days)))
        value = 0.0
        specific = levels[0] or levels[1]
        top = levels[0] or levels[1] or levels[2]
        if top:
            values = [v for _, v in top]
            value = min(values) if any(v < 0 for v in values) else max(values)
            if not specific:
                value *= 0.5  # about the whole category
            any_said = True
        for level in (0, 1, 2):
            for pref, _ in levels[level]:
                said_by = ("Nobody here likes" if voice is None and pref.liking == -1
                           else f"{tastes.who(voice)} {LIKINGS.get(pref.liking, 'rated')}")
                text = f"{said_by} {_about(tastes, pref)}" + (f" ({pref.note})" if pref.note else "")
                opinion.why.append(text)
                if pref.liking < 0 and level < 2 and (for_id is not None or voice is None or pref.liking <= -2):
                    opinion.blocked = True
                    opinion.blocked_why = opinion.blocked_why or text
        if specific:
            opinion.specific = True
        else:
            learned = [item for item in tastes.learned if item.person_id == voice and _level(
                tastes, target_product=item.product_id, target_brand=item.brand, target_category=item.category,
                **match) in (0, 1)]
            if learned:
                value += max(-1.5, min(1.5, sum(item.score for item in learned)))
                opinion.specific = True
                for item in learned:
                    about = item.brand or (tastes.product(item.product_id).name if item.product_id and
                                           tastes.product(item.product_id) else "it")
                    who = "" if voice is None else f"{tastes.who(voice)}: "
                    opinion.why.append(f"{who}{about} {item.why}")
        opinion.score += value
    opinion.learned = bool(opinion.score) and not any_said
    if rules:
        _check_rules(tastes, opinion, voices, product, brand, name, category, said)
    return opinion


def _check_rules(tastes: Tastes, opinion: Opinion, voices: list[Optional[int]], product: Optional[Product],
                 brand: Optional[str], name: Optional[str], category: Optional[str], said: set[str]) -> None:
    rules = [r for r in tastes.rules if r.person_id in voices] if (category or "").lower() not in NON_FOOD else []
    qualities = [q for q in tastes.qualities if q.person_id in voices
                 and (not q.category or not category or kind_fits(q.category, category, said))]
    if not rules and not qualities:
        return
    wanted = [rule_trait(r.rule)[0] for r in rules] + [q.quality for q in qualities]
    found = tastes.traits.check(wanted, name=name or (product.name if product else ""), brand=brand,
                                category=category, product=product)
    for rule in rules:
        trait, breaks = rule_trait(rule.rule)
        value = found.get(trait, UNKNOWN)
        who = tastes.who(rule.person_id) if rule.person_id is not None else "everyone"
        if value == breaks:
            opinion.broken_rule = opinion.broken_rule or f"{rule_text(rule)} ({who})"
        elif value == UNKNOWN and rule.strict and not opinion.unsure_rule:
            opinion.unsure_rule = f"check the label: couldn't confirm it's {rule_text(rule)} ({who})" \
                if not rule.rule.startswith("avoid:") else \
                f"check the label: couldn't confirm it has no {rule.rule.split(':', 1)[1]} ({who})"
    for quality in qualities:
        opinion.wants.append((quality.quality, quality.want, found.get(quality.quality, UNKNOWN), quality.category))
        if found.get(quality.quality) == YES:
            opinion.quality += quality.want
            opinion.why.append(f"{quality.quality}" if quality.want > 0 else f"{quality.quality} (avoided)")


@dataclass
class Weighed:
    weight: Optional[float]  # how much dearer it counts when choosing; None: leave it out
    notes: list[str]
    left_out: Optional[str] = None  # why it was left out
    unsure: bool = False


def weigh(opinion: Opinion, config, *, substitute: bool = False, rating: Optional[float] = None,
          count: Optional[int] = None, markup_share: float = 1.0) -> Weighed:
    """The planner's weight for a product (`config`: app.shops.registry.PlannerConfig)."""
    if opinion.blocked:
        return Weighed(None, [], opinion.blocked_why)
    if opinion.broken_rule:
        return Weighed(None, [], f"breaks a diet rule: {opinion.broken_rule}")
    if rating is not None and (count or 0) >= config.min_ratings and rating < config.min_rating:
        return Weighed(None, [], f"rated only {rating:.1f} by {count} people")
    style = config.style(opinion.style)
    weight, notes = 1.0, list(opinion.why)
    score = max(-3.0, min(3.0, opinion.score))
    if score > 0:
        weight -= style.like_value * score
    elif score < 0:
        weight += config.dislike_value * -score
    elif substitute and not opinion.specific:
        weight += config.unfamiliar_markup * style.markup_scale * markup_share
    if opinion.quality > 0:
        weight -= style.quality_bonus * opinion.quality
    elif opinion.quality < 0:
        weight += 0.08 * -opinion.quality
    if style.rating_bonus and rating is not None and rating >= 4.2 and (count or 0) >= config.min_ratings:
        weight -= style.rating_bonus
    if opinion.unsure_rule:
        weight += 0.03
        notes.append(opinion.unsure_rule)
    return Weighed(weight, notes, unsure=bool(opinion.unsure_rule))
