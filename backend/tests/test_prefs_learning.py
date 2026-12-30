"""Smarter preferences: disagreement at home, learning from purchases and swaps, comparisons,
budget styles, "how did you like it?", "why this?", run-out suggestions and the summary."""

from datetime import datetime, timedelta, timezone

import pytest

from helpers import FakeApp, FakeSource, ScriptedProvider, act, offer, use_fakes, use_shops, full

ZEPTO_FEES = {"delivery_fee": 35, "free_delivery_from": 199}


@pytest.fixture
def api(client):
    from app.main import app
    yield client
    app.dependency_overrides.clear()


@pytest.fixture
def voice(api):
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    return provider


def product(client, name, base_unit="g", **fields) -> int:
    response = client.post("/products", json={"name": name, "base_unit": base_unit, **fields})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def to_buy(client, product_id, name, for_id=None) -> int:
    response = client.post("/shopping", json={"product_id": product_id, "name": name, "for_id": for_id})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def person(client, name) -> int:
    return client.post("/people", json={"name": full(name)}).json()["id"]


def like(client, **body) -> dict:
    response = client.post("/preferences", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def picked(client, **body) -> dict:
    response = client.post("/shops/plan", json=body)
    assert response.status_code == 200, response.text
    return response.json()["groups"][0]["items"][0]


def days_ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def bought(client, product_id, name, days, price=50):
    response = client.post("/purchases", json={"purchased_at": days_ago(days), "lines": [
        {"name": name, "product_id": product_id, "amount": 1, "unit": "pcs", "price": price}]})
    assert response.status_code == 201, response.text


def say(client, provider, action, person=None, text="something") -> dict:
    provider.command = {"actions": [act(**action)], "language": "en"}
    headers = {"X-Sara-Person": person} if person else {}
    response = client.post("/voice/text", json={"text": text}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def bread_on_zepto(app, client, for_id=None, hg_price=40):
    bread = product(client, "Brown Bread", brand="Britannia", package_size="400 g", category="bakery")
    to_buy(client, bread, "Brown Bread", for_id=for_id)
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Britannia Brown Bread", 50, "400 g", key="br"),
                                   offer("zepto", "Harvest Gold Brown Bread", hg_price, "400 g", key="hg",
                                         brand="Harvest Gold")])
    use_shops(app, [(z, ZEPTO_FEES, True)])
    return bread


def test_best_for_everyone(api):
    from app.main import app
    raj, prateek = person(api, "Raj"), person(api, "Prateek")
    bread_on_zepto(app, api)
    # Raj isn't keen on it: shared bread, so it only counts dearer (40 × 1.3 = 52 > 50)
    like(api, person_id=raj, brand="Harvest Gold", liking=-1, note="dry")
    assert picked(api)["name"] == "Britannia Brown Bread"
    # Prateek likes it: the two cancel out and it is ₹10 cheaper
    like(api, person_id=prateek, brand="Harvest Gold", liking=1)
    choice = picked(api)
    assert choice["name"] == "Harvest Gold Brown Bread"
    assert "Raj doesn't like Harvest Gold (dry)" in choice["notes"] and "Prateek likes Harvest Gold" in choice["notes"]
    # a hate blocks it, even for the home; "why not?" says so
    like(api, person_id=raj, brand="Harvest Gold", liking=-2)
    assert picked(api)["name"] == "Britannia Brown Bread"
    last = api.get("/shops/plan/last").json()
    assert last["items"][0]["left_out"] == [{"name": "Harvest Gold Brown Bread", "place": "Zepto",
                                             "why": "Raj hates Harvest Gold"}]


def test_personal_dislike_blocks(api):
    from app.main import app
    raj = person(api, "Raj")
    bread_on_zepto(app, api, for_id=raj)
    like(api, person_id=raj, brand="Harvest Gold", liking=-1)
    assert picked(api)["name"] == "Britannia Brown Bread"


def test_learned_from_purchases(api):
    from app.main import app
    amul = product(api, "Butter", brand="Amul", package_size="100 g", category="dairy")
    nutralite = product(api, "Butter", brand="Nutralite", package_size="100 g", category="dairy")
    to_buy(api, amul, "Butter")
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Amul Butter", 58, "100 g"),
                                   offer("zepto", "Nutralite Butter", 55, "100 g", brand="Nutralite")])
    use_shops(app, [(z, {}, True)])
    assert picked(api)["name"] == "Nutralite Butter"  # 55 × 1.05 < 58

    bought(api, nutralite, "Nutralite Butter", 40)  # tried once...
    for days in (30, 20, 10):  # ...then Amul again and again
        bought(api, amul, "Amul Butter", days)
    if not api.get("/shopping").json():
        to_buy(api, amul, "Butter")  # buying it ticked it off the list
    learned = [p for p in api.get("/preferences?include_learned=true").json() if p["learned"]]
    assert sorted((p["brand"], p["source"], p["liking"] > 0) for p in learned) == [
        ("Amul", "bought", True), ("Nutralite", "switched", False)]
    assert "Home: Amul usually bought (3 times)" in [p["text"] for p in learned]
    choice = picked(api)
    assert choice["name"] == "Amul Butter" and "Amul usually bought (3 times)" in choice["notes"]
    # what was said wins over what was learned
    like(api, brand="Nutralite", liking=2)
    assert picked(api)["name"] == "Nutralite Butter"


def test_swapping_the_pick_teaches(api):
    from app.main import app
    bread = bread_on_zepto(app, api)
    assert picked(api)["name"] == "Harvest Gold Brown Bread"
    assert api.put("/shops/zepto/choices", json={"product_id": bread, "key": "br"}).status_code == 204
    learned = {p["brand"]: p for p in api.get("/preferences?include_learned=true").json() if p["learned"]}
    assert learned["Britannia"]["liking"] > 0 and learned["Harvest Gold"]["liking"] < 0
    assert learned["Harvest Gold"]["source"] == "swapped"


def test_better_than_and_budget_styles(api):
    from app.main import app
    pepsodent = product(api, "Toothpaste", brand="Pepsodent", package_size="150 g", category="personal care")
    colgate = product(api, "Toothpaste", brand="Colgate", package_size="150 g", category="personal care")
    bru = product(api, "Coffee", brand="Bru", package_size="100 g", category="beverages")
    to_buy(api, pepsodent, "Toothpaste")
    to_buy(api, bru, "Coffee")
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Pepsodent Toothpaste", 90, "150 g"),
                                   offer("zepto", "Colgate Toothpaste", 95, "150 g", brand="Colgate"),
                                   offer("zepto", "Bru Coffee", 100, "100 g"),
                                   offer("zepto", "Nescafe Coffee", 97, "100 g", brand="Nescafe")])
    use_shops(app, [(z, {}, True)])

    def names():
        result = api.post("/shops/plan", json={}).json()
        return sorted(c["name"] for g in result["groups"] for c in g["items"])

    assert names() == ["Bru Coffee", "Pepsodent Toothpaste"]
    pref = like(api, product_id=colgate, liking=1, replaces_product_id=pepsodent)
    assert pref["text"] == "Everyone likes Colgate Toothpaste, over Pepsodent Toothpaste"
    # cheapest coffee: another brand counts only half as unfamiliar (97 × 1.025 < 100)
    style = api.put("/preferences/styles", json={"category": "beverages", "style": "cheapest"})
    assert style.status_code == 200, style.text
    assert names() == ["Colgate Toothpaste", "Nescafe Coffee"]
    assert api.put("/preferences/styles", json={"category": "beverages", "style": "fancy"}).status_code == 422


def test_how_did_you_like_it(api, voice):
    pepsodent = product(api, "Toothpaste", brand="Pepsodent", package_size="150 g", category="personal care")
    colgate = product(api, "Toothpaste", brand="Colgate", package_size="150 g", category="personal care")
    api.post("/people", json={"name": "Raj Sharma"})
    for product_id, days in ((pepsodent, 60), (colgate, 30)):
        lot = api.post("/inventory/lots", json={"product_id": product_id, "amount": 150, "unit": "g",
                                                "purchased_at": days_ago(days)})
        assert lot.status_code == 201, lot.text
    first = next(lot["id"] for lot in api.get("/inventory/lots").json() if lot["product_id"] == pepsodent)
    api.post(f"/inventory/lots/{first}/finish", json={})
    assert api.get("/preferences/questions").json() == []  # nothing was tried instead of it

    body = say(api, voice, {"kind": "finished", "name": "toothpaste", "product_id": colgate}, person="Raj")
    if body["pending"]:
        body = api.post("/voice/text", json={"text": "yes"}, headers={"X-Sara-Person": "Raj"}).json()
    assert body["reply"].endswith("How did you like the new Colgate Toothpaste?")
    questions = api.get("/preferences/questions").json()
    assert [q["question"] for q in questions] == ["How did you like the new Colgate Toothpaste?"]

    # the answer: the command model is told what SARA asked
    body = say(api, voice, {"kind": "like", "name": "toothpaste", "product_id": colgate, "liking": -1,
                            "note": "too minty", "person": "me"}, person="Raj", text="it was too minty")
    assert 'SARA just asked: "How did you like the new Colgate Toothpaste?"' in voice.prompts[-1]
    assert body["reply"] == "Noted: you don't like Colgate Toothpaste (too minty)."
    assert api.get("/preferences/questions").json() == []
    api.post("/voice/undo")
    assert len(api.get("/preferences/questions").json()) == 1 and api.get("/preferences").json() == []

    # on the screen
    question = api.get("/preferences/questions").json()[0]
    answer = api.post("/preferences", json={"question_id": question["id"], "liking": 2})
    assert answer.status_code == 201, answer.text
    assert answer.json()["text"] == "Raj loves Colgate Toothpaste" and answer.json()["source"] == "asked"
    assert api.get("/preferences/questions").json() == []


def test_minus_down_to_zero_asks_too(api):
    """The Pi's "−" button uses /use: emptying the first pack of something new asks, like finish."""
    pepsodent = product(api, "Toothpaste", brand="Pepsodent", package_size="150 g", category="personal care")
    colgate = product(api, "Toothpaste", brand="Colgate", package_size="150 g", category="personal care")
    for product_id, days in ((pepsodent, 60), (colgate, 30)):
        api.post("/inventory/lots", json={"product_id": product_id, "amount": 150, "unit": "g",
                                          "purchased_at": days_ago(days)})
    some = api.post(f"/inventory/products/{colgate}/use", json={"amount": 100, "unit": "g"}).json()
    assert some["question"] is None and api.get("/preferences/questions").json() == []
    rest = api.post(f"/inventory/products/{colgate}/use", json={"amount": 50, "unit": "g"})
    assert rest.status_code == 200, rest.text
    assert rest.json()["question"] == "How did you like the new Colgate Toothpaste?"
    assert [q["question"] for q in api.get("/preferences/questions").json()] == [
        "How did you like the new Colgate Toothpaste?"]
    # asked once only, even after more is bought and finished
    api.post("/inventory/lots", json={"product_id": colgate, "amount": 150, "unit": "g"})
    again = api.post(f"/inventory/products/{colgate}/use", json={"amount": 150, "unit": "g"}).json()
    assert again["question"] is None and len(api.get("/preferences/questions").json()) == 1


def test_why_by_voice_and_summary(api, voice):
    from app.main import app
    raj = person(api, "Raj")
    bread_on_zepto(app, api, hg_price=46)
    like(api, person_id=raj, brand="Britannia", liking=2, note="soft")
    say(api, voice, {"kind": "plan_shopping"}, text="cheapest way?")
    body = say(api, voice, {"kind": "ask_why", "name": "bread", "brand": "Britannia"}, text="why britannia?")
    assert body["reply"] == ("I picked Britannia Brown Bread on Zepto for ₹50: Raj loves Britannia (soft); "
                             "₹4 more than Harvest Gold Brown Bread on Zepto.")
    body = say(api, voice, {"kind": "ask_why", "brand": "Harvest Gold"}, text="why not harvest gold?")
    assert body["reply"].startswith("Harvest Gold Brown Bread on Zepto was ₹46. I picked Britannia Brown Bread")

    api.post("/preferences/rules", json={"person_id": raj, "rule": "vegetarian"})
    summary = api.get(f"/preferences/summary?person_id={raj}").json()
    assert summary["lines"] == ["Raj: vegetarian.", "Raj loves Britannia (soft)."]
    body = say(api, voice, {"kind": "ask_prefs", "person": "me"}, person="Raj", text="what do I like?")
    assert body["reply"] == "You: vegetarian. You love Britannia (soft)."
    assert len(api.get("/preferences/summary?max_chars=80").json()["text"]) <= 80


def test_run_out_alert_suggests_a_liked_one(api):
    zepto = next(s["id"] for s in api.get("/stores").json() if s["name"] == "Zepto")
    colgate = product(api, "Toothpaste", brand="Colgate", package_size="150 g", category="personal care")
    sensodyne = product(api, "Toothpaste", brand="Sensodyne", package_size="100 g", category="personal care")
    api.post("/inventory/lots", json={"product_id": colgate, "amount": 10, "unit": "g"})
    api.put("/routines", json={"product_id": colgate, "amount": 6, "unit": "g", "every_days": 1})
    for product_id, price, amount in ((colgate, 90, 150), (sensodyne, 140, 100)):
        api.post("/prices", json={"product_id": product_id, "store_id": zepto, "price": price, "amount": amount,
                                  "unit": "g"})
    alert = api.get("/alerts").json()[0]
    assert alert["suggestion"] is None
    like(api, product_id=sensodyne, liking=2)
    alert = api.get("/alerts").json()[0]
    assert alert["suggestion"] == ("Try Sensodyne Toothpaste instead (Everyone loves Sensodyne Toothpaste): "
                                   "₹1,400/kg at Zepto last time.")


def test_deleting_someone_removes_their_tastes(api):
    raj = person(api, "Raj")
    like(api, person_id=raj, brand="Amul", liking=1)
    api.post("/preferences/rules", json={"person_id": raj, "rule": "avoid:peanuts", "strict": True})
    api.post("/preferences/qualities", json={"person_id": raj, "quality": "low sugar"})
    api.put("/preferences/styles", json={"person_id": raj, "category": "snacks", "style": "best"})
    gone = api.delete(f"/people/{raj}")
    assert gone.status_code == 200, gone.text
    assert gone.json()["preferences_removed"] == 4
    for path in ("/preferences", "/preferences/rules", "/preferences/qualities", "/preferences/styles"):
        assert api.get(path).json() == [], path
