"""What product is behind a barcode?

Order: 1. your own catalog (products you confirmed: exact, wins over everything)
       2. cached answers from online databases
       3. online databases, in the order set in config (only the barcode number is sent)

Online sources are modular: add a class with `fetch(code)` and list its name in
SARA_BARCODE_SOURCES. Built in: Open Food Facts (food) and Open Beauty Facts (toothpaste,
shampoo, soap...), both free and open, with partial coverage of Indian products.
"""

import json
import logging
import re
from abc import ABC, abstractmethod
from datetime import timedelta
from functools import lru_cache
from typing import Any, Optional

import httpx
from pydantic import BaseModel
from sqlmodel import Session, select

from app import __version__
from app.barcode.codes import normalize_code
from app.config import get_settings
from app.db.models import BarcodeLookup, BaseUnit, Product, as_utc, utcnow
from app.inventory.units import UnitError, format_quantity, normalize, parse_quantity

log = logging.getLogger("sara.barcode")

RETRY_NOT_FOUND_AFTER = timedelta(days=30)  # databases grow; ask again about unknown codes
USER_AGENT = f"SARA-home-assistant/{__version__}"


class LookupUnavailable(RuntimeError):
    """The online database couldn't be reached; nothing is cached, try again later."""


class ProductFacts(BaseModel):
    name: Optional[str] = None
    brand: Optional[str] = None
    category: Optional[str] = None
    quantity_text: Optional[str] = None
    package_size: Optional[float] = None
    base_unit: Optional[BaseUnit] = None
    # What the labels say: {"vegetarian": "yes", "contains peanuts": "yes", "low sugar": "no"}
    traits: dict[str, str] = {}


class BarcodeInfo(ProductFacts):
    code: str
    found: bool
    source: Optional[str] = None  # "catalog", "openfoodfacts", ... ; None when not found
    product_id: Optional[int] = None  # set when the product is in your catalog
    error: Optional[str] = None  # set when a lookup couldn't be done (offline)

    def describe(self) -> str:
        """e.g. "Ching's Secret Schezwan Chutney, 250 g" """
        title = " ".join(x for x in (self.brand, self.name) if x) or "unknown product"
        if self.package_size is not None and self.base_unit is not None:
            title += f", {format_quantity(self.package_size, self.base_unit)}"
        elif self.quantity_text:
            title += f", {self.quantity_text}"
        return title


def is_store_internal(code: str) -> bool:
    """EAN-13 starting with 2 is a shop's own code (often loose goods with weight or price
    inside); it identifies nothing outside that shop, so it isn't looked up online."""
    return len(code) == 13 and code.startswith("2")


# ---------- online sources ----------

class BarcodeSource(ABC):
    name: str

    @abstractmethod
    def fetch(self, code: str) -> Optional[ProductFacts]:
        """Facts for the code, None if the database doesn't know it; LookupUnavailable on failure."""


# Open Food Facts category tags (general -> specific) mapped to SARA's categories.
# The most specific tag that matches wins.
_CATEGORY_KEYWORDS: list[tuple[str, str]] = [
    ("toothpaste", "personal care"), ("shampoo", "personal care"), ("soap", "personal care"),
    ("deodorant", "personal care"), ("cosmetic", "personal care"), ("hygiene", "personal care"),
    ("detergent", "household & cleaning"), ("cleaning", "household & cleaning"),
    ("coffee", "beverages"), ("tea", "beverages"), ("beverage", "beverages"), ("drink", "beverages"),
    ("juice", "beverages"), ("water", "beverages"),
    ("milk", "dairy"), ("cheese", "dairy"), ("yogurt", "dairy"), ("curd", "dairy"), ("butter", "dairy"),
    ("ghee", "dairy"), ("paneer", "dairy"), ("dair", "dairy"),
    ("egg", "eggs"),
    ("spice", "spices"), ("masala", "spices"), ("turmeric", "spices"), ("cumin", "spices"),
    ("biscuit", "snacks"), ("cookie", "snacks"), ("chip", "snacks"), ("crisp", "snacks"),
    ("snack", "snacks"), ("chocolate", "snacks"), ("namkeen", "snacks"), ("confectioner", "snacks"),
    ("bread", "bakery"), ("bakery", "bakery"),
    ("rice", "staples"), ("flour", "staples"), ("atta", "staples"), ("pulse", "staples"),
    ("lentil", "staples"), ("dal", "staples"), ("sugar", "staples"), ("salt", "staples"),
    ("oil", "staples"), ("cereal", "staples"), ("semolina", "staples"),
    ("frozen", "frozen"), ("noodle", "ready to eat"),
    ("meat", "meat & fish"), ("fish", "meat & fish"), ("seafood", "meat & fish"), ("chicken", "meat & fish"),
    ("fruit", "fruits"), ("vegetable", "vegetables"),
]


def map_category(tags: list[str]) -> Optional[str]:
    """Best guess only: the AI's category is preferred when it has one."""
    for tag in reversed(tags or []):
        words = re.split(r"[-:\s]+", tag.lower())
        for keyword, category in _CATEGORY_KEYWORDS:
            if any(word.startswith(keyword) for word in words):
                return category
    return None


def _package(product: dict[str, Any]) -> tuple[Optional[float], Optional[BaseUnit]]:
    value, unit = product.get("product_quantity"), product.get("product_quantity_unit")
    try:
        if value not in (None, "") and unit:
            return normalize(float(value), str(unit))
        if product.get("quantity"):
            return parse_quantity(str(product["quantity"]))
    except (UnitError, ValueError):
        pass
    return None, None


class OpenFoodFactsSource(BarcodeSource):
    """Open Food Facts API v2. The same API serves Open Beauty Facts at another address."""

    FIELDS = ("product_name,product_name_en,generic_name,brands,quantity,"
              "product_quantity,product_quantity_unit,categories_tags,"
              "labels_tags,allergens_tags,traces_tags,ingredients_analysis_tags,nutriments")

    def __init__(self, name: str = "openfoodfacts", base_url: str = "https://world.openfoodfacts.org",
                 http_client: Optional[httpx.Client] = None, timeout: float = 8.0):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.http = http_client or httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT})

    def fetch(self, code: str) -> Optional[ProductFacts]:
        url = f"{self.base_url}/api/v2/product/{code}.json"
        try:
            response = self.http.get(url, params={"fields": self.FIELDS})
        except httpx.HTTPError as exc:
            raise LookupUnavailable(f"{self.name} unreachable: {exc}") from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise LookupUnavailable(f"{self.name} answered {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise LookupUnavailable(f"{self.name} sent something that isn't JSON") from exc
        product = data.get("product")
        if data.get("status") != 1 or not product:
            return None

        name = product.get("product_name_en") or product.get("product_name") or product.get("generic_name")
        brand = (product.get("brands") or "").split(",")[0].strip() or None
        size, unit = _package(product)
        if not name and not brand:
            return None  # an empty entry is as good as none
        return ProductFacts(
            name=name.strip() if name else None, brand=brand,
            category=map_category(product.get("categories_tags") or []),
            quantity_text=product.get("quantity") or None, package_size=size, base_unit=unit,
            traits=label_traits(product),
        )


# Open Food Facts allergen tags -> what SARA calls the ingredient ("contains peanuts").
_ALLERGENS = {"peanuts": "peanuts", "nuts": "nuts", "milk": "milk", "gluten": "gluten", "eggs": "egg",
              "soybeans": "soy", "sesame-seeds": "sesame", "fish": "fish", "crustaceans": "shellfish",
              "molluscs": "shellfish", "mustard": "mustard", "celery": "celery", "lupin": "lupin",
              "sulphur-dioxide-and-sulphites": "sulphites"}


def _tags(product: dict[str, Any], field: str) -> set[str]:
    return {str(t).split(":", 1)[-1].lower() for t in product.get(field) or [] if isinstance(t, str)}


def label_traits(product: dict[str, Any]) -> dict[str, str]:
    """What an Open Food Facts entry says for sure. Only what is stated: a missing allergen is
    not taken to mean "doesn't contain it" (entries are often incomplete)."""
    traits: dict[str, str] = {}
    labels = _tags(product, "labels_tags")
    analysis = _tags(product, "ingredients_analysis_tags")
    if "vegan" in labels or "vegan" in analysis:
        traits["vegan"] = traits["vegetarian"] = "yes"
    elif "non-vegan" in analysis:
        traits["vegan"] = "no"
    if "vegetarian" in labels or "vegetarian" in analysis:
        traits["vegetarian"] = "yes"
    elif "non-vegetarian" in analysis or "non-vegetarian" in labels:
        traits["vegetarian"] = traits["vegan"] = "no"
    if labels & {"organic", "eu-organic", "india-organic", "usda-organic", "jaivik-bharat"}:
        traits["organic"] = "yes"
    if labels & {"no-added-sugar", "sugar-free", "low-sugar", "without-added-sugar"}:
        traits["low sugar"] = "yes"
    for tag in _tags(product, "allergens_tags") | _tags(product, "traces_tags"):
        if tag in _ALLERGENS:
            traits[f"contains {_ALLERGENS[tag]}"] = "yes"  # traces too: "may contain" counts for allergies
    sugars = (product.get("nutriments") or {}).get("sugars_100g")
    if isinstance(sugars, (int, float)) and "low sugar" not in traits:
        traits["low sugar"] = "yes" if sugars <= 5 else "no"
    return traits


SOURCE_FACTORIES = {
    "openfoodfacts": lambda client: OpenFoodFactsSource("openfoodfacts", "https://world.openfoodfacts.org", client),
    "openbeautyfacts": lambda client: OpenFoodFactsSource("openbeautyfacts", "https://world.openbeautyfacts.org",
                                                          client),
}


def build_sources(names: list[str], http_client: Optional[httpx.Client] = None) -> list[BarcodeSource]:
    unknown = [n for n in names if n not in SOURCE_FACTORIES]
    if unknown:
        raise ValueError(f"Unknown barcode source(s) {unknown}; known: {sorted(SOURCE_FACTORIES)}")
    return [SOURCE_FACTORIES[n](http_client) for n in names]


@lru_cache
def _configured_sources() -> tuple[BarcodeSource, ...]:
    settings = get_settings()
    client = httpx.Client(timeout=settings.barcode_lookup_timeout, headers={"User-Agent": USER_AGENT})
    return tuple(build_sources(settings.barcode_sources, client))


def get_barcode_sources() -> list[BarcodeSource]:
    """The online sources from config (FastAPI dependency; tests override it)."""
    return list(_configured_sources())


# ---------- the lookup ----------

def _from_product(code: str, product: Product) -> BarcodeInfo:
    return BarcodeInfo(
        code=code, found=True, source="catalog", product_id=product.id, name=product.name,
        brand=product.brand, category=product.category, package_size=product.package_size,
        base_unit=product.base_unit,
    )


def _from_cache(row: BarcodeLookup) -> BarcodeInfo:
    return BarcodeInfo(
        code=row.code, found=row.found, source=row.source if row.found else None, name=row.name,
        brand=row.brand, category=row.category, quantity_text=row.quantity_text,
        package_size=row.package_size, base_unit=row.base_unit,
        traits=json.loads(row.traits) if row.traits else {},
    )


def lookup_barcode(session: Session, code: str, sources: list[BarcodeSource]) -> BarcodeInfo:
    """Facts about a barcode; never raises for network problems (see BarcodeInfo.error)."""
    canonical = normalize_code(code)
    if canonical is None:
        return BarcodeInfo(code=code, found=False, error="not a valid product barcode (check digit)")

    product = session.exec(select(Product).where(Product.barcode == canonical)).first()
    if product is not None:
        return _from_product(canonical, product)
    if is_store_internal(canonical) or not sources:
        return BarcodeInfo(code=canonical, found=False)

    cached = session.get(BarcodeLookup, canonical)
    if cached is not None and (cached.found or utcnow() - as_utc(cached.fetched_at) < RETRY_NOT_FOUND_AFTER):
        return _from_cache(cached)

    errors = []
    for source in sources:
        try:
            facts = source.fetch(canonical)
        except LookupUnavailable as exc:
            log.warning("barcode lookup failed code=%s source=%s: %s", canonical, source.name, exc)
            errors.append(str(exc))
            continue
        if facts is not None:
            row = BarcodeLookup(code=canonical, found=True, source=source.name,
                                **facts.model_dump(exclude={"traits"}),
                                traits=json.dumps(facts.traits) if facts.traits else None)
            break
    else:
        if errors:  # at least one source couldn't answer: don't remember "not found"
            return BarcodeInfo(code=canonical, found=False, error="; ".join(errors))
        row = BarcodeLookup(code=canonical, found=False, source=",".join(s.name for s in sources))

    if cached is not None:
        session.delete(cached)
        session.flush()
    session.add(row)
    session.commit()
    return _from_cache(row)
