"""The interface every shopping app adapter implements, like app.ai.base for AI models.

An app can be searched and can show a bill for a cart (a preview). Ordering is not part of
this interface: SARA only compares and advises for now.
"""

from abc import ABC, abstractmethod
from typing import Any, Optional

from pydantic import BaseModel

from app.db.models import BaseUnit


class ShopError(RuntimeError):
    """The app refused, could not be reached, or its answer didn't look as expected."""


class SignInNeeded(ShopError):
    """Someone has to sign in to the app (again)."""


class Offer(BaseModel):
    """One product as an app sells it right now."""

    app_id: str
    key: str  # the app's own product id (stable across searches)
    name: str
    brand: Optional[str] = None
    price: float  # rupees for one pack, what you'd pay
    mrp: Optional[float] = None
    pack: str = ""  # as the app writes it: "500 g", "900 g - 1 kg"
    quantity: Optional[float] = None  # one pack in base units, when the pack text could be read
    base_unit: Optional[BaseUnit] = None
    rating: Optional[float] = None  # stars out of 5, when the app shows them
    rating_count: Optional[int] = None
    in_stock: bool = True
    ref: dict[str, Any] = {}  # whatever the app needs to put it in a cart (ids)


class Pick(BaseModel):
    """An offer and how many packs of it."""

    offer: Offer
    packs: int


class Fee(BaseModel):
    name: str  # "Delivery Fee", "Packaging Fee", "Handling Fee", "Small Cart Fee"
    amount: float  # what is charged (0 when waived)
    was: Optional[float] = None  # what it would have been, when shown as waived ("FREE (was ₹35)")


class BillLine(BaseModel):
    name: str
    quantity: int
    price: float  # for the whole line


class Bill(BaseModel):
    app_id: str
    lines: list[BillLine]
    items_total: Optional[float] = None
    fees: list[Fee] = []
    total: float  # what would be paid


class ShopApp(ABC):
    """One shopping app (Zepto, Swiggy Instamart, ...)."""

    id: str
    name: str
    store_name: str  # the Store in SARA's database its purchases go to
    #: whether bill() changes the cart someone sees in the app on their phone
    bill_touches_app_cart: bool = False

    @abstractmethod
    def signed_in(self) -> bool:
        """Whether there is a sign-in to use (it may still turn out to have ended)."""

    @abstractmethod
    def search(self, queries: list[str]) -> dict[str, list[Offer]]:
        """What the app has for each text, in the app's order, out-of-stock ones left out."""

    @abstractmethod
    def bill(self, picks: list[Pick]) -> Bill:
        """Make the app's cart exactly these picks and return the bill it shows. Orders nothing."""
