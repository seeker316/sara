"""Swiggy Instamart, through Swiggy's official MCP server (mcp.swiggy.com/builders).

Answers are JSON (structuredContent). Products can carry a star rating and how many people
rated them, which the planner uses.

Two cautions from Swiggy's own pages:
- Its manifest says third-party app development "is not permitted at this time", while its
  developer guide allows localhost development. This adapter is off until someone at home has
  checked with Swiggy (builders@swiggy.in).
- update_cart replaces the whole cart of your Instamart account, the one the app on your phone
  shows. So a bill here empties whatever you had put in the cart yourself.
"""

import re
from pathlib import Path
from typing import Any, Optional

from app.shops.base import Bill, BillLine, Fee, Offer, Pick, ShopApp, ShopError
from app.shops.mcp import McpClient
from app.shops.packs import readings

SERVER, TOKEN_URL = "https://mcp.swiggy.com/im", "https://mcp.swiggy.com/auth/token"
ALLOWED = {"get_addresses", "search_products", "get_cart", "update_cart", "your_go_to_items", "get_orders"}
_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _money(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)):
        return float(value)
    match = _NUMBER.search(str(value or ""))
    return round(float(match.group().replace(",", "")), 2) if match else None


def _count(value: Any) -> Optional[int]:
    """"1.2k" -> 1200, "(345)" -> 345."""
    text = str(value or "").strip().lower().replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*([kml]?)", text)
    if not match:
        return None
    scale = {"k": 1_000, "l": 100_000, "m": 1_000_000}.get(match.group(2), 1)
    return int(float(match.group(1)) * scale)


def _data(result: dict) -> dict:
    data = result.get("data")
    if not isinstance(data, dict):
        raise ShopError("Instamart's answer has changed")
    if data.get("success") is False:
        raise ShopError("Instamart could not do that")
    return data.get("data", data) if isinstance(data.get("data"), dict) else data


def parse_products(data: dict, app_id: str = "instamart") -> list[Offer]:
    products = data.get("products")
    if not isinstance(products, list):
        raise ShopError("Instamart's search answer has changed")
    offers = []
    for product in products:
        for variation in product.get("variations") or []:
            if not variation.get("isInStockAndAvailable", product.get("inStock", True)):
                continue
            price = variation.get("price") or {}
            pay = _money(price.get("offerPrice")) or _money(price.get("mrp"))
            if pay is None or not variation.get("spinId"):
                continue
            pack = str(variation.get("quantityDescription") or "")
            amounts = readings(pack)
            base, quantity = amounts[0] if amounts else (None, None)
            rating = variation.get("rating") or {}
            stars = _money(rating.get("value"))
            offers.append(Offer(
                app_id=app_id, key=str(variation["spinId"]),
                name=str(variation.get("displayName") or product.get("displayName") or "").strip(),
                brand=variation.get("brandName") or product.get("brand"), price=pay, mrp=_money(price.get("mrp")),
                pack=pack, quantity=quantity, base_unit=base,
                rating=stars if stars is not None and 0 < stars <= 5 else None,
                rating_count=_count(rating.get("count")),
                ref={"spinId": variation["spinId"], "skuId": variation.get("skuId")}))
    return offers


def parse_bill(data: dict, app_id: str = "instamart") -> Bill:
    breakdown = data.get("billBreakdown") or {}
    to_pay = _money((breakdown.get("toPay") or {}).get("value"))
    if to_pay is None:
        raise ShopError("Instamart's bill has changed")
    items_total, discount, fees = None, 0.0, []
    for row in breakdown.get("lineItems") or []:
        label, value = str(row.get("label") or "").strip(), str(row.get("value") or "")
        amount = _money(value)
        low = label.lower()
        if "item" in low and "total" in low:
            items_total = amount
        elif "discount" in low or "saving" in low or (amount is not None and amount < 0):
            discount += abs(amount or 0)
        elif "free" in value.lower():
            fees.append(Fee(name=label, amount=0, was=amount))
        elif amount is not None:
            fees.append(Fee(name=label, amount=amount))
    lines = []
    for item in data.get("items") or data.get("cartItems") or []:
        price = _money(item.get("finalPrice") or item.get("price") or item.get("offerPrice"))
        if price is not None:
            lines.append(BillLine(name=str(item.get("displayName") or item.get("name") or ""),
                                  quantity=int(item.get("quantity") or 1), price=price))
    if items_total is not None:
        items_total = round(items_total - discount, 2)
    return Bill(app_id=app_id, lines=lines, items_total=items_total, fees=fees, total=to_pay)


class Instamart(ShopApp):
    store_name = "Swiggy Instamart"
    bill_touches_app_cart = True

    def __init__(self, app_id: str, name: str, sign_in_file: Path, address_id: Optional[str],
                 client: Optional[McpClient] = None):
        self.id, self.name = app_id, name
        self.address_id = address_id
        self.client = client or McpClient(SERVER, TOKEN_URL, sign_in_file, ALLOWED, json_token_body=True)

    def signed_in(self) -> bool:
        return self.client.signed_in() and bool(self.address_id)

    def search(self, queries: list[str]) -> dict[str, list[Offer]]:
        if not self.address_id:
            raise ShopError("No Instamart address set (address_id in shops.yaml)")
        return {query: parse_products(_data(self.client.call("search_products", query=query,
                                                             addressId=self.address_id)), self.id)
                for query in queries}

    def bill(self, picks: list[Pick]) -> Bill:
        if len({p.offer.key for p in picks}) != len(picks) or not all(p.packs > 0 for p in picks):
            raise ShopError("Each product once, with a quantity")
        items = [{"spinId": p.offer.ref["spinId"], "skuId": p.offer.ref.get("skuId"), "quantity": p.packs}
                 for p in picks]
        self.client.call("update_cart", items=items, selectedAddressId=self.address_id)
        return parse_bill(_data(self.client.call("get_cart")), self.id)
