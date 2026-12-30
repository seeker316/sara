"""Does a product have a trait: "vegetarian", "contains peanuts", "low sugar", "organic"?

Diet rules and wanted qualities are checked against traits. Each is answered yes, no or
unknown, from (in order):
1. answers kept from before (ProductTrait, SARA_TRAIT_MAX_AGE_DAYS);
2. the product's labels, when its barcode was looked up in Open Food Facts;
3. its name and category ("Chicken Masala" is not vegetarian, "Sugar Free" is low sugar);
4. a model, for what is still unknown: one call per product for all its traits, at most
   `budget` products per plan. Only the cleaned product name is sent (never an app's text).

Unknown is a real answer: an allergy rule then keeps the product out if a safe one can be had.
"""

import json
import logging
import re
from datetime import timedelta
from typing import Optional

from pydantic import BaseModel
from sqlmodel import Session, select

from app.ai.base import Provider, ProviderError
from app.ai.extract import ExtractionFailedError, prompt_template, run_structured
from app.ai.usage import note_call
from app.db.models import BarcodeLookup, Product, ProductTrait, utcnow
from app.reviews.service import clean_name, review_key

log = logging.getLogger("sara.prefs")

YES, NO, UNKNOWN = "yes", "no", "unknown"
NON_FOOD = {"personal care", "household & cleaning"}  # diet rules don't apply

# rule -> (trait, the value that breaks it)
DIETS = {"vegetarian": ("vegetarian", NO), "vegan": ("vegan", NO), "eggless": ("contains egg", YES),
         "jain": ("jain friendly", NO)}
_INGREDIENTS = {"peanut": "peanuts", "peanuts": "peanuts", "groundnut": "peanuts", "groundnuts": "peanuts",
                "nut": "nuts", "nuts": "nuts", "tree nuts": "nuts", "cashew": "nuts", "almond": "nuts",
                "egg": "egg", "eggs": "egg", "milk": "milk", "dairy": "milk", "lactose": "milk",
                "gluten": "gluten", "soy": "soy", "soya": "soy", "sesame": "sesame", "til": "sesame",
                "fish": "fish", "shellfish": "shellfish", "prawn": "shellfish", "prawns": "shellfish",
                "mushroom": "mushroom", "mushrooms": "mushroom", "onion": "onion", "onions": "onion",
                "garlic": "garlic", "sugar": "sugar", "palm oil": "palm oil", "maida": "maida"}
_NON_VEG = {"chicken", "mutton", "fish", "prawn", "prawns", "shrimp", "egg", "eggs", "meat", "beef", "pork",
            "lamb", "keema", "tuna", "salmon", "crab", "bacon", "ham", "sausage", "salami", "pepperoni",
            "gelatin", "gelatine", "anchovy", "omelette"}
_VEG_SAID = {"veg", "vegetarian", "vegan", "eggless", "plant", "soya"}
_ROOTS = {"onion", "onions", "garlic", "potato", "potatoes", "carrot", "carrots", "ginger", "beetroot",
          "radish", "aloo", "pyaz", "lehsun", "adrak"}
_PLAIN_VEG = {"vegetables", "fruits", "staples", "spices"}  # vegetarian and vegan, no egg
# a quality and the words on a pack that show it
_QUALITY_WORDS = {"low sugar": [["sugar", "free"], ["no", "added", "sugar"], ["zero", "sugar"], ["low", "sugar"],
                                ["less", "sugar"], ["diet"]],
                  "organic": [["organic"]], "full cream": [["full", "cream"], ["whole", "milk"]],
                  "toned": [["toned"]], "whole wheat": [["whole", "wheat"]], "high protein": [["protein"]]}

SCHEMA = {
    "type": "object",
    "properties": {"traits": {"type": "array", "items": {
        "type": "object",
        "properties": {"trait": {"type": "string"}, "value": {"type": "string", "enum": [YES, NO, UNKNOWN]}},
        "required": ["trait", "value"]}}},
    "required": ["traits"],
}


class _TraitValue(BaseModel):
    trait: str
    value: str


class TraitAnswer(BaseModel):
    traits: list[_TraitValue] = []


def ingredient(text: str) -> str:
    """What someone avoids, as SARA names it: "groundnuts" -> "peanuts"."""
    text = " ".join(re.findall(r"[a-z]+", (text or "").lower()))
    return _INGREDIENTS.get(text, _INGREDIENTS.get(text.rstrip("s"), text))


def rule_trait(rule: str) -> tuple[str, str]:
    """The trait a rule is about and the value that breaks it."""
    if rule.startswith("avoid:"):
        return f"contains {rule.split(':', 1)[1]}", YES
    return DIETS[rule]


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+", (text or "").lower())


def _has(words: list[str], phrase: list[str]) -> bool:
    n = len(phrase)
    return any(words[i:i + n] == phrase for i in range(len(words) - n + 1))


def from_name(name: str, category: Optional[str], trait: str) -> str:
    """What the name and category alone say for sure."""
    words = _words(name)
    found = set(words)
    category = (category or "").lower()
    veg_said = bool(found & _VEG_SAID)
    non_veg = bool(found & _NON_VEG) and not veg_said or category in ("meat & fish", "eggs")
    if trait in ("vegetarian", "vegan"):
        if non_veg:
            return NO
        if trait == "vegan" and (category == "dairy" or found & {"milk", "ghee", "paneer", "butter", "curd",
                                                                   "cheese", "honey"}):
            return NO
        if category in _PLAIN_VEG or (trait == "vegetarian" and category == "dairy"):
            return YES
        if trait in found or (trait == "vegetarian" and "veg" in found):
            return YES
        return UNKNOWN
    if trait == "jain friendly":
        if non_veg or found & _ROOTS:
            return NO
        return YES if "jain" in found else UNKNOWN
    if trait.startswith("contains "):
        what = trait.split(" ", 1)[1]
        what_words = _words(what)
        if what == "egg":
            if "eggless" in found:
                return NO
            if found & {"egg", "eggs", "omelette"} or category == "eggs":
                return YES
        elif what == "milk" and (category == "dairy" or found & {"milk", "paneer", "ghee", "cheese", "butter"}):
            return YES
        elif what_words and (_has(words, what_words) or _has(words, [w.rstrip("s") for w in what_words])):
            return YES
        if category in ("vegetables", "fruits") and what not in ("sugar",):
            return NO  # a plain vegetable or fruit contains only itself
        return UNKNOWN
    for phrase in _QUALITY_WORDS.get(trait, [_words(trait)]):
        if phrase and _has(words, phrase):
            return YES
    return UNKNOWN


class TraitChecker:
    """Checks products for traits within one plan or alert, with a budget of model calls."""

    def __init__(self, session: Session, provider: Optional[Provider] = None, budget: int = 0,
                 max_age_days: int = 180):
        self.session = session
        self.provider = provider
        self.budget = budget
        self.max_age_days = max_age_days
        self._memo: dict[tuple[str, str], str] = {}

    def _cached(self, key: str, trait: str) -> Optional[str]:
        since = utcnow() - timedelta(days=self.max_age_days)
        row = self.session.exec(select(ProductTrait).where(ProductTrait.key == key, ProductTrait.trait == trait,
                                                           ProductTrait.checked_at >= since)
                                .order_by(ProductTrait.checked_at.desc())).first()
        return row.value if row else None

    def _labels(self, product: Optional[Product]) -> dict[str, str]:
        if product is None or not product.barcode:
            return {}
        row = self.session.get(BarcodeLookup, product.barcode)
        return json.loads(row.traits) if row is not None and row.traits else {}

    def _keep(self, key: str, trait: str, value: str, source: str) -> None:
        self.session.add(ProductTrait(key=key, trait=trait, value=value, source=source))

    def check(self, traits: list[str], *, name: str, brand: Optional[str] = None, category: Optional[str] = None,
              product: Optional[Product] = None) -> dict[str, str]:
        if product is not None:
            name, brand = name or product.name, brand or product.brand
            category = category or product.category
        key = review_key(brand, name)
        said = f"{brand or ''} {name}" if brand and brand.lower() not in name.lower() else name
        answers: dict[str, str] = {}
        labels = self._labels(product)
        unknown = []
        for trait in dict.fromkeys(traits):
            if (key, trait) in self._memo:
                answers[trait] = self._memo[(key, trait)]
                continue
            value = self._cached(key, trait) or labels.get(trait)
            if value is None or value == UNKNOWN:
                named = from_name(said, category, trait)
                value = named if named != UNKNOWN else value
            if value is None:
                unknown.append(trait)
                value = UNKNOWN
            answers[trait] = value
        if unknown and self.provider is not None and self.budget > 0:
            self.budget -= 1
            for trait, value in self._ask(said, category, unknown).items():
                answers[trait] = value
                self._keep(key, trait, value, self.provider.spec.id)
        for trait, value in answers.items():
            self._memo[(key, trait)] = value
        return answers

    def _ask(self, product: str, category: Optional[str], traits: list[str]) -> dict[str, str]:
        prompt = (prompt_template("traits.md").replace("{product}", clean_name(product))
                  .replace("{category}", clean_name(category or "unknown"))
                  .replace("{traits}", "\n".join(f"- {t}" for t in traits))
                  .replace("{schema}", json.dumps(SCHEMA, separators=(",", ":"))))
        try:
            answer, call = run_structured(self.provider, [], prompt, SCHEMA, TraitAnswer)
        except ExtractionFailedError as exc:
            log.warning("trait check failed: %s", exc)
            note_call(self.session, "traits", exc.call)
            return {}
        except ProviderError as exc:
            log.warning("trait check failed: %s", exc)
            return {}
        note_call(self.session, "traits", call)
        wanted = set(traits)
        return {t.trait.strip().lower(): t.value for t in answer.traits
                if t.trait.strip().lower() in wanted and t.value in (YES, NO, UNKNOWN)}


def trait_provider(session: Session, models) -> Optional[Provider]:
    """The model that checks traits (SARA_TRAIT_MODEL, else the command model), if usable."""
    from app import choices
    from app.config import get_settings
    if models is None:
        return None
    try:
        return models.provider(get_settings().trait_model or choices.resolved(session, models, choices.COMMAND_MODEL))
    except (ProviderError, KeyError):
        return None
