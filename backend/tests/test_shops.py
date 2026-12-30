"""Shopping apps and the shopping planner: reading Zepto's and Instamart's answers, the MCP
client's safety, fees, splitting the list across apps and shops, preferences and ratings."""

import json

import httpx
import pytest
from helpers import FakeApp, offer, use_shops

from app.db.models import BaseUnit
from app.shops import instamart, zepto
from app.shops.base import ShopError
from app.shops.fees import estimate
from app.shops.mcp import McpClient
from app.shops.packs import amount_in, packs_for, readings
from app.shops.registry import FeeRules


# ---------- reading packs and app answers ----------

@pytest.mark.parametrize("text, unit, amount", [
    ("500 g", BaseUnit.g, 500), ("900 g - 1 kg", BaseUnit.g, 950), ("2 x 200 g", BaseUnit.g, 400),
    ("Pack of 6", BaseUnit.pcs, 6), ("1 pc (400-600 g)", BaseUnit.pcs, 1), ("1 pc (400-600 g)", BaseUnit.g, 500),
    ("1 L", BaseUnit.ml, 1000), ("750ml", BaseUnit.ml, 750), ("Pack of 2 (200 g each)", BaseUnit.g, 400),
    ("1 kg (approx. 8-10 pcs)", BaseUnit.pcs, 9),
])
def test_pack_sizes(text, unit, amount):
    assert amount_in(text, unit) == amount


def test_packs_needed():
    assert packs_for(1000, 500) == 2
    assert packs_for(1100, 500) == 3
    assert packs_for(None, 500) == 1
    assert packs_for(300, None) == 1
    assert readings("assorted") == []


SEARCH = """Here is what I found:
1. Potato - ₹32 (900 g - 1 kg)
2. Baby Potato - ₹24 (500 g) Out of stock
3. Amul Taaza Toned Milk - ₹27 (500 ml)

[potato:1] pvid: p1, spid: s1
[potato:2] pvid: p2, spid: s2
[milk:3] pvid: m1, spid: s3
"""

BILL = """1. Potato × 2 — ₹64
2. Amul Taaza Toned Milk × 1 — ₹27
📍 **Delivering to:** home
Somewhere 1
Payment Method: COD
  Item Total: ₹253
  Item Discount: -₹46
  Delivery Fee: FREE (was ₹35)
  Packaging Fee: ₹13
**Amount To Pay: ₹220**
"""


def test_zepto_search_and_bill_text():
    found = zepto.parse_search(SEARCH, ["potato", "milk"])
    assert [o.name for o in found["potato"]] == ["Potato"]  # the out-of-stock one is left out
    potato = found["potato"][0]
    assert (potato.price, potato.quantity, potato.base_unit, potato.key) == (32, 950, BaseUnit.g, "p1")
    assert found["milk"][0].ref == {"pvid": "m1", "spid": "s3"}

    bill = zepto.parse_bill(BILL)
    assert bill.total == 220 and bill.items_total == 207
    assert [(f.name, f.amount, f.was) for f in bill.fees] == [("Delivery Fee", 0, 35), ("Packaging Fee", 13, None)]
    assert bill.lines[0].quantity == 2


def test_zepto_changed_answers_stop():
    with pytest.raises(ShopError):
        zepto.parse_search("1. Potato - ₹32 (1 kg)\n", ["potato"])  # ids missing
    with pytest.raises(ShopError):
        zepto.parse_bill("Your order looks great!")
    with pytest.raises(ShopError):
        zepto.parse_cart("Something else entirely")
    assert zepto.parse_cart("Your cart is empty") == []


def test_instamart_products_and_bill():
    data = {"success": True, "data": {"products": [{
        "displayName": "Amul Butter", "brand": "Amul", "inStock": True, "variations": [
            {"spinId": "sp1", "skuId": "sk1", "quantityDescription": "100 g", "displayName": "Amul Butter",
             "brandName": "Amul", "price": {"mrp": "60", "offerPrice": "56"}, "isInStockAndAvailable": True,
             "rating": {"value": "4.6", "count": "12.3k"}},
            {"spinId": "sp2", "quantityDescription": "500 g", "displayName": "Amul Butter",
             "price": {"mrp": 285, "offerPrice": 270}, "isInStockAndAvailable": False}]}]}}
    offers = instamart.parse_products(instamart._data({"data": data}))
    assert len(offers) == 1
    butter = offers[0]
    assert (butter.price, butter.mrp, butter.quantity, butter.rating, butter.rating_count) == (56, 60, 100, 4.6, 12300)

    cart = {"data": {"billBreakdown": {"lineItems": [
        {"label": "Item Total", "value": "₹156"}, {"label": "Delivery Fee", "value": "FREE"},
        {"label": "Handling Fee", "value": "₹9"}, {"label": "Item Discount", "value": "-₹6"}],
        "toPay": {"label": "To Pay", "value": "₹159"}}}}
    bill = instamart.parse_bill(instamart._data(cart))
    assert bill.total == 159 and bill.items_total == 150
    assert [(f.name, f.amount) for f in bill.fees] == [("Delivery Fee", 0), ("Handling Fee", 9)]


# ---------- the MCP client never orders ----------

def _client(tmp_path, seen):
    sign_in = tmp_path / "zepto.json"
    sign_in.write_text(json.dumps({"access": "a", "refresh": "r", "client": "c"}))

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if body["method"] == "tools/call":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"],
                                             "result": {"content": [{"type": "text", "text": "ok"}]}})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body.get("id"), "result": {}},
                              headers={"Mcp-Session-Id": "x"})

    return McpClient("https://app.example/mcp", "https://app.example/token", sign_in,
                     {"search", "create_order", "checkout"}, http=httpx.Client(transport=httpx.MockTransport(answer)))


def test_mcp_client_refuses_order_tools(tmp_path):
    seen = []
    client = _client(tmp_path, seen)
    for name in ("create_order", "checkout", "anything_else"):
        with pytest.raises(ShopError):
            client.call(name)
    assert seen == []  # refused before anything was sent
    assert client.call("search", q="milk")["text"] == "ok"


def test_bill_preview_cannot_confirm(tmp_path):
    seen = []
    client = _client(tmp_path, seen)
    client.preview_order("create_order", {"userAddressId": "a", "confirmOrder": True})
    sent = [b for b in seen if b["method"] == "tools/call"][-1]
    assert sent["params"]["arguments"]["confirmOrder"] is False
    with pytest.raises(ShopError):
        client.preview_order("checkout", {})


def test_signed_out_and_ended(tmp_path):
    client = McpClient("https://app.example/mcp", "https://app.example/token", tmp_path / "none.json", {"search"},
                       http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401))))
    assert not client.signed_in()
    with pytest.raises(ShopError, match="Not signed in"):
        client.call("search")


def test_fee_estimate():
    rules = FeeRules(delivery_fee=35, free_delivery_from=199, packaging_fee=13, small_cart_fee=15, small_cart_below=99)
    assert sum(f.amount for f in estimate(rules, 250)) == 13
    assert sum(f.amount for f in estimate(rules, 150)) == 48
    assert sum(f.amount for f in estimate(rules, 50)) == 63
    assert [f.name for f in estimate(FeeRules(), 100, usual_charges=20)] == ["Usual charges (past orders)"]


# ---------- the planner ----------

ZEPTO_FEES = {"delivery_fee": 35, "free_delivery_from": 199}
INSTA_FEES = {"delivery_fee": 25, "free_delivery_from": 149}


@pytest.fixture
def api(client):
    from app.main import app
    yield client
    app.dependency_overrides.clear()


def product(client, name, base_unit, **fields) -> int:
    response = client.post("/products", json={"name": name, "base_unit": base_unit, **fields})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def to_buy(client, product_id, name, note=None, for_id=None) -> int:
    response = client.post("/shopping", json={"product_id": product_id, "name": name, "quantity_note": note,
                                              "for_id": for_id})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def store_id(client, name) -> int:
    return next(s["id"] for s in client.get("/stores").json() if s["name"] == name)


def plan(client, **body) -> dict:
    response = client.post("/shops/plan", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def groceries(client):
    milk = product(client, "Milk", "ml", brand="Amul", package_size="1 l")
    atta = product(client, "Atta", "g", brand="Aashirvaad", package_size="5 kg")
    to_buy(client, milk, "Milk")
    to_buy(client, atta, "Atta")
    return milk, atta


def two_apps(app, zepto_milk=70, insta_milk=62, extra=()):
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Amul Taaza Milk", zepto_milk, "1 L"),
                                   offer("zepto", "Aashirvaad Atta", 240, "5 kg"), *extra])
    i = FakeApp("instamart", "Swiggy Instamart", [offer("instamart", "Amul Taaza Milk", insta_milk, "1 L"),
                                                  offer("instamart", "Aashirvaad Whole Wheat Atta", 250, "5 kg")])
    use_shops(app, [(z, ZEPTO_FEES, True), (i, INSTA_FEES, True)])
    return z, i


def test_split_only_when_fees_allow(api):
    from app.main import app
    groceries(api)
    two_apps(app)
    # Milk is ₹8 cheaper on Instamart, but alone there it pays ₹25 delivery: all on Zepto is cheapest.
    result = plan(api)
    assert [g["place"] for g in result["groups"]] == ["Zepto"]
    assert result["total"] == 310 and result["fees_total"] == 0
    assert result["saving"] == 0 and result["alternatives"][0]["label"] == "Everything on Zepto"
    assert "Cheapest way: order Amul Taaza Milk and Aashirvaad Atta on Zepto, ₹310, free delivery." in result["summary"]


def test_split_when_it_pays(api):
    from app.main import app
    milk, atta = groceries(api)
    juice = product(api, "Juice", "ml", brand="Real", package_size="1 l")
    to_buy(api, juice, "Juice")
    # Instamart's milk and juice are much cheaper and reach its free delivery together.
    two_apps(app, insta_milk=50, extra=[offer("zepto", "Real Mixed Fruit Juice", 120, "1 L")])
    from app.shops.registry import get_shop_registry
    registry = app.dependency_overrides[get_shop_registry]()
    registry.app("instamart").offers.append(offer("instamart", "Real Fruit Juice", 100, "1 L"))
    result = plan(api)
    places = {g["place"]: sorted(c["label"] for c in g["items"]) for g in result["groups"]}
    assert places == {"Zepto": ["Aashirvaad Atta"], "Swiggy Instamart": ["Amul Milk", "Real Juice"]}
    assert result["total"] == 390  # 240 free delivery + 150 free delivery
    assert result["saving"] == 10  # against everything on Instamart (400; Zepto 430)
    assert "That's ₹10 less than everything on swiggy instamart." in result["summary"]


def test_outside_only_if_it_saves_enough(api):
    from app.main import app
    groceries(api)
    onions = product(api, "Onion", "g", package_size="1 kg")
    to_buy(api, onions, "Onion")
    api.post("/prices", json={"product_id": onions, "store_id": store_id(api, "Local shop"), "price": 30,
                              "amount": 1, "unit": "kg"})
    two_apps(app, extra=[offer("zepto", "Onion", 45, "1 kg")])
    result = plan(api)
    assert [g["place"] for g in result["groups"]] == ["Zepto"]
    assert result["outside_saving"] == 15
    assert "Going out would save only ₹15, less than ₹50, so it's all delivered." in result["summary"]

    from app.shops.registry import get_shop_registry
    app.dependency_overrides[get_shop_registry]().config.planner.outside_min_saving = 10
    result = plan(api)
    assert {g["place"]: g["kind"] for g in result["groups"]} == {"Zepto": "app", "Local shop": "outside"}
    assert "get Onion from Local shop, about ₹30" in result["summary"]


def test_substitutes_preferences_and_ratings(api):
    from app.main import app
    bread = product(api, "Brown Bread", "g", brand="Britannia", package_size="400 g", category="bakery")
    to_buy(api, bread, "Brown Bread")
    other = offer("zepto", "Harvest Gold Brown Bread", 40, "400 g", key="hg", brand="Harvest Gold")
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Britannia Brown Bread", 50, "400 g", key="br"), other])
    use_shops(app, [(z, ZEPTO_FEES, True)])

    # another brand, ₹10 cheaper: worth trying (it counts only 5% dearer)
    result = plan(api)
    picked = result["groups"][0]["items"][0]
    assert (picked["name"], picked["substitute"]) == ("Harvest Gold Brown Bread", True)
    assert "I went for Harvest Gold Brown Bread instead of Britannia Brown Bread." in result["summary"]

    # someone at home doesn't like that brand: never bought for everyone
    raj = api.post("/people", json={"name": "Raj Sharma"}).json()["id"]
    pref = api.post("/preferences", json={"person_id": raj, "brand": "harvest gold", "liking": -1, "note": "dry"})
    assert pref.status_code == 201, pref.text
    assert pref.json()["text"] == "Raj doesn't like harvest gold (dry)"
    picked = plan(api)["groups"][0]["items"][0]
    assert picked["name"] == "Britannia Brown Bread"
    assert "Raj doesn't like harvest gold (dry)" not in picked["notes"]  # it was left out, not noted

    # gone again, but the public rates it poorly
    api.delete(f"/preferences/{pref.json()['id']}")
    other.rating, other.rating_count = 3.1, 800
    assert plan(api, refresh=True)["groups"][0]["items"][0]["name"] == "Britannia Brown Bread"


def test_liked_beats_slightly_cheaper(api):
    from app.main import app
    bread = product(api, "Brown Bread", "g", brand="Britannia", package_size="400 g")
    to_buy(api, bread, "Brown Bread")
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Britannia Brown Bread", 50, "400 g"),
                                   offer("zepto", "Modern Brown Bread", 47, "400 g", brand="Modern")])
    use_shops(app, [(z, ZEPTO_FEES, True)])
    assert plan(api)["groups"][0]["items"][0]["name"] == "Modern Brown Bread"
    api.post("/preferences", json={"product_id": bread, "liking": 2})
    item = plan(api)["groups"][0]["items"][0]
    assert item["name"] == "Britannia Brown Bread"
    assert item["notes"] == ["Everyone loves Britannia Brown Bread", "₹3 more than Modern Brown Bread on Zepto"]


def test_amounts_from_the_list(api):
    from app.main import app
    potato = product(api, "Potato", "g")
    to_buy(api, potato, "Potato", note="2 kg")
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Potato", 32, "900 g - 1 kg"),
                                   offer("zepto", "Potato Combo", 110, "2 kg")])
    use_shops(app, [(z, {}, True)])
    item = plan(api)["groups"][0]["items"][0]
    assert (item["name"], item["packs"], item["cost"]) == ("Potato", 3, 96)  # 3 × 950 g covers 2 kg


def test_app_down_falls_back_to_history(api):
    from app.main import app
    milk, atta = groceries(api)
    api.post("/prices", json={"product_id": milk, "store_id": store_id(api, "Zepto"), "price": 66, "amount": 1,
                              "unit": "l"})
    z, i = two_apps(app)
    z.fail = "Zepto answered 503"
    i._signed_in = False
    result = plan(api)
    assert result["problems"] == ["Zepto: Zepto answered 503", "Swiggy Instamart: not signed in"]
    assert [(g["place"], g["estimate"]) for g in result["groups"]] == [("Zepto", True)]
    assert result["missing"] == ["Aashirvaad Atta"]
    assert "No price for Aashirvaad Atta." in result["summary"] and "Couldn't check Zepto and Swiggy Instamart." in result["summary"]


def test_switching_apps(api):
    from app.main import app
    groceries(api)
    two_apps(app)
    listed = {a["id"]: a["enabled"] for a in api.get("/shops").json()}
    assert listed == {"zepto": True, "instamart": True}
    assert api.put("/shops/zepto", json={"enabled": False}).json()["enabled"] is False
    result = plan(api)
    assert [g["place"] for g in result["groups"]] == ["Swiggy Instamart"]
    assert api.put("/shops/nope", json={"enabled": True}).status_code == 404


def test_bill_and_learned_fees(api):
    from app.main import app
    groceries(api)
    z, i = two_apps(app)
    i.bill_touches_app_cart, i.delivery, i.free_from = True, 30, 149
    plan(api)  # searches, so the products are known
    key = next(o.key for o in i.offers if "Milk" in o.name)
    refused = api.post("/shops/instamart/bill", json={"items": [{"key": key, "packs": 1}]})
    assert refused.status_code == 409
    bill = api.post("/shops/instamart/bill", json={"items": [{"key": key, "packs": 1}], "replace_app_cart": True})
    assert bill.status_code == 200, bill.text
    assert bill.json()["total"] == 92 and bill.json()["fees"][0]["amount"] == 30
    fees = next(a for a in api.get("/shops").json() if a["id"] == "instamart")["fees"]
    assert fees["delivery_fee"] == 30  # learned from the bill (shops.yaml said 25)
    assert api.get("/shops/bills").json()[0]["id"] == bill.json()["id"]
    assert api.post("/shops/zepto/bill", json={"items": [{"key": "nope", "packs": 1}]}).status_code == 502


def test_choices_are_remembered(api):
    from app.main import app
    potato = product(api, "Potato", "g", package_size="1 kg")
    to_buy(api, potato, "Potato")
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Potato", 32, "1 kg", key="cheap"),
                                   offer("zepto", "Organic Potato", 60, "1 kg", key="organic")])
    use_shops(app, [(z, {}, True)])
    assert plan(api)["groups"][0]["items"][0]["offer"]["key"] == "cheap"
    assert api.put("/shops/zepto/choices", json={"product_id": potato, "key": "organic"}).status_code == 204
    assert plan(api)["groups"][0]["items"][0]["offer"]["key"] == "organic"


# ---------- by voice ----------

@pytest.fixture
def voice(api):
    from helpers import FakeSource, ScriptedProvider, use_fakes
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    return provider


def say(client, provider, action, person=None, text="something") -> dict:
    from helpers import act
    provider.command = {"actions": [act(**action)], "language": "en"}
    headers = {"X-Sara-Person": person} if person else {}
    response = client.post("/voice/text", json={"text": text}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_cheapest_way_by_voice(api, voice):
    from app.main import app
    groceries(api)
    two_apps(app)
    body = say(api, voice, {"kind": "plan_shopping"}, text="what's the cheapest way to buy the list?")
    assert body["reply"].startswith("Cheapest way: order Amul Taaza Milk and Aashirvaad Atta on Zepto, ₹310")
    assert body["pending"] is False
    assert "zepto: Zepto (used for prices)" in voice.prompts[-1]


def test_likes_by_voice_and_undo(api, voice):
    from app.main import app
    api.post("/people", json={"name": "Raj Sharma"})
    bread = product(api, "Brown Bread", "g", brand="Britannia", package_size="400 g")
    to_buy(api, bread, "Brown Bread")
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Britannia Brown Bread", 50, "400 g"),
                                   offer("zepto", "Harvest Gold Brown Bread", 40, "400 g", brand="Harvest Gold")])
    use_shops(app, [(z, ZEPTO_FEES, True)])
    body = say(api, voice, {"kind": "like", "name": "bread", "brand": "Harvest Gold", "liking": -1,
                            "person": "me", "note": "too dry"}, person="Raj")
    assert body["reply"] == "Noted: you don't like Harvest Gold (too dry)."
    assert body["pending"] is False
    assert [p["text"] for p in api.get("/preferences").json()] == ["Raj doesn't like Harvest Gold (too dry)"]
    assert plan(api)["groups"][0]["items"][0]["name"] == "Britannia Brown Bread"
    # changing one's mind replaces the old one; undo brings it back
    say(api, voice, {"kind": "like", "brand": "Harvest Gold", "liking": 1, "person": "me"}, person="Raj")
    assert [p["liking"] for p in api.get("/preferences").json()] == [1]
    assert api.post("/voice/undo").status_code == 200
    assert [p["liking"] for p in api.get("/preferences").json()] == [-1]
    # about one of our products, by everyone
    body = say(api, voice, {"kind": "like", "product_id": bread, "name": "brown bread", "liking": 2})
    assert body["reply"] == "Noted: everyone loves Britannia Brown Bread."


def test_switch_apps_by_voice(api, voice):
    from app.main import app
    two_apps(app)
    body = say(api, voice, {"kind": "set_app", "name": "zepto", "enabled": False}, text="stop checking zepto")
    assert body["pending"] is True and body["reply"] == "Stop using Zepto for prices? Say yes or no."
    assert api.post("/voice/text", json={"text": "yes"}).json()["reply"] == "Stopped checking Zepto."
    assert {a["id"]: a["enabled"] for a in api.get("/shops").json()}["zepto"] is False
    api.post("/voice/undo")
    assert {a["id"]: a["enabled"] for a in api.get("/shops").json()}["zepto"] is True
    body = say(api, voice, {"kind": "set_app", "name": "blinkit", "enabled": True})
    assert body["reply"] == "Which app? I know Zepto and Swiggy Instamart."
