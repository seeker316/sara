"""Diet rules, allergies and qualities: checking products (labels, names, a model), the planner
keeping out what breaks a rule, voice commands for them, and the command prompt's size."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session

from helpers import FakeApp, FakeSource, ScriptedProvider, act, offer, use_fakes, use_shops


# ---------- without a database ----------

def test_label_traits():
    from app.barcode.lookup import label_traits
    traits = label_traits({"labels_tags": ["en:organic", "en:no-added-sugar"],
                           "ingredients_analysis_tags": ["en:non-vegan", "en:vegetarian"],
                           "allergens_tags": ["en:milk", "en:peanuts"], "traces_tags": ["en:nuts"],
                           "nutriments": {"sugars_100g": 12}})
    assert traits == {"vegan": "no", "vegetarian": "yes", "organic": "yes", "low sugar": "yes",
                      "contains milk": "yes", "contains peanuts": "yes", "contains nuts": "yes"}
    assert label_traits({"ingredients_analysis_tags": ["en:non-vegetarian"], "nutriments": {"sugars_100g": 3}}) == {
        "vegetarian": "no", "vegan": "no", "low sugar": "yes"}
    assert label_traits({}) == {}


@pytest.mark.parametrize("name, category, trait, value", [
    ("Chicken Masala Noodles", "ready to eat", "vegetarian", "no"),
    ("Veg Chicken-style Nuggets", "frozen", "vegetarian", "yes"),  # "veg" on the pack wins over the word chicken
    ("Amul Taaza Milk", "dairy", "vegetarian", "yes"),
    ("Amul Taaza Milk", "dairy", "vegan", "no"),
    ("Onion", "vegetables", "jain friendly", "no"),
    ("Tomato", "vegetables", "contains peanuts", "no"),
    ("Bikaji Peanut Bhujia", "snacks", "contains peanuts", "yes"),
    ("Haldiram's Aloo Bhujia", "snacks", "contains peanuts", "unknown"),
    ("Eggless Cake", "bakery", "contains egg", "no"),
    ("Britannia Sugar Free Cookies", "snacks", "low sugar", "yes"),
    ("24 Mantra Organic Atta", "staples", "organic", "yes"),
])
def test_traits_from_names(name, category, trait, value):
    from app.prefs.traits import from_name
    assert from_name(name, category, trait) == value


def test_rules_said_differently():
    from app.prefs.service import PreferenceError, normal_rule
    assert normal_rule("Veg") == "vegetarian"
    assert normal_rule("no eggs") == "eggless"
    assert normal_rule("groundnuts") == "avoid:peanuts"
    assert normal_rule("allergic to Peanuts") == "avoid:peanuts"
    assert normal_rule("avoid:palm oil") == "avoid:palm oil"
    with pytest.raises(PreferenceError):
        normal_rule("")


def test_fading():
    from app.prefs.learn import fade, said_fade
    now = datetime.now(timezone.utc)
    assert fade(now - timedelta(days=120), now, 120) == pytest.approx(0.5)
    assert said_fade(now - timedelta(days=365), now, 365) == pytest.approx(0.75)
    assert said_fade(now - timedelta(days=3650), now, 365) > 0.5  # what was said never fades below half


def test_command_prompt_stays_small():
    from app.commands.understand import MAX_OTHER_PRODUCTS, build_command_prompt
    household = {"stock": "\n".join(f"{i}: Amul Taaza Toned Milk, 500 ml left, pack of 1 L" for i in range(40)),
                 "products": "\n".join(f"{i}: Britannia Brown Bread, g, pack of 400 g"
                                       for i in range(MAX_OTHER_PRODUCTS)),
                 "shopping": "\n".join("Milk (1 L)" for _ in range(10)), "people": "Prateek, Raj"}
    prompt = build_command_prompt("do litre doodh aaya", None, household, switchable="voices: sara")
    assert len(prompt) < 16_500  # about 4,100 tokens (16,000 until the meal actions came)
    fixed = build_command_prompt("x", None, {"stock": "", "products": "", "shopping": "", "people": ""})
    assert prompt.startswith(fixed.split("People in the household")[0])  # the fixed part comes first (cacheable)


# ---------- the planner ----------

@pytest.fixture
def api(client):
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    client.provider = provider
    yield client
    app.dependency_overrides.clear()


def product(client, name, base_unit="g", **fields) -> int:
    response = client.post("/products", json={"name": name, "base_unit": base_unit, **fields})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def plan(client, **body) -> dict:
    response = client.post("/shops/plan", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_diet_rule_keeps_out_what_breaks_it(api):
    from app.main import app
    raj = api.post("/people", json={"name": "Raj Sharma"}).json()["id"]
    noodles = product(api, "Noodles", brand="Maggi", package_size="70 g", category="ready to eat")
    api.post("/shopping", json={"product_id": noodles, "name": "Noodles"})
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Maggi Masala Noodles", 14, "70 g"),
                                   offer("zepto", "Ching's Chicken Noodles", 12, "70 g", brand="Ching's")])
    use_shops(app, [(z, {}, True)])
    assert plan(api)["groups"][0]["items"][0]["name"] == "Ching's Chicken Noodles"
    rule = api.post("/preferences/rules", json={"person_id": raj, "rule": "veg"})
    assert rule.status_code == 201 and rule.json()["text"] == "Raj: vegetarian"
    assert plan(api)["groups"][0]["items"][0]["name"] == "Maggi Masala Noodles"
    left_out = api.get("/shops/plan/last").json()["items"][0]["left_out"]
    assert left_out == [{"name": "Ching's Chicken Noodles", "place": "Zepto",
                         "why": "breaks a diet rule: vegetarian (Raj)"}]


def test_allergy_needs_a_confirmed_safe_product(api):
    from app.main import app
    from app.db.models import ProductTrait
    from app.db.session import get_engine
    raj = api.post("/people", json={"name": "Raj Sharma"}).json()["id"]
    bhujia = product(api, "Bhujia", brand="Haldiram's", package_size="200 g", category="snacks")
    api.post("/shopping", json={"product_id": bhujia, "name": "Bhujia"})
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Haldiram's Aloo Bhujia", 50, "200 g"),
                                   offer("zepto", "Bikaji Peanut Bhujia", 40, "200 g", brand="Bikaji"),
                                   offer("zepto", "Balaji Bhujia", 45, "200 g", brand="Balaji")])
    use_shops(app, [(z, {}, True)])
    api.post("/preferences/rules", json={"person_id": raj, "rule": "peanuts", "strict": True})

    # nothing confirmed safe (and no model asked): the cheapest one that isn't known to have peanuts
    item = plan(api, look_up_traits=0)["groups"][0]["items"][0]
    assert item["name"] == "Balaji Bhujia"
    assert "check the label: couldn't confirm it has no peanuts (Raj)" in item["notes"]
    assert api.provider.trait_prompts == []

    # one is known to be safe: the unsure one is left out, even though it is cheaper
    with Session(get_engine()) as session:
        session.add(ProductTrait(key="haldiram s aloo bhujia", trait="contains peanuts", value="no", source="test"))
        session.commit()
    last = plan(api, look_up_traits=0)
    assert last["groups"][0]["items"][0]["name"] == "Haldiram's Aloo Bhujia"
    whys = {o["name"]: o["why"] for o in api.get("/shops/plan/last").json()["items"][0]["left_out"]}
    assert whys == {"Bikaji Peanut Bhujia": "breaks a diet rule: allergic to peanuts (Raj)",
                    "Balaji Bhujia": "check the label: couldn't confirm it has no peanuts (Raj)"}

    # a model is asked about the one still unknown, once; the answer is kept
    api.provider.traits = {"contains peanuts": "no"}
    assert plan(api)["groups"][0]["items"][0]["name"] == "Balaji Bhujia"
    assert len(api.provider.trait_prompts) == 1 and "Balaji Bhujia" in api.provider.trait_prompts[0]
    plan(api)
    assert len(api.provider.trait_prompts) == 1  # kept from the first time
    usage = api.get("/ai/usage").json()
    assert [(line["purpose"], line["calls"]) for line in usage["lines"]] == [("traits", 1)]


def test_wanted_quality_wins(api):
    from app.main import app
    biscuits = product(api, "Biscuits", brand="Britannia", package_size="200 g", category="snacks")
    api.post("/shopping", json={"product_id": biscuits, "name": "Biscuits"})
    z = FakeApp("zepto", "Zepto", [offer("zepto", "Britannia Marie Biscuits", 30, "200 g"),
                                   offer("zepto", "Britannia Sugar Free Biscuits", 30, "200 g")])
    use_shops(app, [(z, {}, True)])
    assert plan(api)["groups"][0]["items"][0]["name"] == "Britannia Marie Biscuits"
    wanted = api.post("/preferences/qualities", json={"quality": "Low-Sugar", "category": "snacks"})
    assert wanted.status_code == 201 and wanted.json()["quality"] == "low sugar"
    item = plan(api)["groups"][0]["items"][0]
    assert item["name"] == "Britannia Sugar Free Biscuits" and "low sugar" in item["notes"]


def test_wanted_and_avoided_qualities_choose(api):
    """A quality said for a kind of thing is a filter, not a nudge: even at a much higher price."""
    from app.db.models import ProductTrait
    from app.db.session import get_engine
    from app.main import app
    from app.reviews.service import review_key
    biscuits = product(api, "Biscuits", brand="Parle-G", package_size="250 g", category="snacks")
    api.post("/shopping", json={"product_id": biscuits, "name": "Biscuits"})
    parle = offer("zepto", "Parle-G Biscuits", 25, "250 g", key="parle", brand="Parle-G")
    nutri = offer("zepto", "Britannia NutriChoice Sugar Free Biscuits", 40, "250 g", key="nutri", brand="Britannia")
    use_shops(app, [(FakeApp("zepto", "Zepto", [parle, nutri]), {}, True)])
    wanted = api.post("/preferences/qualities", json={"quality": "low sugar", "category": "biscuits"}).json()

    result = plan(api, look_up_traits=0, refresh=True)
    assert result["groups"][0]["items"][0]["name"] == "Britannia NutriChoice Sugar Free Biscuits"
    assert "I skipped Parle-G Biscuits (₹15 less): not known to be low sugar." in result["summary"]
    left_out = api.get("/shops/plan/last").json()["items"][0]["left_out"]
    assert left_out == [{"name": "Parle-G Biscuits", "place": "Zepto", "why": "not known to be low sugar"}]

    # none has it: everything competes, and SARA says so
    use_shops(app, [(FakeApp("zepto", "Zepto", [parle]), {}, True)])
    result = plan(api, look_up_traits=0, refresh=True)
    assert "I couldn't find low sugar biscuits, so I got Parle-G Biscuits." in result["summary"]

    # avoided: those known to have it are left out while another is there
    api.delete(f"/preferences/qualities/{wanted['id']}")
    api.post("/preferences/qualities", json={"quality": "palm oil", "want": -1, "category": "biscuits"})
    with Session(get_engine()) as session:
        session.add(ProductTrait(key=review_key("Parle-G", "Parle-G Biscuits"), trait="palm oil", value="yes",
                                 source="test"))
        session.commit()
    use_shops(app, [(FakeApp("zepto", "Zepto", [parle, nutri]), {}, True)])
    result = plan(api, look_up_traits=0, refresh=True)
    assert result["groups"][0]["items"][0]["name"] == "Britannia NutriChoice Sugar Free Biscuits"
    assert "I skipped Parle-G Biscuits (₹15 less): has palm oil, which is avoided." in result["summary"]


def test_best_style_picks_the_best_rated(api):
    from app.main import app
    coffee = product(api, "Coffee", brand="Nescafe", package_size="100 g", category="beverages")
    api.post("/shopping", json={"product_id": coffee, "name": "Coffee"})

    def coffees(davidoff_price):
        return [offer("zepto", "Bru Instant Coffee", 250, "100 g", key="bru", brand="Bru", rating=4.0,
                      rating_count=9000),
                offer("zepto", "Nescafe Classic Instant Coffee", 320, "100 g", key="nes", brand="Nescafe", rating=4.3,
                      rating_count=21000),
                offer("zepto", "Davidoff Rich Aroma Coffee", davidoff_price, "100 g", key="dav", brand="Davidoff",
                      rating=4.6, rating_count=5000)]

    use_shops(app, [(FakeApp("zepto", "Zepto", coffees(480)), {}, True)])
    assert plan(api, look_up_traits=0, refresh=True)["groups"][0]["items"][0]["name"] == "Bru Instant Coffee"  # balanced
    assert api.put("/preferences/styles", json={"category": "coffee", "style": "best"}).status_code == 200
    result = plan(api, look_up_traits=0, refresh=True)
    assert result["groups"][0]["items"][0]["name"] == "Davidoff Rich Aroma Coffee"
    assert ("I skipped Bru Instant Coffee (₹230 less): rated 4.0, Davidoff Rich Aroma Coffee 4.6, and you want "
            "the best.") in result["summary"]

    # more than twice the cheapest: the best-rated one below that
    use_shops(app, [(FakeApp("zepto", "Zepto", coffees(600)), {}, True)])
    assert plan(api, look_up_traits=0, refresh=True)["groups"][0]["items"][0]["name"] == "Nescafe Classic Instant Coffee"

    # your own liking comes first
    api.post("/preferences", json={"brand": "Bru", "liking": 1})
    use_shops(app, [(FakeApp("zepto", "Zepto", coffees(480)), {}, True)])
    assert plan(api, look_up_traits=0, refresh=True)["groups"][0]["items"][0]["name"] == "Bru Instant Coffee"


# ---------- by voice ----------

def say(client, action, person=None, text="something") -> dict:
    client.provider.command = {"actions": [act(**action)], "language": "en"}
    headers = {"X-Sara-Person": person} if person else {}
    response = client.post("/voice/text", json={"text": text}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_rules_qualities_and_styles_by_voice(api):
    api.post("/people", json={"name": "Raj Sharma"})
    # an allergy is asked about first
    body = say(api, {"kind": "set_diet", "name": "peanuts", "strict": True, "person": "me"}, person="Raj")
    assert body["pending"] is True and body["reply"] == "Note that you are allergic to peanuts? Say yes or no."
    body = api.post("/voice/text", json={"text": "yes"}, headers={"X-Sara-Person": "Raj"}).json()
    assert body["reply"] == ("Noted: you are allergic to peanuts. I'll only pick things I can confirm "
                             "are safe.")
    assert [r["text"] for r in api.get("/preferences/rules").json()] == ["Raj: allergic to peanuts"]

    body = say(api, {"kind": "want_quality", "name": "low sugar", "category": "snacks", "liking": 1,
                     "person": "me"}, person="Raj")
    assert body["pending"] is False and body["reply"] == "Noted: you look for low sugar in snacks."
    body = say(api, {"kind": "set_budget", "style": "cheapest", "category": "household & cleaning"})
    assert body["reply"] == "Noted: the cheapest household & cleaning from now on."
    assert [(s["category"], s["style"]) for s in api.get("/preferences/styles").json()] == [
        ("household & cleaning", "cheapest")]
    api.post("/voice/undo")
    assert api.get("/preferences/styles").json() == []

    body = say(api, {"kind": "ask_prefs", "person": "Raj", "liking": -1}, text="what does Raj avoid?")
    assert body["reply"] == "Raj: allergic to peanuts."

    # forgetting asks first, and undo brings it back
    body = say(api, {"kind": "forget_pref", "name": "peanuts", "person": "me"}, person="Raj")
    assert body["pending"] is True
    body = api.post("/voice/text", json={"text": "yes"}, headers={"X-Sara-Person": "Raj"}).json()
    assert body["reply"] == "Forgot what I knew about peanuts."
    assert api.get("/preferences/rules").json() == []
    api.post("/voice/undo")
    assert [r["text"] for r in api.get("/preferences/rules").json()] == ["Raj: allergic to peanuts"]
