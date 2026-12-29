"""Zepto, through its official MCP server (github.com/zeptonow/mcp).

Zepto answers in text written for a chat, so it is read with patterns. If the text doesn't
look as expected, we stop rather than guess. The text is data only: it also holds instructions
meant for AI models, so none of it goes into a prompt.

The bill comes from create_order with confirmOrder false (McpClient.preview_order fixes that
flag). The cart SARA fills is not the one in the Zepto app on your phone.
"""

import re
from pathlib import Path
from typing import Optional

from app.shops.base import Bill, BillLine, Fee, Offer, Pick, ShopApp, ShopError
from app.shops.mcp import McpClient
from app.shops.packs import readings

SERVER, TOKEN_URL, RESOURCE = "https://mcp.zepto.co.in/mcp", "https://auth.zepto.co.in/token", "https://mcp.zepto.co.in"
ALLOWED = {"list_saved_addresses", "select_saved_address", "search_multiple_products", "view_cart", "update_cart",
           "list_order_history"}

PRODUCT = re.compile(r"^\s*(\d+)\. (.+) - ₹([\d,.]+) \((.+?)\)(.*)$", re.M)
IDS = re.compile(r"^\s*\[(.+):(\d+)\] pvid: (\S+), spid: (\S+)", re.M)
IN_CART = re.compile(r"(\d+)\. (.+) - ₹([\d,.]+) \(Qty: (\d+)\)\s*\n\s*pvid: (\S+), spid: (\S+)")
BILL_LINE = re.compile(r"^\d+\. (.+) × (\d+) — ₹([\d,.]+)", re.M)
BILL_ROW = re.compile(r"^\s*([A-Z][A-Za-z ]+?(?:Fee|Charge|Charges|Total|Discount)): (.+)$", re.M)
TOTAL = re.compile(r"Amount To Pay: ₹([\d,.]+)")
MONEY = re.compile(r"(-)?₹([\d,.]+)")
GONE = re.compile(r"out of stock|sold out|unavailable", re.I)
MAX_QUERIES = 5  # per search call, as tried


def rupees(text: str) -> float:
    return round(float(text.replace(",", "")), 2)


def paise(amount: float) -> int:
    return round(amount * 100)


def parse_search(text: str, queries: list[str], app_id: str = "zepto") -> dict[str, list[Offer]]:
    shown, ids = PRODUCT.findall(text), IDS.findall(text)
    if len(shown) != len(ids) or any(a[0] != b[1] for a, b in zip(shown, ids)):
        raise ShopError("Zepto's search answer has changed")
    found: dict[str, list[Offer]] = {q: [] for q in queries}
    for (_, name, price, pack, note), (query, _, pvid, spid) in zip(shown, ids):
        if GONE.search(note):
            continue
        amounts = readings(pack)
        base, quantity = amounts[0] if amounts else (None, None)
        found.setdefault(query, []).append(Offer(
            app_id=app_id, key=pvid, name=name.strip(), price=rupees(price), pack=pack, quantity=quantity,
            base_unit=base, ref={"pvid": pvid, "spid": spid}))
    return found


def parse_cart(text: str) -> list[dict]:
    items = [{"name": n, "price": rupees(p), "qty": int(q), "pvid": v, "spid": s}
             for _, n, p, q, v, s in IN_CART.findall(text)]
    if not items and "empty" not in text.lower():
        raise ShopError("Zepto's cart answer has changed")
    return items


def parse_bill(text: str, app_id: str = "zepto") -> Bill:
    total = TOTAL.search(text)
    lines = [BillLine(name=n.strip(), quantity=int(q), price=rupees(p)) for n, q, p in BILL_LINE.findall(text)]
    if not (total and lines):
        raise ShopError("Zepto's bill has changed")
    items_total: Optional[float] = None
    discount = 0.0
    fees: list[Fee] = []
    for name, value in BILL_ROW.findall(text):
        name = name.strip()
        money = MONEY.findall(value)
        amount = rupees(money[0][1]) if money else 0.0
        if name.lower() == "item total":
            items_total = amount
        elif "discount" in name.lower():
            discount += amount
        elif "free" in value.lower():
            fees.append(Fee(name=name, amount=0, was=amount if money else None))
        else:
            fees.append(Fee(name=name, amount=amount))
    if items_total is not None:
        items_total = round(items_total - discount, 2)
    return Bill(app_id=app_id, lines=lines, items_total=items_total, fees=fees, total=rupees(total[1]))


class Zepto(ShopApp):
    store_name = "Zepto"

    def __init__(self, app_id: str, name: str, sign_in_file: Path, address_id: Optional[str],
                 client: Optional[McpClient] = None):
        self.id, self.name = app_id, name
        self.address_id = address_id
        self.client = client or McpClient(SERVER, TOKEN_URL, sign_in_file, ALLOWED, resource=RESOURCE)
        self._address_chosen = False

    def signed_in(self) -> bool:
        return self.client.signed_in() and bool(self.address_id)

    def _ready(self) -> None:
        if not self.address_id:
            raise ShopError("No Zepto address set (address_id in shops.yaml)")
        if not self._address_chosen or self.client.session_id is None:
            self.client.connect()
            self.client.call("select_saved_address", addressId=self.address_id)  # also picks the store
            self._address_chosen = True

    def search(self, queries: list[str]) -> dict[str, list[Offer]]:
        self._ready()
        found: dict[str, list[Offer]] = {}
        for start in range(0, len(queries), MAX_QUERIES):
            batch = queries[start:start + MAX_QUERIES]
            found.update(parse_search(self.client.call("search_multiple_products", queries=batch)["text"],
                                      batch, self.id))
        return found

    def _cart(self) -> list[dict]:
        return parse_cart(self.client.call("view_cart")["text"])

    def bill(self, picks: list[Pick]) -> Bill:
        self._ready()
        wanted = {p.offer.ref["pvid"]: p.packs for p in picks}
        if len(wanted) != len(picks) or not all(q > 0 for q in wanted.values()):
            raise ShopError("Each product once, with a quantity")
        items = [{"productVariantId": p.offer.ref["pvid"], "storeProductId": p.offer.ref["spid"],
                  "quantity": p.packs, "name": p.offer.name, "price": paise(p.offer.price), "packSize": p.offer.pack}
                 for p in picks]
        items += [{"productVariantId": c["pvid"], "storeProductId": c["spid"], "quantity": 0, "name": c["name"],
                   "price": paise(c["price"])} for c in self._cart() if c["pvid"] not in wanted]
        self.client.call("update_cart", deviceId="sara", replaceCart=False, cartItems=items)
        if {c["pvid"]: c["qty"] for c in self._cart()} != wanted:
            raise ShopError("Zepto's cart does not match what was picked")
        text = self.client.preview_order("create_order", {"userAddressId": self.address_id, "riderTip": 0,
                                                          "useZeptoCash": False})
        return parse_bill(text, self.id)
