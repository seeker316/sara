"""Which shopping apps SARA knows, from shops.yaml, like models.yaml for AI models.

Each app can be switched on or off while SARA runs (by voice or PUT /shops/{id}); that choice
is kept in the database and wins over `enabled` in the file. Adding an app of a kind SARA
already speaks (zepto, instamart) is a config change; a new kind is a new adapter in ADAPTERS.
"""

from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional

import yaml
from pydantic import BaseModel
from sqlmodel import Session

from app.config import get_settings
from app.db.models import Setting, utcnow
from app.shops.base import ShopApp


class FeeRules(BaseModel):
    """What an order costs on top of the items (rupees). Empty = not known."""

    delivery_fee: Optional[float] = None
    free_delivery_from: Optional[float] = None  # items total from which delivery is free
    packaging_fee: Optional[float] = None
    handling_fee: Optional[float] = None
    small_cart_fee: Optional[float] = None
    small_cart_below: Optional[float] = None  # the small-cart fee applies below this items total
    minimum_order: Optional[float] = None


class AppSpec(BaseModel):
    id: str
    adapter: str  # zepto, instamart
    name: str
    enabled: bool = True
    address_id: Optional[str] = None
    store: Optional[str] = None  # the Store its purchases go to (default: Zepto, Swiggy Instamart)
    sign_in_file: Optional[str] = None  # default: <SARA_SHOPS_DIR>/<id>.json
    fees: FeeRules = FeeRules()


class StyleConfig(BaseModel):
    like_value: float = 0.05  # a liked product counts this much cheaper per point of liking
    markup_scale: float = 1.0  # times unfamiliar_markup, for another brand than usual
    quality_bonus: float = 0.04  # has a quality someone wants
    rating_bonus: float = 0.0  # rated well (4.2+ by min_ratings people): counts this much cheaper


DEFAULT_STYLES = {
    "cheapest": StyleConfig(like_value=0.02, markup_scale=0.5, quality_bonus=0.02),
    "balanced": StyleConfig(),
    "best": StyleConfig(like_value=0.10, markup_scale=2.0, quality_bonus=0.06, rating_bonus=0.03),
}
STYLES = tuple(DEFAULT_STYLES)


class PlannerConfig(BaseModel):
    # A trip to a shop or market is suggested only when it saves at least this much in total.
    outside_min_saving: float = 50
    # At most this many places (apps and shops) in one plan.
    max_places: int = 3
    # A product that is new to you counts this much dearer than its price when choosing
    # (0.05 = 5%), so a known one wins unless the new one is clearly cheaper.
    unfamiliar_markup: float = 0.05
    # With the "best" style for a kind of thing: the best-rated option (or the one you like) up to
    # this many times the cheapest one's price.
    best_max_times: float = 2.0
    # Products rated below this (stars out of 5, with at least min_ratings ratings) are left out.
    min_rating: float = 3.5
    min_ratings: int = 20
    # Each point of dislike (-1 don't like) makes a product count this much dearer (0.3 = 30%);
    # a hate blocks it. A like makes it count cheaper by the budget style's like_value per point.
    dislike_value: float = 0.3
    # How to spend, per category ("cheapest detergent, best coffee"; default balanced).
    styles: dict[str, StyleConfig] = {}

    def style(self, name: Optional[str]) -> StyleConfig:
        name = name or "balanced"
        return self.styles.get(name) or DEFAULT_STYLES.get(name) or DEFAULT_STYLES["balanced"]


class ShopsConfig(BaseModel):
    apps: list[AppSpec] = []
    stores: dict[str, FeeRules] = {}  # stores without a live app (Blinkit, BigBasket...) by name
    planner: PlannerConfig = PlannerConfig()


class UnknownAppError(KeyError):
    pass


def _make_zepto(spec: AppSpec, sign_in: Path) -> ShopApp:
    from app.shops.zepto import Zepto
    return Zepto(spec.id, spec.name, sign_in, spec.address_id)


def _make_instamart(spec: AppSpec, sign_in: Path) -> ShopApp:
    from app.shops.instamart import Instamart
    return Instamart(spec.id, spec.name, sign_in, spec.address_id)


ADAPTERS: dict[str, Callable[[AppSpec, Path], ShopApp]] = {"zepto": _make_zepto, "instamart": _make_instamart}


def _key(app_id: str) -> str:
    return f"shop:{app_id}"


class ShopRegistry:
    def __init__(self, config: ShopsConfig, shops_dir: Path, apps: Optional[dict[str, ShopApp]] = None):
        self.config = config
        self.shops_dir = shops_dir
        self._apps: dict[str, ShopApp] = dict(apps or {})

    @property
    def planner(self) -> PlannerConfig:
        return self.config.planner

    def specs(self) -> list[AppSpec]:
        return list(self.config.apps)

    def spec(self, app_id: str) -> AppSpec:
        for spec in self.config.apps:
            if spec.id == app_id:
                return spec
        raise UnknownAppError(f"Unknown shopping app '{app_id}'; known: {', '.join(self.ids()) or 'none'}")

    def ids(self) -> list[str]:
        return [spec.id for spec in self.config.apps]

    def sign_in_file(self, spec: AppSpec) -> Path:
        return Path(spec.sign_in_file) if spec.sign_in_file else self.shops_dir / f"{spec.id}.json"

    def app(self, app_id: str) -> ShopApp:
        if app_id not in self._apps:
            spec = self.spec(app_id)
            if spec.adapter not in ADAPTERS:
                raise UnknownAppError(f"No adapter '{spec.adapter}' for '{app_id}'; known: {', '.join(ADAPTERS)}")
            app = ADAPTERS[spec.adapter](spec, self.sign_in_file(spec))
            app.store_name = self.app_store(spec)
            self._apps[app_id] = app
        return self._apps[app_id]

    def enabled(self, session: Session, app_id: str) -> bool:
        row = session.get(Setting, _key(app_id))
        return row.value == "on" if row else self.spec(app_id).enabled

    def set_enabled(self, session: Session, app_id: str, on: Optional[bool], commit: bool = True) -> Optional[str]:
        """Switch an app on or off (None: back to shops.yaml). Returns the stored value before."""
        self.spec(app_id)
        row = session.get(Setting, _key(app_id))
        before = row.value if row else None
        if on is None:
            if row is not None:
                session.delete(row)
        else:
            row = row or Setting(key=_key(app_id), value="")
            row.value, row.updated_at = ("on" if on else "off"), utcnow()
            session.add(row)
        session.commit() if commit else session.flush()
        return before

    def active(self, session: Session) -> list[ShopApp]:
        """The apps switched on, in shops.yaml order."""
        return [self.app(spec.id) for spec in self.config.apps if self.enabled(session, spec.id)]

    def describe(self, session: Session) -> str:
        """The apps, for the command prompt."""
        if not self.config.apps:
            return ""
        return "Shopping apps:\n" + "\n".join(
            f"- {spec.id}: {spec.name} ({'used' if self.enabled(session, spec.id) else 'not used'} for prices)"
            for spec in self.config.apps)

    def by_name(self, said: str) -> Optional[AppSpec]:
        """"instamart", "swiggy", "Zepto" -> the app."""
        words = said.lower().split()
        for spec in self.config.apps:
            names = {spec.id.lower(), *spec.name.lower().split(), spec.name.lower()}
            if said.lower() in names or any(w in names for w in words):
                return spec
        return None

    def fee_rules(self, store_name: str) -> FeeRules:
        """Configured fees of a store: its app's, else the `stores` section's."""
        for spec in self.config.apps:
            if self.app_store(spec) == store_name:
                return spec.fees
        return self.config.stores.get(store_name, FeeRules())

    def app_store(self, spec: AppSpec) -> str:
        """The Store name an app's purchases go to."""
        return spec.store or {"zepto": "Zepto", "instamart": "Swiggy Instamart"}.get(spec.adapter, spec.name)


def resolve_shops_file() -> Optional[Path]:
    settings = get_settings()
    if settings.shops_file is not None:
        return settings.shops_file
    for candidate in ("shops.yaml", "../shops.yaml", "shops.example.yaml", "../shops.example.yaml"):
        if Path(candidate).is_file():
            return Path(candidate)
    try:  # next to models.yaml (on the Jetson: /config)
        beside = settings.resolve_models_file().parent / "shops.yaml"
    except FileNotFoundError:
        return None
    return beside if beside.is_file() else None


def load_config(path: Optional[Path]) -> ShopsConfig:
    if path is None:
        return ShopsConfig()
    return ShopsConfig.model_validate(yaml.safe_load(path.read_text()) or {})


@lru_cache
def get_shop_registry() -> ShopRegistry:
    """FastAPI dependency (tests override it)."""
    return ShopRegistry(load_config(resolve_shops_file()), get_settings().resolve_shops_dir())
