"""The household's inventory, kept by the backend on the Jetson.

The screen and phones ask sara_api.py; when SARA_BACKEND_URL is set, these functions answer from
the backend instead of the Pi's own database. Nothing is stored here, so there is one inventory.
The backend counts in g, ml and pcs; people see kg and L once there is a kilo or a litre.
"""
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

from common import ApiError, clean_barcode, clean_name, number

URL = os.environ.get("SARA_BACKEND_URL", "").rstrip("/")
TOKEN = os.environ.get("SARA_BACKEND_TOKEN", "")
BASE = {"pcs": ("pcs", 1), "g": ("g", 1), "kg": ("g", 1000), "ml": ("ml", 1), "L": ("ml", 1000)}
# The backend's categories -> the ones on our buttons. The first of each is used for new items.
CATEGORIES = [
    ("vegetables", "Vegetables"), ("fruits", "Fruit"), ("dairy", "Dairy"), ("eggs", "Dairy"),
    ("beverages", "Drinks"), ("staples", "Grains"), ("bakery", "Grains"), ("spices", "Spices"),
    ("snacks", "Snacks"), ("ready to eat", "Snacks"), ("household & cleaning", "Household"),
    ("personal care", "Household"), ("other", "Other")]


def ask(method, path, body=None, timeout=8, kind="application/json"):
    """One request to the backend. Its own explanation is passed on when it has one."""
    if body is not None and not isinstance(body, bytes):
        body = json.dumps(body).encode()
    request = urllib.request.Request(URL + path, body, {
        "Content-Type": kind, "X-Sara-Token": TOKEN, "Accept": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read(5000000).decode() or "null")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read(100000).decode())["detail"]
        except (OSError, ValueError, KeyError, TypeError):
            detail = None
        sys.stderr.write("backend {} {}: HTTP {} {}\n".format(method, path.split("?")[0], e.code, detail))
        if e.code in (401, 403):
            raise ApiError(502, "The Jetson backend refused SARA's key.")
        if isinstance(detail, str) and e.code in (404, 409, 413, 422, 502, 503):
            raise ApiError(e.code, detail[:200])
        raise ApiError(502, "The Jetson backend could not do that. Try again.")
    except (OSError, ValueError) as e:
        sys.stderr.write("backend {} {}: {!r}\n".format(method, path.split("?")[0], e))
        late = isinstance(e, socket.timeout) or isinstance(getattr(e, "reason", None), socket.timeout)
        if late and method != "GET":
            raise ApiError(504, "The Jetson was too slow to answer. Check the list before trying again.")
        raise ApiError(504 if late else 502, "The Jetson took too long. Try again." if late
                       else "Can't reach the Jetson backend.")


def show(value, base):
    """An amount and unit for people: 1500, "g" -> 1.5, "kg"."""
    if value >= 1000 and base in ("g", "ml"):
        return round(value / 1000, 3), "kg" if base == "g" else "L"
    return round(value, 3), base


def label(product):
    name, brand = str(product.get("name") or "").strip(), str(product.get("brand") or "").strip()
    return name if not brand or brand.lower() in name.lower() else brand + " " + name


def category(name):
    return dict(CATEGORIES).get(str(name or "").lower(), "Other")


def same(a, b):
    return " ".join(a.lower().split()) == " ".join(b.lower().split())


def who(body):
    return "SARA on a phone" if body.get("source") == "phone" else "SARA touch screen"


def list_items(_body):
    stock = {line["product_id"]: line for line in ask("GET", "/inventory")}
    listed = {entry["product_id"] for entry in ask("GET", "/shopping")}
    items = []
    for product in ask("GET", "/products"):
        line = stock.get(product["id"], {})
        quantity, unit = show(line.get("remaining", 0), product["base_unit"])
        items.append({"id": product["id"], "name": label(product), "category": category(product["category"]),
                      "unit": unit, "quantity": quantity, "expires_on": line.get("next_expiry"),
                      "on_list": product["id"] in listed})
    return sorted(items, key=lambda i: i["name"].lower())


def look_up_barcode(_body, code):
    code = clean_barcode(code)
    info = ask("GET", "/barcodes/" + code, timeout=20)  # may ask online databases
    found = {"barcode": code, "known": info.get("product_id") is not None}
    if label(info):
        found.update(name=label(info)[:40].strip(), category=category(info.get("category")))
    if info.get("package_size") and info.get("base_unit"):
        found["pack"], found["pack_unit"] = show(info["package_size"], info["base_unit"])
    if found["known"]:
        product = ask("GET", "/products/{}".format(info["product_id"]))
        left = sum(line["remaining"] for line in ask("GET", "/inventory")
                   if line["product_id"] == product["id"])
        found["quantity"], found["unit"] = show(left, product["base_unit"])
        found["shelf_life_days"] = product["shelf_life_days"]
    return found


def find_by_barcode(code):
    try:
        return ask("GET", "/products/by-barcode/" + code)
    except ApiError as e:
        if e.status == 404:
            return None
        raise


def find_by_name(name):
    matches = [p for p in ask("GET", "/products?" + urllib.parse.urlencode({"q": name.split()[-1]}))
               if same(label(p), name) or same(p["name"], name) or any(same(a, name) for a in p["aliases"])]
    exact = [p for p in matches if same(label(p), name)] or matches
    if len(exact) > 1:
        raise ApiError(409, "There is more than one {}. Scan its barcode or type the brand too.".format(name))
    return exact[0] if exact else None


def new_product(name, body, base, days, barcode):
    product = {"name": name, "base_unit": base, "shelf_life_days": days, "barcode": barcode,
               "category": next((theirs for theirs, ours in CATEGORIES if ours == body.get("category")), "other")}
    if barcode:
        info = ask("GET", "/barcodes/" + barcode, timeout=20)
        if info.get("name") and label(info)[:40].strip() == name:  # not retyped: keep the full facts
            product.update(name=info["name"], brand=info.get("brand"),
                           category=info.get("category") if category(info.get("category")) == body.get("category")
                           else product["category"])
        if info.get("package_size") and info.get("base_unit") == base:
            product["package_size"] = "{} {}".format(round(info["package_size"], 3), base)
    return ask("POST", "/products", product)


def add_item(body):
    name, unit = clean_name(body.get("name")), body.get("unit")
    if unit not in BASE:
        raise ApiError(400, "Unknown unit")
    base = BASE[unit][0]
    quantity = number(body.get("quantity"), "Quantity", 0.001)
    days = body.get("shelf_life_days")
    if days is not None:
        days = int(number(days, "Shelf life", 0, 3650))
    barcode = clean_barcode(body["barcode"]) if body.get("barcode") is not None else None

    product = find_by_barcode(barcode) if barcode else None
    if product is None:
        product = find_by_name(name)
        if product and barcode and product["barcode"]:  # the backend keeps one barcode for each item
            raise ApiError(409, "{} already has another barcode. Add the brand to the name.".format(label(product)))
    if product is None:
        product = new_product(name, body, base, days, barcode)
    elif product["base_unit"] != base:
        raise ApiError(409, "{} is counted in {}, not {}".format(label(product), product["base_unit"], unit))
    else:
        changes = {}
        if barcode and not product["barcode"]:
            changes["barcode"] = barcode
        if days is not None and days != product["shelf_life_days"]:
            changes["shelf_life_days"] = days
        if changes:
            ask("PATCH", "/products/{}".format(product["id"]), changes)
    ask("POST", "/inventory/lots", {"product_id": product["id"], "amount": quantity, "unit": unit,
                                    "note": who(body)})
    return {"id": product["id"], "message": label(product) + " added"}


def adjust_item(body, product_id):
    delta, unit = number(body.get("delta"), "Change"), body.get("unit")
    if unit not in BASE:  # needed: the same item can be shown in g now and in kg a moment later
        raise ApiError(400, "Unknown unit")
    if delta > 0:
        ask("POST", "/inventory/lots", {"product_id": product_id, "amount": delta, "unit": unit,
                                        "note": who(body)})
    elif delta < 0:
        ask("POST", "/inventory/products/{}/use".format(product_id),
            {"amount": -delta, "unit": unit, "note": who(body)})
    return {"ok": True}


def list_shopping(_body):
    kinds = {p["id"]: category(p["category"]) for p in ask("GET", "/products")}
    return [{"id": e["id"], "product_id": e["product_id"], "name": e["name"],
             "category": e["quantity_note"] or kinds.get(e["product_id"], "")} for e in ask("GET", "/shopping")]


def add_shopping(body):
    if isinstance(body.get("product_id"), bool) or not isinstance(body.get("product_id"), int):
        raise ApiError(400, "product_id is required")
    ask("POST", "/shopping", {"product_id": body["product_id"]})
    return {"ok": True}


def finish_shopping(_body, entry_id):
    ask("POST", "/shopping/{}/done".format(entry_id))
    return {"ok": True}


# ---- photos and bills: the backend reads them into a draft, a person checks it, then it is stock ----

def draft_item(item):
    """One line, with its amount as "count packs of size unit", a plain count, or a loose weight."""
    kind, size, unit = "count", None, None
    if item["count_kind"] == "package" and item["package_size"] and item["package_unit"]:
        kind, size, unit = "pack", item["package_size"], item["package_unit"]
    elif item["count_kind"] == "piece" and item["count"]:
        pass  # 6 onions are counted, even when a weight was guessed
    elif item["estimated_weight"] and item["weight_unit"]:
        kind, size, unit = "weight", item["estimated_weight"], item["weight_unit"]
    units = {u.lower(): u for u in BASE}
    return {"id": item["id"], "name": item["name"], "brand": item["brand"] or "", "kind": kind,
            "count": item["count"], "size": size, "unit": units.get(str(unit).lower(), unit),
            "price": item["price"], "keep": item["add_to_stock"], "notes": item["warnings"]}


def draft(found):
    bill = found.get("bill")
    return {"id": found["id"], "notes": found["warnings"],
            "items": [draft_item(i) for i in found["items"] if not i["removed"]],
            "bill": bill and {"store": bill["store_name"] or "", "total": bill["total"],
                              "check": (bill["check"] or {}).get("message") or ""}}


def list_drafts(_body):
    return [{"id": d["id"], "items": d["item_count"], "at": d["created_at"]}
            for d in ask("GET", "/drafts?status=open&limit=20")]


def get_draft(_body, draft_id):
    return draft(ask("GET", "/drafts/{}".format(draft_id)))


def create_draft(body):
    """Passes on a phone's multipart upload (field "files"). The first line is its boundary."""
    mark = re.match(rb"^--([0-9A-Za-z'()+_,./:=?-]{1,70})\r\n", body)
    if not mark:
        raise ApiError(400, "Expected photos or a bill")
    return draft(ask("POST", "/drafts", body, 170,
                     'multipart/form-data; boundary="{}"'.format(mark.group(1).decode())))


def change_draft_item(body, draft_id, item_id):
    path = "/drafts/{}/items/{}".format(draft_id, item_id)
    if body.get("removed"):
        return draft(ask("PATCH", path, {"removed": True}))
    changes = {}
    if "name" in body:  # a new name also undoes the reader's match with a known item
        changes = {"name": clean_name(body["name"]), "product_id": None}
    if "kind" in body:
        size, unit = body.get("size"), body.get("unit")
        if size is not None:
            size = number(size, "Size", 0.001)
            if unit not in BASE:
                raise ApiError(400, "Choose a unit for the size")
        if body["kind"] == "weight" and size is not None:
            changes.update(estimated_weight=size, weight_unit=unit)
        else:
            changes.update(count=number(body.get("count"), "How many", 0.001), package_size=size,
                           package_unit=unit if size else None, count_kind="package" if size else "piece")
    return draft(ask("PATCH", path, changes))


def confirm_draft(_body, draft_id):
    done = ask("POST", "/drafts/{}/confirm".format(draft_id), {}, 30)
    return {"added": len(done["lots"])}


def discard_draft(_body, draft_id):
    ask("POST", "/drafts/{}/discard".format(draft_id))
    return {"ok": True}


def spending(_body, period):
    report = ask("GET", "/spending?period=" + period)
    return {"total": report["total"], "purchases": report["purchases"],
            "stores": [{"name": r["name"], "amount": r["amount"]} for r in report["by_store"]],
            "types": [{"name": r["name"], "amount": r["amount"]} for r in report["by_category"]]}


# ---- voice: the backend understands a command, asks "Say yes or no.", then does it ----

def heard(answer):
    """The parts of a voice answer that the screen and phones use."""
    waiting_id = answer.get("command_id")
    return {"text": str(answer.get("text") or ""), "english": str(answer.get("english") or ""),
            "reply": str(answer.get("reply") or ""), "command_id": waiting_id if isinstance(waiting_id, int) else None,
            "pending": answer.get("pending") is True and isinstance(waiting_id, int)}


def typed_command(body):
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 300:
        raise ApiError(400, "Type a command of up to 300 characters")
    return heard(ask("POST", "/voice/text", {"text": text.strip()}, 45))


def decide(command_id, decision):
    """Yes or No for a waiting command. If it no longer waits, the backend says why."""
    answer = ask("POST", "/voice/{}/{}".format(command_id, decision), {}, 20)
    return {"reply": str(answer.get("reply") or ""), "status": str(answer.get("status") or "")}


def confirm_command(_body, command_id):
    return decide(command_id, "confirm")


def cancel_command(_body, command_id):
    return decide(command_id, "cancel")


def health(_body):
    return {"ok": True, "inventory": "jetson", "backend": ask("GET", "/health")["status"]}


ROUTES = [
    ("GET", r"/health", health),
    ("GET", r"/items", list_items),
    ("POST", r"/items", add_item),
    ("POST", r"/items/(\d+)/adjust", adjust_item),
    ("GET", r"/barcode/([0-9]{1,20})", look_up_barcode),
    ("GET", r"/shopping", list_shopping),
    ("POST", r"/shopping", add_shopping),
    ("POST", r"/shopping/(\d+)/done", finish_shopping),
    ("GET", r"/drafts", list_drafts),
    ("POST", r"/drafts", create_draft),
    ("GET", r"/drafts/(\d+)", get_draft),
    ("POST", r"/drafts/(\d+)/items/(\d+)", change_draft_item),
    ("POST", r"/drafts/(\d+)/confirm", confirm_draft),
    ("POST", r"/drafts/(\d+)/discard", discard_draft),
    ("POST", r"/voice/text", typed_command),
    ("POST", r"/voice/(\d+)/confirm", confirm_command),
    ("POST", r"/voice/(\d+)/cancel", cancel_command),
    ("GET", r"/spending/(week|month|last_month|year)", spending),
]
