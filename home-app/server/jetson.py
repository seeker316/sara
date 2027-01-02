"""The household's inventory, kept by the backend on the Jetson.

The screen and phones ask sara_api.py; when SARA_BACKEND_URL is set, these functions answer from
the backend instead of the Pi's own database. Nothing is stored here, so there is one inventory.
The backend counts in g, ml and pcs; people see kg and L once there is a kilo or a litre.
"""
import datetime
import http.client
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import emojis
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


WORDS = 30  # seconds: SARA puts each answer in her own words, which takes the backend one more step
low = {}  # person (or None): (when, what is running low)


def ask(method, path, body=None, timeout=8, kind="application/json", **more):
    """One request to the backend, answered with JSON."""
    try:
        return json.loads(send(method, path, body, timeout, kind, **more).decode() or "null")
    except ValueError:
        raise ApiError(502, "The Jetson backend could not do that. Try again.")


def send(method, path, body=None, timeout=8, kind="application/json", **more):
    """One request to the backend. Its own explanation is passed on when it has one."""
    if method != "GET":
        low.clear()  # what is running low may change
    if body is not None and not isinstance(body, bytes):
        body = json.dumps(body).encode()
    request = urllib.request.Request(URL + path, body, dict({
        "Content-Type": kind, "X-Sara-Token": TOKEN}, **more.get("headers", {})), method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(5000000)
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read(100000).decode())["detail"]
        except (OSError, ValueError, KeyError, TypeError):
            detail = None
        sys.stderr.write("backend {} {}: HTTP {} {}\n".format(method, path.split("?")[0], e.code, detail))
        if e.code == 401 and path.startswith("/shops/") and isinstance(detail, str) and "sign" in detail.lower():
            raise ApiError(502, detail[:200])  # the shopping app's sign-in, not ours
        if path.startswith("/reset") and isinstance(detail, str) and e.code in (403, 410, 429):
            raise ApiError(e.code, detail[:200])  # wrong emails or codes, too late, or too often
        if e.code in (401, 403):
            raise ApiError(502, "The Jetson backend refused SARA's key.")
        if e.code == 405 or detail == "Not Found":  # not "No such command": it doesn't know the address
            raise ApiError(501, "The Jetson backend is too old for this. Update it first.")
        if isinstance(detail, str) and e.code in (404, 409, 413, 422, 502, 503):
            raise ApiError(e.code, detail[:200])
        raise ApiError(502, "The Jetson backend could not do that. Try again.")
    except (OSError, http.client.HTTPException) as e:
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
    listed = {(entry["product_id"], entry.get("for_id")) for entry in ask("GET", "/shopping")}
    items, short = [], None
    for product in ask("GET", "/products"):
        line = stock.get(product["id"], {})
        quantity, unit = show(line.get("remaining", 0), product["base_unit"])
        item = {"id": product["id"], "name": label(product), "category": category(product["category"]),
                "unit": unit, "quantity": quantity, "expires_on": line.get("next_expiry"),
                "on_list": any(listed_id == product["id"] for listed_id, _ in listed)}
        if not product.get("personal"):
            items.append(item)
            continue
        # A personal item (soap) has a line for each person, so + and - change the right stock.
        for stock_of in line.get("owners") or [{"owner_id": None, "owner": None, "remaining": 0}]:
            quantity, unit = show(stock_of["remaining"], product["base_unit"])
            if stock_of["owner"] and short is None:
                short = {p["id"]: p["short"] for p in list_people(None)}
            name = "{}'s {}".format(short.get(stock_of["owner_id"], stock_of["owner"]), item["name"]) if stock_of["owner"] else item["name"]
            # Raj's soap is on the list when it is there for Raj or for everyone.
            items.append(dict(item, name=name, quantity=quantity, unit=unit, personal=True,
                              owner_id=stock_of["owner_id"], product=item["name"],
                              on_list=bool(listed & {(product["id"], stock_of["owner_id"]), (product["id"], None)})))
    return emojis.added(sorted(items, key=lambda i: i["name"].lower()))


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


def new_product(name, body, base, days, barcode, personal):
    product = {"name": name, "personal": personal, "base_unit": base, "shelf_life_days": days, "barcode": barcode,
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
    """body.owner: whose it is, for something that only one person uses. body.person: whose phone it is."""
    owner, person = person_id(body.get("owner")), person_id(body.get("person"))
    picture = emojis.check(body)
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
        product = new_product(name, body, base, days, barcode, owner is not None)
    elif product["base_unit"] != base:
        raise ApiError(409, "{} is counted in {}, not {}".format(label(product), product["base_unit"], unit))
    elif owner is not None and not product.get("personal"):
        raise ApiError(409, "{} is shared by everyone. Tap it in Inventory to change that.".format(label(product)))
    else:
        changes = {}
        if barcode and not product["barcode"]:
            changes["barcode"] = barcode
        if days is not None and days != product["shelf_life_days"]:
            changes["shelf_life_days"] = days
        if changes:
            ask("PATCH", "/products/{}".format(product["id"]), changes)
    lot = {"product_id": product["id"], "amount": quantity, "unit": unit, "note": who(body)}
    if product.get("personal"):
        lot["owner_id"] = owner or person
    ask("POST", "/inventory/lots", lot)
    emojis.choose(product["id"], picture)
    return {"id": product["id"], "message": label(product) + " added"}


def person_id(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ApiError(400, "Unknown person")
    return value


def use_unclaimed(body, product_id, amount, unit):
    """Uses a personal item that is nobody's yet. The backend's own "use" could take someone's."""
    amount *= BASE[unit][1]
    for lot in ask("GET", "/inventory/lots?product_id={}".format(product_id)):
        if lot["owner_id"] is None and not lot["finished_at"] and lot["remaining"] > 0 and amount > 0:
            used = min(amount, lot["remaining"])
            ask("POST", "/inventory/lots/{}/use".format(lot["id"]),
                {"amount": used, "unit": BASE[unit][0], "note": who(body)})
            amount -= used


def adjust_item(body, product_id):
    """body: delta, unit and, for a personal item, owner_id (whose; null = nobody's yet)."""
    delta, unit = number(body.get("delta"), "Change"), body.get("unit")
    if unit not in BASE:  # needed: the same item can be shown in g now and in kg a moment later
        raise ApiError(400, "Unknown unit")
    owner = person_id(body.get("owner_id"))
    if delta > 0:
        ask("POST", "/inventory/lots", {"product_id": product_id, "amount": delta, "unit": unit,
                                        "owner_id": owner, "note": who(body)})
    elif delta < 0 and "owner_id" in body and owner is None:
        use_unclaimed(body, product_id, -delta, unit)
    elif delta < 0:
        done = ask("POST", "/inventory/products/{}/use".format(product_id),
                   {"amount": -delta, "unit": unit, "owner_id": owner, "note": who(body)}) or {}
        return {"ok": True, "question": done.get("question")}  # "How did you like the new ...?", once
    return {"ok": True}


def share_item(body, product_id):
    """body.personal: true when each person has their own (soap), false when it is everyone's (milk)."""
    if not isinstance(body.get("personal"), bool):
        raise ApiError(400, "personal must be true or false")
    ask("PATCH", "/products/{}".format(product_id), {"personal": body["personal"]})
    return {"ok": True}


def list_shopping(_body):
    kinds = {p["id"]: category(p["category"]) for p in ask("GET", "/products")}
    return emojis.added([{"id": e["id"], "product_id": e["product_id"], "name": e.get("label") or e["name"],
             "category": ("" if e.get("label") else e["quantity_note"]) or kinds.get(e["product_id"], ""),
             "type": kinds.get(e["product_id"], "Other"), "owner_id": e.get("for_id")} for e in ask("GET", "/shopping")], "product_id")


def add_shopping(body):
    if isinstance(body.get("product_id"), bool) or not isinstance(body.get("product_id"), int):
        raise ApiError(400, "product_id is required")
    # owner_id: for a personal item, whose. It can be on the list once for each person.
    ask("POST", "/shopping", {"product_id": body["product_id"], "for_id": person_id(body.get("owner_id"))})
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
            "price": item["price"], "keep": item["add_to_stock"], "notes": item["warnings"],
            "category": category(item["category"]), "expires": item["expires_on"],
            "personal": bool(item.get("personal")), "owner": item.get("owner_id")}  # an older Jetson has neither


def draft(found):
    bill = found.get("bill")
    return {"id": found["id"], "notes": found["warnings"], "person": found["person_id"], "store": found["store_id"],
            "day": found["purchased_at"] and moment(found["purchased_at"]).astimezone().date().isoformat(),
            "items": [draft_item(i) for i in found["items"] if not i["removed"]],
            "bill": bill and {"store": bill["store_name"] or "", "total": bill["total"],
                              "check": (bill["check"] or {}).get("message") or ""}}


def list_drafts(_body):
    return [{"id": d["id"], "items": d["item_count"], "at": d["created_at"]}
            for d in ask("GET", "/drafts?status=open&limit=20")]


def get_draft(_body, draft_id):
    return draft(ask("GET", "/drafts/{}".format(draft_id)))


def list_stores(_body):
    return [{"id": s["id"], "name": s["name"]} for s in ask("GET", "/stores")]


def upload(path, body):
    """Passes on a multipart upload as it is. The first line is its boundary."""
    mark = re.match(rb"^--([0-9A-Za-z'()+_,./:=?-]{1,70})\r\n", body)
    if not mark:
        raise ApiError(400, "Expected photos or a bill")
    return draft(ask("POST", path, body, 170,
                     'multipart/form-data; boundary="{}"'.format(mark.group(1).decode())))


def create_draft(body):
    """Photos or a bill (field "files"); single_item=true when one product is held up."""
    return upload("/drafts", body)


def add_draft_bill(body, draft_id):
    """The bill of a draft made from photos (field "bills")."""
    return upload("/drafts/{}/bill".format(draft_id), body)


def past_day(text, name, later=False):
    try:
        day = datetime.date.fromisoformat(text)
    except (TypeError, ValueError):
        raise ApiError(400, name + " must be a day")
    if not later and day > datetime.date.today():
        raise ApiError(400, name + " can't be in the future")
    return day.isoformat()


def change_draft(body, draft_id):
    """Who shopped, where and on which day."""
    changes = {}
    if "person" in body:
        changes["person_id"] = person_id(body["person"])
    if "store" in body:
        store = body["store"]
        if store is not None and (isinstance(store, bool) or not isinstance(store, int) or store < 1):
            raise ApiError(400, "Unknown shop")
        changes["store_id"] = store
    if "day" in body:  # nothing: the moment it is confirmed
        noon = body["day"] and past_day(body["day"], "The day") + "T12:00"  # noon here, so no zone moves it to another day
        changes["purchased_at"] = noon and datetime.datetime.fromisoformat(noon).astimezone().isoformat()
    if not changes:
        raise ApiError(400, "Nothing to change")
    return draft(ask("PATCH", "/drafts/{}".format(draft_id), changes))


def add_draft_item(body, draft_id):
    """Something the photo missed."""
    count = number(body.get("count", 1), "How many", 0.001)
    return draft(ask("POST", "/drafts/{}/items".format(draft_id), {"name": clean_name(body.get("name")), "count": count, "count_kind": "piece"}))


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
    if "price" in body:
        changes["price"] = None if body["price"] is None else number(body["price"], "The price", 0)
    if "expires" in body:  # nothing: the product's usual shelf life
        changes["expires_on"] = body["expires"] and past_day(body["expires"], "Best before", True)
    if "keep" in body:
        if not isinstance(body["keep"], bool):
            raise ApiError(400, "Kept or not?")
        changes["add_to_stock"] = body["keep"]
    if "owner" in body:
        changes["owner_id"] = person_id(body["owner"])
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


# ---- people, and what runs out soon ----

def list_people(_body):
    """short: what SARA calls them, "Raj"; the full name when two people share it. last is "" for people added
    before last names were asked; SARA asks them herself."""
    people = ask("GET", "/people")
    firsts = [first_name(p).lower() for p in people]
    return [{"id": p["id"], "name": p["name"], "first": first_name(p), "last": p.get("last_name") or "",
             "short": p["name"] if firsts.count(first_name(p).lower()) > 1 else first_name(p),
             "morning": p.get("morning_at")} for p in people]


def first_name(person):
    return person.get("first_name") or person["name"].split()[0]


def full_name(body):
    """Both names are needed, so that two Rajs are not mixed up. {"name": "Raj Sharma"} works too."""
    first, last = body.get("first"), body.get("last")
    if first is None and last is None:
        first, _, last = clean_name(body.get("name")).partition(" ")
    if not (isinstance(first, str) and isinstance(last, str) and first.strip() and last.strip()):
        raise ApiError(400, "Give a first and a last name.")
    first, last = clean_name(first), clean_name(last)
    return {"first_name": first, "last_name": last, "name": first + " " + last}


def add_person(body):
    return {"id": ask("POST", "/people", full_name(body))["id"]}


def rename_person(body, person):
    ask("PATCH", "/people/{}".format(person), full_name(body))
    return {"ok": True}


def delete_person(body, person):
    """body.give_to: who gets their things; without it those things stay, as nobody's."""
    give_to = person_id(body.get("give_to"))
    ask("DELETE", "/people/{}{}".format(person, "?give_to={}".format(give_to) if give_to else ""))
    return {"ok": True}


def usage(per_day, base):
    """How fast something is used: "1 pc every 3 weeks", "500 ml a day"."""
    if not per_day:
        return ""
    if base != "pcs" or per_day >= 1:
        return "about {:g} {} a day".format(*show(per_day, base))
    days = round(1 / per_day)
    return "about 1 every " + ("day" if days < 2 else "{} days".format(days) if days < 14
                               else "{} weeks".format(round(days / 7)))


def person_things(_body, person):
    """One person's own items, what is left and how fast they go."""
    things, kinds = [], {p["id"]: category(p["category"]) for p in ask("GET", "/products")}
    for f in ask("GET", "/predictions?person_id={}".format(person)):
        if f["personal"] and f["owner_id"] == person:
            left, unit = show(f["remaining"], f["base_unit"])
            days = f["days_left"]
            things.append({"id": f["product_id"], "name": label(f), "category": kinds.get(f["product_id"], "Other"),
                           "quantity": left, "unit": unit,
                           "days_left": None if days is None else max(0, round(days)), "status": f["status"],
                           "use": usage(f["per_day"], f["base_unit"])})
    return emojis.added(sorted(things, key=lambda t: t["name"].lower()))


def running_low(_body, person=None):
    """What is low or out, most urgent first. person: only shared items and that person's own."""
    when, found = low.get(person, (0, None))
    if found is None or time.monotonic() - when > 30:  # the screen asks often; the answer changes slowly
        found = [{"product_id": a["product_id"], "message": a["message"], "out": a["status"] == "out",
                  "on_list": a["on_shopping_list"], "where": a.get("where_to_buy") or "",
                  "suggestion": a.get("suggestion") or "",
                  "owner_id": a["owner_id"] if a.get("personal") else None}
                 for a in ask("GET", "/alerts" + ("?person_id={}".format(person) if person else ""))]
        low[person] = time.monotonic(), found
    return found


# ---- voice: the backend understands a command, asks "Say yes or no.", then does it ----

def heard(answer):
    """The parts of a voice answer that the screen and phones use."""
    waiting_id, reply = answer.get("command_id"), str(answer.get("reply") or "")
    pending = answer.get("pending") is True and isinstance(waiting_id, int)
    # While it waits for a yes, the backend's "changed" is only what would change.
    changed = not pending and any(a.get("changed") for a in answer.get("actions") or [])
    # yes_means, no_means: for "Should it be just yours?", what each answer does. Then no is an answer
    # too, and /voice/<id>/drop changes nothing.
    # asks: SARA said something that waits for an answer ("Whose soap is it?", "How was college?"), or was only
    # called by her name. The backend knows; the next command answers it.
    chat = open_chat(reply)
    return {"text": str(answer.get("text") or ""), "english": str(answer.get("english") or ""),
            "reply": reply, "command_id": waiting_id if isinstance(waiting_id, int) else None,
            "pending": pending, "changed": changed, "asks": not pending and (bool(chat) or answer.get("listening") is True),
            "details": fuller(answer), "music": music_wish(answer.get("music")), "speaker": speaker(answer.get("speaker")),
            "yes_means": answer.get("yes_means"), "no_means": answer.get("no_means"), "speech": spoken(answer), "chat": chat}


# music by voice: only the screen has a player, and only while it is switched on there (sara_api.py sets this)
can_play = [lambda: False]


def music_header(screen):
    return {"X-Sara-Music": "1"} if screen and can_play[0]() else {}


def music_wish(wish):
    """What the screen should play or press, or None."""
    if not isinstance(wish, dict) or not isinstance(wish.get("do"), str):
        return None
    return {k: wish.get(k) for k in ("do", "name", "artist", "kind", "mine", "level")}


def speaker(who):
    """Whom SARA takes the speaker to be, or None. sure: she knew the voice, or was told."""
    if not isinstance(who, dict) or not isinstance(who.get("id"), int):
        return None
    return {"id": who["id"], "name": str(who.get("first_name") or who.get("name") or ""), "how": who.get("how")}


def fuller(answer):
    """The longer answer to read on the screen (a recipe's steps), without the marks for bold and headings, or None."""
    text = re.sub(r"\*\*|__|`|^#+ *", "", str(answer.get("details") or "")[:6000], flags=re.M)
    return re.sub(r"^( *)[-*] +", r"\1• ", text, flags=re.M).strip() or None


def set_home(name):
    """The town for SARA's own answers about the weather."""
    ask("PUT", "/home", {"place": name}, timeout=12)


# ---- the planner: reminders, and what SARA says by herself ----

SNOOZE = 10  # minutes, as when someone says "later"


def moment(text):
    """The backend's time, always with its zone (without one it is UTC)."""
    when = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=datetime.timezone.utc)


def reminder(r):
    """waiting: SARA has said it, and asks again until it is done."""
    return {"id": r["id"], "text": r["text"], "person_id": r["person_id"], "person": r["person"] or "", "at": moment(r["due_at"]).isoformat(),
            "when": r["when"], "repeat": r["repeat"], "important": r["important"], "waiting": r["status"] == "said"}


def list_reminders(_body):
    return [reminder(r) for r in ask("GET", "/reminders")]


def add_reminder(body):
    text, at = short_text(body, 200), body.get("at")
    if not isinstance(at, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", at):
        raise ApiError(400, "Give a day and a time.")
    return reminder(ask("POST", "/reminders", {"text": text, "person_id": person_id(body.get("person_id")), "due_at": at,
                                               "repeat": str(body.get("repeat") or "none")[:40], "important": body.get("important") is True}))


def finish_reminder(_body, number):
    """Done. One that repeats comes back the next time after this."""
    ask("PATCH", "/reminders/{}".format(number), {"status": "done"})
    return {"ok": True}


def delete_reminder(_body, number):
    ask("DELETE", "/reminders/{}".format(number))
    return {"ok": True}


def announcements(_body):
    """What SARA should say now by herself. The first time her words are still being made, so it may take a while."""
    return [{"id": a["id"], "kind": a["kind"], "person": a["person"] or "", "text": a["text"], "details": fuller(a),
             "speech": spoken(a), "asks": a.get("listening") is True}
            for a in ask("GET", "/announcements", timeout=WORDS) if re.fullmatch(r"[a-z0-9-]{2,40}", a["id"])]


def announcement_said(_body, key):
    ask("POST", "/announcements/{}/said".format(key), {})
    return {"ok": True}


def answer_announcement(_body, number, what):
    """The buttons under a reminder that was just said. One that repeats may already have moved on to its next time, and
    must not lose that one."""
    found = next((r for r in ask("GET", "/reminders?all=true") if r["id"] == number), None)
    if not found:
        raise ApiError(404, "That reminder is gone.")
    path, now = "/reminders/{}".format(number), datetime.datetime.now(datetime.timezone.utc)
    open_now = found["status"] == "said" or found["status"] == "open" and moment(found["due_at"]) <= now
    if what == "later":
        until = (now + datetime.timedelta(minutes=SNOOZE)).isoformat()
        if found["repeat"] == "none":
            ask("PATCH", path, {"due_at": until})
            return {"ok": True}
        ask("POST", "/reminders", {"text": found["text"], "person_id": found["person_id"], "due_at": until, "important": found["important"]})
    if open_now:
        ask("PATCH", path, {"status": "done"})
    return {"ok": True}


def clock(value):
    if value is not None and not (isinstance(value, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value)):
        raise ApiError(400, "Give a time such as 08:00.")
    return value


def times(_body):
    """When the house gets its morning summary, and when SARA keeps quiet. None is off."""
    home = ask("GET", "/home", timeout=12)
    if "summary_at" not in home:
        raise ApiError(501, "The Jetson backend is too old for this. Update it first.")
    return {"summary": home["summary_at"], "quiet": [home["quiet_from"], home["quiet_until"]] if home["quiet_from"] else None}


def set_times(body):
    change = {}
    if "summary" in body:
        change["summary_at"] = clock(body["summary"])
    if "quiet" in body:
        quiet = body["quiet"] or [None, None]
        if not isinstance(quiet, list) or len(quiet) != 2 or (quiet[0] is None) != (quiet[1] is None):
            raise ApiError(400, "Give two times.")
        change["quiet_from"], change["quiet_until"] = clock(quiet[0]), clock(quiet[1])
    if change:
        ask("PUT", "/home", change, timeout=12)
    return {"ok": True}


def set_morning(body, person):
    ask("PATCH", "/people/{}".format(person), {"morning_at": clock(body.get("at"))})
    return {"ok": True}


# ---- cooking from what's at home, and the meal plan. The backend decides what is there; ideas, new dishes and plans
# take it a call to its AI model ----

COOK = 75  # seconds
MEALS = ("breakfast", "lunch", "dinner", "snack")


def dish(d):
    """can: yes, make_do (without something, or with something else) or no."""
    if not d:
        return None
    return {"name": d["name"], "servings": d["servings"], "minutes": d["minutes"], "why": d["why"] or "", "can": d["can"], "have": d["have"],
            "short": d["short"], "missing": d["missing"], "line": d["line"]}


def dish_asked(body):
    """What the backend wants to know about a dish: which, for how many, and whose tastes count."""
    servings, person = body.get("servings"), person_id(body.get("person_id"))
    if servings is not None:
        servings = int(number(servings, "Servings", 1, 20))
    return {"dish": " ".join(short_text({"text": body.get("dish")}, 80).split()), "servings": servings, "person": str(person) if person else None}


def meal_ideas(body):
    if body.get("meal") not in MEALS:
        raise ApiError(400, "Which meal?")
    asked, person = {"meal": body["meal"]}, person_id(body.get("person_id"))
    if person:
        asked["person"] = person
    found = ask("GET", "/meals/ideas?" + urllib.parse.urlencode(asked), timeout=COOK)
    return {"meal": found["meal"], "dishes": [dish(d) for d in found["dishes"]]}


def check_dish(body):
    return dish(ask("POST", "/meals/check", dish_asked(body), timeout=COOK))


def dish_recipe(body):
    asked = {k: v for k, v in dish_asked(body).items() if v is not None}
    found = ask("GET", "/meals/recipe?" + urllib.parse.urlencode(asked), timeout=COOK)
    steps = [re.sub(r"^\s*\d+[.)]\s*", "", step) for step in found["steps"]]
    return dict(dish(found), ingredients=found["ingredients"], steps=[fuller({"details": step}) or "" for step in steps])


def cooked_dish(body):
    """First what would come out of the stock; with confirm it does."""
    found = ask("POST", "/meals/cooked", dict(dish_asked(body), confirm=body.get("confirm") is True), timeout=COOK)
    return {"dish": found["dish"], "uses": len(found["uses"]), "done": found["done"], "reply": found["reply"]}


def buy_missing(body):
    """Puts what a dish lacks on the shopping list; what is on it already is left alone."""
    wanted = body.get("things")
    if not isinstance(wanted, list) or not 0 < len(wanted) <= 40:
        raise ApiError(400, "What is missing?")
    listed, added = [e["name"] for e in ask("GET", "/shopping")], 0
    for thing in wanted:
        thing = thing if isinstance(thing, dict) else {}
        name = clean_name(str(thing.get("name") or "")[:40])
        if any(same(name, one) for one in listed):
            continue
        try:
            product = find_by_name(name)
        except ApiError:
            product = None  # more than one of that name: the word alone will do
        ask("POST", "/shopping", {"product_id": product["id"] if product else None, "name": name, "quantity_note": str(thing.get("amount") or "")[:60] or None})
        listed.append(name)
        added += 1
    return {"added": added}


def planned(m):
    return {"id": m["id"], "day": m["day"], "meal": m["meal"], "dish": m["dish"], "servings": m["servings"], "person_id": m["person_id"],
            "status": m["status"], "check": dish(m["check"])}


def day_of(text):
    try:
        return datetime.datetime.strptime(str(text), "%Y-%m-%d").date()
    except ValueError:
        raise ApiError(400, "Give a day.")


def meal_plan(_body, start, days):
    """The backend tells two weeks at a time."""
    first, days, found = day_of(start), max(1, min(days, 60)), []
    for gone in range(0, days, 14):
        found += ask("GET", "/meals/plan?from={}&days={}".format(first + datetime.timedelta(days=gone), min(14, days - gone)), timeout=15)
    return [planned(m) for m in found]


def plan_meals(body):
    """A new plan replaces the old one for those days and that meal."""
    if body.get("meal") not in MEALS:
        raise ApiError(400, "Which meal?")
    person = person_id(body.get("person_id"))
    found = ask("POST", "/meals/plan", {"days": 7, "meals": [body["meal"]], "person": str(person) if person else None}, timeout=COOK)
    return {"meals": [planned(m) for m in found["meals"]], "to_buy": len(found["to_buy"])}


def change_meal(body, meal):
    if body.get("status") in ("planned", "cooked", "skipped"):
        return planned(ask("PATCH", "/meals/plan/{}".format(meal), {"status": body["status"]}))
    return planned(ask("PATCH", "/meals/plan/{}".format(meal), {"dish": dish_asked(body)["dish"]}, timeout=COOK))


def drop_meal(_body, meal):
    ask("DELETE", "/meals/plan/{}".format(meal))
    return {"ok": True}


def shop_for_meals(_body):
    return {"reply": ask("POST", "/meals/plan/shopping", {"days": 7}, timeout=20)["reply"]}


# ---- knowing someone by their voice: a few sentences read aloud. The recordings stay on the Jetson ----

def voice_known(found):
    return {k: found.get(k) for k in ("enabled", "prints", "enough", "sentences", "kept", "sounds_like")}


def show_voice(_body, person):
    return voice_known(ask("GET", "/people/{}/voice".format(person)))


def learn_voice(body, person):
    """body: one recording, a WAV file."""
    if body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise ApiError(400, "Expected a WAV recording")
    return voice_known(ask("POST", "/people/{}/voice".format(person), body, timeout=40, kind="audio/wav"))


# ---- getting to know someone: a few questions after "add Raj", or from their page ----

def chat_state(turn):
    return {"person": turn["person_id"], "name": turn["person"], "open": turn["status"] == "open", "asked": turn["asked"],
            "of": turn["max_questions"], "noted": turn["noted"], "about": about_name(str(turn.get("question") or ""))}


def about_name(question):
    """The backend also asks about someone's name in a chat: "last" (your last name?), "back" (were you here before?) or ""."""
    return "back" if question.endswith("who was here before?") else "last" if "never asked your last name" in question else ""


def open_chat(reply):
    """The chat this reply belongs to, or None. A voice answer doesn't say, so ask; only a question can be one."""
    if "?" not in reply:
        return None
    try:
        for person in ask("GET", "/people", timeout=5):
            try:
                return chat_state(ask("GET", "/people/{}/chat".format(person["id"]), timeout=5))
            except ApiError as e:
                if e.status != 404:
                    return None
    except (ApiError, KeyError):
        pass  # the reply itself matters more
    return None


def chat_turn(turn, said=""):
    """In the same form as a voice answer, so the screen shows and reads it in the same way."""
    return {"text": said, "english": "", "reply": turn["reply"], "command_id": turn["command_id"], "pending": turn["pending"],
            "changed": False, "asks": turn["status"] == "open" and not turn["pending"], "yes_means": None, "no_means": None,
            "speech": spoken(turn), "chat": chat_state(turn)}


def start_chat(_body, person):
    return chat_turn(ask("POST", "/people/{}/chat".format(person), {}, WORDS))


def going_on(method, path, body=None, timeout=WORDS, said=""):
    try:
        return chat_turn(ask(method, path, body, timeout), said)
    except ApiError as e:
        if e.status == 404:  # nobody answered for 5 minutes, or something else was asked
            raise ApiError(404, "This chat has ended. Open the person and tap Get to know to start again.")
        raise


def show_chat(_body, person):
    return going_on("GET", "/people/{}/chat".format(person))


def short_text(body, longest):
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > longest:
        raise ApiError(400, "Type up to {} characters".format(longest))
    return text.strip()


def answer_chat(body, person):
    said = short_text(body, 300)
    return going_on("POST", "/people/{}/chat/answer".format(person), {"text": said}, 45, said)


def stop_chat(_body, person):
    return going_on("POST", "/people/{}/chat/stop".format(person), {})


def about(_body, person):
    """What SARA knows about someone besides tastes, and how many recordings of their voice the Jetson keeps."""
    return {"facts": [{"id": f["id"], "text": f["fact"][:1].upper() + f["fact"][1:]} for f in ask("GET", "/people/{}/about".format(person))],
            "recordings": len(ask("GET", "/people/{}/voice-samples".format(person)))}


def add_fact(body, person):
    ask("POST", "/people/{}/about".format(person), {"fact": short_text(body, 200)})
    return {"ok": True}


def remove_fact(_body, person, fact):
    ask("DELETE", "/people/{}/about/{}".format(person, fact))
    return {"ok": True}


def remove_recordings(_body, person):
    ask("DELETE", "/people/{}/voice-samples".format(person))
    return {"ok": True}


def spoken(answer):
    """The key of the recording of SARA's reply, for GET /speech/<key>, or None."""
    found = re.fullmatch(r"/speech/([0-9a-f]{32})", str(answer.get("speech_url")))
    return found and found.group(1)


def voice_path(path, person):
    """person: the id of who is speaking, when the phone belongs to someone; then "my soap" is theirs."""
    person = person_id(person)
    return path + ("?person={}".format(person) if person else "")


def typed_command(body):
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 300:
        raise ApiError(400, "Type a command of up to 300 characters")
    return heard(ask("POST", voice_path("/voice/text", body.get("person")), {"text": text.strip()}, 45,
                     headers=music_header(body.get("screen") is True)))


def decide(command_id, decision):
    """Yes or No for a waiting command. If it no longer waits, the backend says why."""
    answer = ask("POST", "/voice/{}/{}".format(command_id, decision), {}, WORDS)
    reply = str(answer.get("reply") or "")
    chat = open_chat(reply)  # after yes to "add Raj", or in the middle of a chat, the next question follows
    return {"reply": reply, "status": str(answer.get("status") or ""), "speech": spoken(answer), "details": fuller(answer),
            "asks": bool(chat) or answer.get("listening") is True and answer.get("pending") is not True, "chat": chat}


def confirm_command(_body, command_id):
    return decide(command_id, "confirm")


def cancel_command(_body, command_id):
    return decide(command_id, "cancel")


def drop_command(_body, command_id):
    return decide(command_id, "cancel?drop=true")


def undo(_body):
    """Puts back what the last voice command changed."""
    return heard({"reply": ask("POST", "/voice/undo", {}, WORDS).get("reply")})


# ---- restore defaults: two people get a code by email, and both codes clear the home. Only on the Pi's own screen.
# The emails and codes pass through; they are never kept or logged ----
EMAILS = 60  # seconds: the backend sends two emails, one after the other, before it answers


def pair(values, name, longest):
    if not (isinstance(values, list) and len(values) == 2 and all(isinstance(v, str) and 0 < len(v.strip()) <= longest for v in values)):
        raise ApiError(400, "Both {} are needed".format(name))
    return [v.strip() for v in values]


def reset_info(_body):
    info = ask("GET", "/reset")
    return {"ready": info["ready"] is True, "clears": info["clears"], "keeps": info["keeps"], "minutes": info["code_minutes"]}


def start_reset(body):
    return {"id": ask("POST", "/reset/start", {"emails": pair(body.get("emails"), "emails", 254)}, EMAILS)["request_id"]}


after_reset = []  # functions to call when the Jetson has been cleared


def confirm_reset(body, request):
    done = clear_all(body, request)
    if "cleared" in done:
        for work in after_reset:
            work()
    return done


def clear_all(body, request):
    """{"cleared": what is gone, or None when that is not known}, {"wrong": why} or {"over": why}: then new codes are needed."""
    codes = pair(body.get("codes"), "codes", 6)
    try:
        return {"cleared": ask("POST", "/reset/{}/confirm".format(request), {"codes": codes}, EMAILS)}
    except ApiError as e:
        if e.status in (403, 410):
            return {"wrong" if e.status == 403 else "over": str(e)}
        if e.status not in (502, 504):
            raise
    # The answer was lost. It clears first and sends its emails afterwards, so see whether it happened.
    try:
        if not any(ask("GET", path) for path in ("/people", "/inventory", "/shopping")):
            return {"cleared": None}
    except ApiError:
        raise ApiError(504, "The connection to the Jetson dropped. See if your people are still there before you try again.")
    raise ApiError(504, "The Jetson did not finish. Nothing seems to be cleared. Try again.")


# ---- the cheapest way to buy the list. The backend compares and advises; nothing is ordered ----

def make_plan(body):
    """body.refresh: ask the apps again instead of using prices from the last half hour."""
    plan = ask("POST", "/shops/plan", {"refresh": body.get("refresh") is True}, 150)
    entries = {e["id"]: e["product_id"] for e in ask("GET", "/shopping")}
    why = {}
    for item in ask("GET", "/shops/plan/last")["items"]:
        why[(item["picked"] or {}).get("entry_id", item["label"])] = item

    def reasons(key):
        item = why.get(key) or {}
        return {"others": item.get("others") or [], "left_out": item.get("left_out") or []}

    def picked(choice):
        return dict(reasons(choice["entry_id"]), product_id=entries.get(choice["entry_id"]), label=choice["label"],
                    name=choice["name"], packs=choice["packs"], pack=choice["pack"] or "", cost=choice["cost"],
                    estimate=choice["estimate"], substitute=choice["substitute"], why=choice["notes"],
                    rating=choice["rating"], rating_count=choice["rating_count"], app_id=choice["app_id"],
                    key=(choice["offer"] or {}).get("key"))
    return {"summary": plan["summary"], "total": plan["total"], "estimate": plan["estimate"], "problems": plan["problems"],
            "missing": [dict(reasons(label), label=label) for label in plan["missing"]],
            "groups": [{"place": g["place"], "kind": g["kind"], "items_total": g["items_total"], "total": g["total"],
                        "estimate": g["estimate"], "fees": g["fees"], "items": [picked(c) for c in g["items"]]}
                       for g in plan["groups"]]}


def list_apps(_body):
    return [{"id": a["id"], "name": a["name"], "on": a["enabled"], "ready": a["signed_in"] and a["address_set"]}
            for a in ask("GET", "/shops")]


def switch_app(body, app):
    if not isinstance(body.get("on"), bool):
        raise ApiError(400, "on must be true or false")
    ask("PUT", "/shops/" + app, {"enabled": body["on"]})
    return {"ok": True}


def app_bill(body, app):
    """The bill the app itself shows. It fills the app's cart with these products; nothing is ordered.
    {"replaces": True}: this empties the cart in the phone's app first, so someone has to say yes ("replace")."""
    items = body.get("items")
    if not (isinstance(items, list) and 0 < len(items) <= 40 and all(
            isinstance(i, dict) and isinstance(i.get("key"), str) and 0 < len(i["key"]) <= 200 and type(i.get("packs")) is int
            and 1 <= i["packs"] <= 50 for i in items)):
        raise ApiError(400, "Nothing to check")
    replace = body.get("replace") is True
    if not replace and next((a["bill_touches_app_cart"] for a in ask("GET", "/shops") if a["id"] == app), False):
        return {"replaces": True}
    bill = ask("POST", "/shops/{}/bill".format(app), {"items": [{"key": i["key"], "packs": i["packs"]} for i in items],
                                                      "replace_app_cart": replace}, 150)
    return {"replaces": False, "total": bill["total"], "items_total": bill["items_total"], "fees": bill["fees"],
            "note": bill["estimate_note"] or ""}


def search_app(body, app):
    offers = ask("GET", "/shops/{}/search?{}".format(app, urllib.parse.urlencode({"q": clean_name(body.get("q"))})), timeout=60)
    return [{"key": o["key"], "name": o["name"], "price": o["price"], "pack": o["pack"], "rating": o["rating"]}
            for o in offers if o["in_stock"]][:30]


def choose_offer(body, app):
    """From now on this app's product stands for ours."""
    product, key = body.get("product_id"), body.get("key")
    if isinstance(product, bool) or not isinstance(product, int) or not isinstance(key, str) or not 0 < len(key) <= 200:
        raise ApiError(400, "Choose a product")
    ask("PUT", "/shops/{}/choices".format(app), {"product_id": product, "key": key}, 60)
    return {"ok": True}


# ---- tastes: likes, diet rules and allergies, qualities, how to spend ----

TASTES = {"rule": "/preferences/rules", "like": "/preferences", "quality": "/preferences/qualities",
          "style": "/preferences/styles"}


def list_tastes(_body, person):
    """One person's, or with 0 what counts for everyone. Diet rules come first."""
    def theirs(path):
        return [row for row in ask("GET", path) if row["person_id"] == (person or None)]

    def after_name(text):  # the page already says whose it is
        return text.split(": ", 1)[-1][:1].upper() + text.split(": ", 1)[-1][1:]
    rows = [{"kind": "rule", "id": r["id"], "text": after_name(r["text"]), "strict": r["strict"]} for r in theirs(TASTES["rule"])]
    rows += [{"kind": "like", "id": r["id"], "text": r["text"] if not r["learned"] else after_name(r["text"]),
              "learned": r["learned"]} for r in theirs("/preferences?include_learned=true")]
    rows += [{"kind": "quality", "id": q["id"], "text": "{} {}{}".format(
        "Wants" if q["want"] > 0 else "Avoids", q["quality"], " " + q["category"] if q["category"] else "")}
        for q in theirs(TASTES["quality"])]
    rows += [{"kind": "style", "id": s["id"], "text": "{}: {}".format(s["category"].capitalize(), {
        "cheapest": "the cheapest", "best": "the best one"}.get(s["style"], s["style"]))} for s in theirs(TASTES["style"])]
    return rows


def add_taste(body, person):
    """body: rule (vegetarian, peanuts...) with strict for an allergy, or about (an item or a brand) with liking."""
    whose = {"person_id": person or None}
    if "rule" in body:
        if not isinstance(body.get("strict"), bool):
            raise ApiError(400, "strict must be true or false")
        ask("POST", TASTES["rule"], dict(whose, rule=clean_name(body["rule"]), strict=body["strict"]))
        return {"ok": True}
    about = clean_name(body.get("about"))
    try:
        product = find_by_name(about)
    except ApiError as e:
        if e.status != 409:
            raise
        product = None  # several brands of it
    ask("POST", TASTES["like"], dict(whose, liking=liking(body), **(
        {"product_id": product["id"]} if product else {"brand": about})))
    return {"ok": True}


def liking(body):
    if isinstance(body.get("liking"), bool) or body.get("liking") not in (-2, -1, 1, 2):
        raise ApiError(400, "Choose how much")
    return body["liking"]


def remove_taste(_body, kind, taste):
    ask("DELETE", "{}/{}".format(TASTES[kind], taste))
    return {"ok": True}


def list_questions(_body):
    return [{"id": q["id"], "text": q["question"], "person": q["person_name"] or ""}
            for q in ask("GET", "/preferences/questions")]


def answer_question(body, question):
    if body.get("skip") is True:
        ask("DELETE", "/preferences/questions/{}".format(question))
    else:
        ask("POST", "/preferences", {"question_id": question, "liking": liking(body)})
    return {"ok": True}


# ---- SARA's voice: WAV recordings, made by the backend ----

def speech(_body, key):
    return send("GET", "/speech/" + key, timeout=20)


def list_voices(_body):
    return [{"id": v["id"], "about": v["description"] or "", "in_use": v["in_use"], "ready": v["ready"], "problem": v.get("problem") or ""}
            for v in ask("GET", "/voices")]


# ---- what SARA heard lately, and the AI she uses ----

def recent_commands(_body):
    """Newest first. The Jetson keeps the words, never the recordings."""
    return [{"id": c["id"], "text": c["text"], "reply": c["reply"], "at": moment(c["created_at"]).isoformat(), "typed": c["source"] == "text",
             "state": "undone" if c["undone_at"] else c["status"], "changed": c["changed"]} for c in ask("GET", "/voice/history?limit=60")]


MODEL_JOBS = {"listening": "speech_model", "commands": "command_model", "photos": "photo_model"}


def ai_models(_body):
    """jobs: which model does what, and which could. use: the last 7 days."""
    models = {m["id"]: m for m in ask("GET", "/models")}
    now, use = ask("GET", "/settings"), ask("GET", "/ai/usage?days=7")
    return {"jobs": [{"job": job, "model": now[key]["value"], "options": [
                {"id": o, "about": (models.get(o) or {}).get("description") or "", "ready": (models.get(o) or {}).get("key_configured") is not False}
                for o in now[key]["options"]]} for job, key in MODEL_JOBS.items()],
            "use": {"calls": use["calls"], "tokens": use["input_tokens"] + use["output_tokens"], "dollars": use["cost_usd"],
                    "lines": [{"for": u["purpose"], "model": u["model_id"], "calls": u["calls"], "tokens": u["input_tokens"] + u["output_tokens"],
                               "dollars": u["cost_usd"]} for u in use["lines"]]}}


def choose_model(body, job):
    if not isinstance(body.get("model"), str) or not 0 < len(body["model"]) <= 80:
        raise ApiError(400, "Choose a model")
    ask("PUT", "/settings", {MODEL_JOBS[job]: body["model"]})
    return ai_models({})


def voice_id(body):
    if not isinstance(body.get("voice"), str) or not 0 < len(body["voice"]) <= 80:
        raise ApiError(400, "Choose a voice")
    return body["voice"]


def choose_voice(body):
    ask("PUT", "/settings", {"voice": voice_id(body)})
    return {"ok": True}


def try_voice(body):
    return send("POST", "/speak", {"text": "Hello, I am Sara. You have 2 L of milk.", "voice": voice_id(body)}, 30)


def health(_body):
    return {"ok": True, "inventory": "jetson", "backend": ask("GET", "/health")["status"]}


ROUTES = [
    ("GET", r"/health", health),
    ("GET", r"/items", list_items),
    ("POST", r"/items", add_item),
    ("POST", r"/items/(\d+)/adjust", adjust_item),
    ("POST", r"/items/(\d+)/share", share_item),
    ("GET", r"/barcode/([0-9]{1,20})", look_up_barcode),
    ("GET", r"/shopping", list_shopping),
    ("POST", r"/shopping", add_shopping),
    ("POST", r"/shopping/(\d+)/done", finish_shopping),
    ("GET", r"/people", list_people),
    ("POST", r"/people", add_person),
    ("GET", r"/people/(\d{1,9})", person_things),
    ("POST", r"/people/(\d{1,9})/rename", rename_person),
    ("POST", r"/people/(\d{1,9})/delete", delete_person),
    ("GET", r"/people/(\d{1,9})/chat", show_chat),
    ("POST", r"/people/(\d{1,9})/chat", start_chat),
    ("POST", r"/people/(\d{1,9})/chat/answer", answer_chat),
    ("POST", r"/people/(\d{1,9})/chat/stop", stop_chat),
    ("GET", r"/people/(\d{1,9})/about", about),
    ("POST", r"/people/(\d{1,9})/about", add_fact),
    ("POST", r"/people/(\d{1,9})/about/(\d{1,9})/delete", remove_fact),
    ("POST", r"/people/(\d{1,9})/recordings/delete", remove_recordings),
    ("GET", r"/people/(\d{1,9})/voice", show_voice),
    ("POST", r"/people/(\d{1,9})/voice", learn_voice),
    ("POST", r"/people/(\d{1,9})/morning", set_morning),
    ("GET", r"/reminders", list_reminders),
    ("POST", r"/reminders", add_reminder),
    ("POST", r"/reminders/(\d{1,9})/done", finish_reminder),
    ("POST", r"/reminders/(\d{1,9})/delete", delete_reminder),
    ("GET", r"/announcements", announcements),
    ("POST", r"/announcements/r(\d{1,9})/(done|later)", answer_announcement),
    ("POST", r"/announcements/([a-z0-9-]{2,40})/said", announcement_said),
    ("POST", r"/meals/ideas", meal_ideas),
    ("POST", r"/meals/check", check_dish),
    ("POST", r"/meals/recipe", dish_recipe),
    ("POST", r"/meals/cooked", cooked_dish),
    ("POST", r"/meals/missing", buy_missing),
    ("GET", r"/meals/plan/(\d{4}-\d\d-\d\d)/(\d{1,2})", meal_plan),
    ("POST", r"/meals/plan", plan_meals),
    ("POST", r"/meals/plan/shopping", shop_for_meals),
    ("POST", r"/meals/plan/(\d{1,9})", change_meal),
    ("POST", r"/meals/plan/(\d{1,9})/delete", drop_meal),
    ("GET", r"/times", times),
    ("POST", r"/times", set_times),
    ("GET", r"/alerts(?:\?person=(\d{1,9}))?", running_low),
    ("GET", r"/drafts", list_drafts),
    ("POST", r"/drafts", create_draft),
    ("GET", r"/drafts/(\d+)", get_draft),
    ("POST", r"/drafts/(\d+)", change_draft),
    ("POST", r"/drafts/(\d+)/items", add_draft_item),
    ("POST", r"/drafts/(\d+)/items/(\d+)", change_draft_item),
    ("POST", r"/drafts/(\d+)/bill", add_draft_bill),
    ("GET", r"/stores", list_stores),
    ("POST", r"/drafts/(\d+)/confirm", confirm_draft),
    ("POST", r"/drafts/(\d+)/discard", discard_draft),
    ("POST", r"/voice/text", typed_command),
    ("POST", r"/voice/(\d+)/confirm", confirm_command),
    ("POST", r"/voice/(\d+)/cancel", cancel_command),
    ("POST", r"/voice/(\d+)/drop", drop_command),
    ("POST", r"/undo", undo),
    ("GET", r"/reset", reset_info),
    ("POST", r"/reset/start", start_reset),
    ("POST", r"/reset/([0-9a-f]{32})/confirm", confirm_reset),
    ("POST", r"/plan", make_plan),
    ("GET", r"/apps", list_apps),
    ("POST", r"/apps/([a-z][a-z0-9_-]{0,39})", switch_app),
    ("POST", r"/apps/([a-z][a-z0-9_-]{0,39})/search", search_app),
    ("POST", r"/apps/([a-z][a-z0-9_-]{0,39})/bill", app_bill),
    ("POST", r"/apps/([a-z][a-z0-9_-]{0,39})/choice", choose_offer),
    ("GET", r"/tastes/(\d{1,9})", list_tastes),
    ("POST", r"/tastes/(\d{1,9})", add_taste),
    ("POST", r"/tastes/(rule|like|quality|style)/(\d{1,9})/delete", remove_taste),
    ("GET", r"/questions", list_questions),
    ("POST", r"/questions/(\d{1,9})", answer_question),
    ("GET", r"/speech/([0-9a-f]{32})", speech),
    ("GET", r"/commands", recent_commands),
    ("GET", r"/ai", ai_models),
    ("POST", r"/ai/(listening|commands|photos)", choose_model),
    ("GET", r"/voices", list_voices),
    ("POST", r"/voices", choose_voice),
    ("POST", r"/voices/try", try_voice),
    ("GET", r"/spending/(week|month|last_month|year)", spending),
]
