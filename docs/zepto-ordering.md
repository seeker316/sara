# Ordering the shopping list from Zepto

SARA can turn the shopping list into a real Zepto order: find each item, show the bill, and place
the order after someone taps **Approve**. This guide is for adding that to the backend. It uses
Zepto's own official server for AI tools ([zeptonow/mcp](https://github.com/zeptonow/mcp)).

The whole route was tried by hand from a laptop on 28 December 2026: a 4-item cash on delivery
order was found, billed, approved, placed and delivered. **Nothing is in the backend yet.**

## Read this first

1. **Every order is real.** Zepto has no practice mode.
2. **The sign-in alone can place orders.** Our sign-in asked only for `tools:read tools:write`, not
   for any order permission, and `create_order` still worked. SARA's own code is the only thing
   that stops an unwanted order.
3. **The cart does not show in the Zepto app.** Zepto keeps a separate cart for this connection
   (known problem: issues [111](https://github.com/zeptonow/mcp/issues/111) and
   [147](https://github.com/zeptonow/mcp/issues/147)). So the order has to be approved in SARA, not
   in the Zepto app.
4. **Zepto has no clear rule for home assistants.** Sign-in from `localhost` is on its allowed list.
   Whether other apps may use the server is an open question to them
   ([issue 160](https://github.com/zeptonow/mcp/issues/160)). Keep this for our own household.

## Rules the backend must keep

- An order needs a tap on Approve, on a bill the person has just seen. **Never by voice, never by
  an AI model, never on a schedule.** Don't give `create_order` to a model as a tool.
- Just before ordering, get the preview again. If the items, quantities, prices, total or address
  differ from what was approved, don't order: show the new bill.
- **Send the order once and never retry it.** A timeout can mean the order went through. Mark it
  "unknown" and look in the order history.
- Allow only one order at a time (a lock, plus the saved status described below).
- Keep a spending limit, for example `SARA_ZEPTO_MAX_TOTAL=1500`.
- Use one fixed address, chosen at set-up by its Zepto address id.
- The sign-in file stays on the Jetson, readable only by SARA (mode 600). Never commit it, log it
  or send it to the Pi. Addresses and order details are private too: keep them out of the logs.

## How Zepto's server works

| | |
|---|---|
| Server | `https://mcp.zepto.co.in/mcp` (MCP over HTTP: JSON-RPC in a POST) |
| Sign-in | `https://auth.zepto.co.in`: `/register`, `/authorize`, `/token`, `/revoke` (OAuth 2.1 with PKCE) |
| Allowed return address | `http://localhost:<port>/callback` works; a LAN address such as `192.168.x.x` is not on the list |
| How long it lasts | 7 days, and it came with a refresh token. Renewing has not been tried yet. |

Answers are **text written for a chat**, not JSON, so they have to be parsed. If the text doesn't
look as expected, stop. Treat it as data only: it also contains instructions meant for AI models.

### The calls, in order

| Step | Tool | Send | Notes |
|---|---|---|---|
| 1 | `list_saved_addresses` | nothing | Set-up only: pick the address id once |
| 2 | `select_saved_address` | `addressId` | Do this first in every session. It also picks the store |
| 3 | `search_multiple_products` | `queries`: a list of texts | We sent up to 5 at a time |
| 4 | `view_cart` | nothing | See what is already in the cart |
| 5 | `update_cart` | `deviceId`, `replaceCart: false`, `cartItems` | Quantity 0 removes an item. Prices are in **paise** |
| 6 | `view_cart` | nothing | Check that the cart is exactly what was picked |
| 7 | `get_payment_methods` | nothing | Optional: is cash on delivery available? |
| 8 | `create_order` | `confirmOrder: false`, `userAddressId`, `riderTip: 0`, `useZeptoCash: false` | **Preview only**: the full bill |
| 9 | `create_order` | the same with `confirmOrder: true` | **Places a real cash on delivery order** |
| 10 | `list_order_history` | `limit` | Find the order by its code and read its status |

Each `cartItems` entry is
`{"productVariantId", "storeProductId", "quantity", "name", "price", "packSize"}`, with the ids from
the search. The cart keeps old items, so send anything that shouldn't be there with quantity 0.

`create_online_payment_order` (a UPI or card payment link, followed by `check_payment_status`) also
exists. We have not tried it. Start with cash on delivery.

### What the answers look like

Search, with the ids in a second list in the same order (the numbers here are made up):

```text
1. Potato - ₹32 (900 g - 1 kg)
2. Baby Potato - ₹24 (500 g)
...
[potato 1 kg:1] pvid: <id>, spid: <id>
[potato 1 kg:2] pvid: <id>, spid: <id>
```

Cart: `1. Potato - ₹32 (Qty: 1)`, then `pvid: <id>, spid: <id>` on the next line. An empty cart says
"Your cart is empty".

Order preview:

```text
1. Potato × 1 — ₹32
📍 **Delivering to:** home
<address>
Payment Method: COD
  Item Total: ₹253
  Item Discount: -₹46
  Delivery Fee: FREE (was ₹35)
  Packaging Fee: ₹13
**Amount To Pay: ₹220**
```

Order placed (`Status` was `INITIATED`; the order history said `CONFIRMED` within a minute):

```text
✅ Order Placed Successfully!
Order Code: <code>
Status: INITIATED
Total: ₹220
Payment: COD
```

`list_order_history` gives JSON after a title line. Each order has `id`, `code`, `formattedStatus`,
`grandTotalAmount` (paise) and `productsNamesAndCounts`.

## A client to start from

It needs only `httpx`, which the backend already has. It could go in `backend/app/zepto/client.py`.

This exact code was run against the real Zepto for connecting, searching and reading the cart. Filling
the cart, the bill, ordering, a changed price, a timeout and renewing the sign-in were run against a
pretend Zepto. The real order was placed by an earlier script that made the same calls.

```python
"""Talks to Zepto's official MCP server. Only place_order() can spend money."""
import json
import os
import re
import time

import httpx

MCP, AUTH, RESOURCE = "https://mcp.zepto.co.in/mcp", "https://auth.zepto.co.in", "https://mcp.zepto.co.in"
SAFE = {"list_saved_addresses", "select_saved_address", "search_multiple_products", "view_cart", "update_cart",
        "get_payment_methods", "list_order_history"}
PRODUCT = re.compile(r"^\s*(\d+)\. (.+) - ₹([\d,.]+) \((.+?)\)(.*)$", re.M)
IDS = re.compile(r"^\s*\[(.+):(\d+)\] pvid: (\S+), spid: (\S+)", re.M)
IN_CART = re.compile(r"(\d+)\. (.+) - ₹([\d,.]+) \(Qty: (\d+)\)\s*\n\s*pvid: (\S+), spid: (\S+)")
BILL_LINE = re.compile(r"^\d+\. (.+) × (\d+) — ₹([\d,.]+)", re.M)


class ZeptoError(Exception):
    """Zepto refused, or its answer didn't look as expected."""


class SignInEnded(ZeptoError):
    """Someone has to sign in again."""


class OrderUnknown(ZeptoError):
    """The order was sent, but it isn't clear whether it was placed. Never send it again."""


def paise(rupees: str) -> int:
    return round(float(rupees.replace(",", "")) * 100)


class Zepto:
    def __init__(self, session_file: str):
        self.file = session_file
        try:
            with open(session_file) as f:
                self.session = json.load(f)
        except FileNotFoundError:
            raise SignInEnded("Not signed in") from None
        self.http = httpx.Client(timeout=40, follow_redirects=False)
        self.mcp_session = None
        self.number = 0

    def _save(self):
        with open(os.open(self.file + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(self.session, f)
        os.replace(self.file + ".new", self.file)

    def _renew(self):
        reply = self.http.post(AUTH + "/token", data={
            "grant_type": "refresh_token", "refresh_token": self.session.get("refresh") or "",
            "client_id": self.session["client"], "resource": RESOURCE})
        if reply.status_code != 200:
            raise SignInEnded("The Zepto sign-in has ended")
        got = reply.json()
        self.session.update(access=got["access_token"], refresh=got.get("refresh_token") or self.session["refresh"],
                            lasts=got.get("expires_in"), since=time.time())
        self._save()

    def _rpc(self, method: str, params: dict, notify: bool = False):
        self.number += 1
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            body["id"] = self.number
        headers = {"Authorization": "Bearer " + self.session["access"], "MCP-Protocol-Version": "2025-06-18",
                   "Accept": "application/json, text/event-stream"}
        if self.mcp_session:
            headers["Mcp-Session-Id"] = self.mcp_session
        reply = self.http.post(MCP, json=body, headers=headers)
        if reply.status_code == 401:
            raise SignInEnded("The Zepto sign-in has ended")
        if reply.status_code >= 300:
            raise ZeptoError(f"Zepto answered {reply.status_code}")
        self.mcp_session = reply.headers.get("Mcp-Session-Id") or self.mcp_session
        if notify:
            return None
        text = reply.text
        if "event-stream" in reply.headers.get("Content-Type", ""):
            events = ["\n".join(line[5:].strip() for line in event.splitlines() if line.startswith("data:"))
                      for event in text.replace("\r\n", "\n").split("\n\n")]
            text = next((e for e in events if e and json.loads(e).get("id") == self.number), "{}")
        answer = json.loads(text)
        if "result" not in answer:
            raise ZeptoError("Zepto could not do that")
        return answer["result"]

    def connect(self, address_id: str):
        """Start a session for this address. This is the only place that renews the sign-in."""
        hello = {"protocolVersion": "2025-06-18", "capabilities": {},
                 "clientInfo": {"name": "home-cart", "version": "0.1"}}
        try:
            self._rpc("initialize", hello)
        except SignInEnded:
            self._renew()
            self.mcp_session = None
            self._rpc("initialize", hello)
        self._rpc("notifications/initialized", {}, notify=True)
        self.address_id = address_id
        self.call("select_saved_address", addressId=address_id)

    def _tool(self, name: str, arguments: dict) -> str:
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        text = "\n".join(part.get("text", "") for part in result.get("content", []))
        if result.get("isError"):
            raise ZeptoError(text[:300])
        return text

    def call(self, name: str, **arguments) -> str:
        if name not in SAFE:
            raise ZeptoError(f"{name} is not allowed here")
        return self._tool(name, arguments)

    def search(self, queries: list[str]) -> dict[str, list[dict]]:
        text = self.call("search_multiple_products", queries=queries)
        shown, ids, found = PRODUCT.findall(text), IDS.findall(text), {q: [] for q in queries}
        if len(shown) != len(ids) or any(a[0] != b[1] for a, b in zip(shown, ids)):
            raise ZeptoError("Zepto's search answer has changed")
        for (_, name, price, pack, note), (query, _, pvid, spid) in zip(shown, ids):
            if not re.search(r"out of stock|sold out|unavailable", note, re.I):
                found.setdefault(query, []).append(
                    {"name": name, "price": paise(price), "pack": pack, "pvid": pvid, "spid": spid})
        return found

    def cart(self) -> list[dict]:
        text = self.call("view_cart")
        items = [{"name": n, "price": paise(p), "qty": int(q), "pvid": v, "spid": s}
                 for _, n, p, q, v, s in IN_CART.findall(text)]
        if not items and "empty" not in text.lower():
            raise ZeptoError("Zepto's cart answer has changed")
        return items

    def fill_cart(self, picks: list[dict]):
        """Make the cart exactly these picks: products from search(), each with a "qty"."""
        wanted = {p["pvid"]: p["qty"] for p in picks}
        if len(wanted) != len(picks) or not all(q > 0 for q in wanted.values()):
            raise ZeptoError("Each product once, with a quantity")
        items = [{"productVariantId": p["pvid"], "storeProductId": p["spid"], "quantity": p["qty"],
                  "name": p["name"], "price": p["price"], "packSize": p["pack"]} for p in picks]
        items += [{"productVariantId": c["pvid"], "storeProductId": c["spid"], "quantity": 0, "name": c["name"],
                   "price": c["price"]} for c in self.cart() if c["pvid"] not in wanted]
        self.call("update_cart", deviceId="sara", replaceCart=False, cartItems=items)
        if {c["pvid"]: c["qty"] for c in self.cart()} != wanted:
            raise ZeptoError("The cart does not match what was picked")

    def _order(self, confirm: bool) -> str:
        return self._tool("create_order", {"confirmOrder": confirm, "userAddressId": self.address_id,
                                           "riderTip": 0, "useZeptoCash": False})

    def bill(self) -> dict:
        """The preview. Places nothing. Plain lists and numbers, so it is still equal after JSON."""
        text = self._order(False)
        total = re.search(r"Amount To Pay: ₹([\d,.]+)", text)
        address = re.search(r"\*\*Delivering to:\*\* (.+\n.+)", text)
        lines = sorted([n, int(q), paise(p)] for n, q, p in BILL_LINE.findall(text))
        fees = [list(f) for f in re.findall(r"^\s*([A-Z][A-Za-z ]+(?:Fee|Charge|Total|Discount)): (.+)$", text, re.M)]
        if not (total and address and lines and "Payment Method: COD" in text):
            raise ZeptoError("Zepto's bill has changed")
        return {"lines": lines, "fees": fees, "total": paise(total[1]), "address": address[1]}

    def place_order(self, approved: dict) -> str:
        """Places a REAL order, only if the bill is still the approved one. Returns the order code.
        Call it once per approval. After OrderUnknown, look in list_order_history."""
        if self.bill() != approved:
            raise ZeptoError("The bill has changed. Show the new one")
        try:
            code = re.search(r"Order Code: (\S+)", self._order(True))
        except Exception as e:
            raise OrderUnknown(str(e)) from e
        if not code:
            raise OrderUnknown("No order code in the answer")
        return code[1]
```

## Signing in

Zepto sends the browser back to `localhost`, so run the sign-in on the Jetson and open the page on a
laptop through an SSH tunnel. The sign-in then never leaves the Jetson:

```bash
ssh -L 8765:localhost:8765 <user>@<jetson>     # on the laptop; run the sign-in script in this window
```

Open the address it prints in the laptop's browser, and enter the phone number and OTP on Zepto's own
page. The tunnel has not been tried yet: our test signed in on the laptop itself. If the script runs
in the container, publish the port on the Jetson only (`127.0.0.1:8765:8765`) and set `LISTEN` to
`0.0.0.0`.

```python
"""python login.py <session file>"""
import base64, hashlib, http.server, json, os, secrets, sys, time, urllib.parse

import httpx

AUTH, RESOURCE = "https://auth.zepto.co.in", "https://mcp.zepto.co.in"
LISTEN, BACK, SCOPE = "127.0.0.1", "http://localhost:8765/callback", "tools:read tools:write"

reply = httpx.post(AUTH + "/register", json={
    "client_name": "Home cart", "redirect_uris": [BACK], "scope": SCOPE, "token_endpoint_auth_method": "none",
    "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})
reply.raise_for_status()
client, state, proof = reply.json()["client_id"], secrets.token_urlsafe(24), secrets.token_urlsafe(48)
challenge = base64.urlsafe_b64encode(hashlib.sha256(proof.encode()).digest()).decode().rstrip("=")
print("Open this address:\n\n" + AUTH + "/authorize?" + urllib.parse.urlencode({
    "response_type": "code", "client_id": client, "redirect_uri": BACK, "scope": SCOPE, "state": state,
    "code_challenge": challenge, "code_challenge_method": "S256", "resource": RESOURCE}), flush=True)
answer = {}


class Back(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        got = dict(urllib.parse.parse_qsl(url.query))
        good = url.path == "/callback" and secrets.compare_digest(got.get("state", "").encode(), state.encode())
        if good:
            answer.update(got)
        self.send_response(200 if good else 404)
        self.end_headers()
        self.wfile.write(b"Done. You can close this page." if good else b"Not found")

    def log_message(self, *args):
        pass  # the address holds the sign-in code: never log it


with http.server.HTTPServer((LISTEN, 8765), Back) as server:
    server.timeout, end = 5, time.time() + 600
    while not answer and time.time() < end:
        server.handle_request()
if "code" not in answer:
    raise SystemExit("Not signed in")
reply = httpx.post(AUTH + "/token", data={
    "grant_type": "authorization_code", "code": answer["code"], "redirect_uri": BACK, "client_id": client,
    "code_verifier": proof, "resource": RESOURCE})
reply.raise_for_status()
got = reply.json()
with open(os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
    json.dump({"client": client, "access": got["access_token"], "refresh": got.get("refresh_token"),
               "lasts": got.get("expires_in"), "since": time.time()}, f)
print("Signed in.")
```

To sign out, POST `token` (the refresh token) and `client_id` to `/revoke`, then delete the file.

## Suggested endpoints

All need `X-Sara-Token`, like the rest. The Pi and phone screens on `home-app` would be built on these.

| Endpoint | What it does |
|---|---|
| `GET /zepto` | `{"signed_in": true, "address_label": "home"}` |
| `POST /zepto/match` | Takes shopping entry ids (empty = all open ones). For each entry: the best product, a quantity, a `sure` flag and the other choices. Changes nothing |
| `POST /zepto/bill` | Takes `[{"shopping_id", "pvid", "spid", "qty"}]`. Fills the cart, saves the bill, and returns it with a `bill_id` that ends after 10 minutes |
| `POST /zepto/orders` | Takes `{"bill_id"}`. Places the order once. `409` with the new bill if something changed |
| `GET /zepto/orders/{id}` | The status, from `list_order_history` |
| `POST /zepto/orders/{id}/arrived` | Records the purchase and adds the stock |

### Two new tables

- **zeptochoice**: `product_id` or the entry's text, `pvid`, `name`, `pack`. When someone corrects a
  match, remember it and use it next time if it still comes up in the search. Get `spid` from a new
  search each time; it belongs to the store.
- **zeptoorder**: `bill` (JSON), `status`, `code`, `total`, `created_at`, `person_id`. The status goes
  `billed` → `sending` → `placed` → `arrived`, or `changed`, `failed`, `unknown`.

**Save `sending` before calling Zepto**, in one step that only succeeds from `billed`. A double tap
then can't order twice, and a restart halfway leaves a `sending` row to check instead of a lost
order. While a row is `sending` or `unknown`, refuse new orders.

### Matching items

This simple rule picked sensible products for the 5 everyday items we tried:

1. Search for the entry's name with its `quantity_note` ("potato 1 kg").
2. Keep products whose name has **every** word asked for. If none has, pick nothing and ask.
3. Prefer the fewest extra words ("Onion" before "Onion Combo"), then the lowest cost for the amount.
4. Packs = amount wanted ÷ pack size, rounded up. 1 kg from 500 g packs is 2. For "900 g - 1 kg",
   use the larger number. If the units can't be compared, use 1 and set `sure` to false.

It knows nothing about brands: for milk it chose one that costs more than people may expect. That is
why corrections should be remembered. Spelling matters as well ("aalu bujiya" had to become "aloo
bhujia"), so a model can tidy the search words. It must not choose the quantity or place the order.

### After the order

- Don't add stock when the order is placed, because items can be missing. Do it on **arrived**.
- Record it the way `POST /purchases` does: `store_name: "Zepto"` (it's already one of the usual
  stores), one line per item with `product_id`, `count`, `count_kind: "package"`, `package_size`,
  `package_unit` and `price`, and the delivery and packaging fees as `charges`. Our `price` is what
  the **whole line** cost, in rupees, not paise.
- Adding stock ticks off list entries that have a `product_id`. Tick off free-text entries with
  `POST /shopping/{id}/done`.

## Things that can go wrong

| What | What to do |
|---|---|
| Zepto answers 401 | Renew once with the refresh token, otherwise ask for a new sign-in. Never renew and retry in the middle of an order |
| An answer can't be parsed | Zepto changed its text. Stop and say so; don't guess |
| `OrderUnknown` (no clear answer to the order call) | Mark it `unknown`, read `list_order_history`, let a person decide |
| "Cart is not deliverable" | Reported when items come from different stores ([issue 148](https://github.com/zeptonow/mcp/issues/148)). We haven't seen it |
| `SELECT_A_VALID_ADDRESS` | Reported for some addresses ([issue 35](https://github.com/zeptonow/mcp/issues/35)). We haven't seen it |
| Delivery fee appears | Ours was free from ₹199 of items. The preview says how much is missing, which is worth showing |

## Not tried yet

- Renewing the sign-in after 7 days, and signing in through the SSH tunnel
- Paying online, cancelling an order, and an item running out between the bill and the order
- `replaceCart: true`, and long lists

## Building it safely

1. `GET /zepto`, `match` and `bill`. These can't order anything.
2. Tests with a pretend Zepto: a changed price, a double tap, a timeout and a restart during
   `sending`. Each must end with one order at most.
3. `orders`, switched off by default (`SARA_ZEPTO_ORDERS=false`), then one small real order that
   someone at home has agreed to.
4. The screens on the Pi and phone.
