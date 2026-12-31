"""Cooking from what's at home (app.meals): ideas from the stock, a dish checked against it (and
what's missing put on the list after a yes), recipes, "we made rajma" taking what it used out of
the stock, the meal plan, and the dinner line in the morning summary. The cook model is scripted;
what's at home is always worked out by the code."""

from datetime import date, timedelta

import pytest
from helpers import FakeSource, ScriptedProvider, act, dish, full, use_fakes

from app.ai.base import ProviderError
from test_reminders import NINE_AM, clock, tell  # noqa: F401


@pytest.fixture
def ai(client, monkeypatch):
    from app.config import get_settings
    from app.main import app
    monkeypatch.setenv("SARA_LOOKUPS", "false")  # no weather in the morning summary
    get_settings.cache_clear()
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def product(client, name, unit, brand=None, **extra) -> int:
    response = client.post("/products", json={"name": name, "brand": brand, "base_unit": unit, **extra})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def stock(client, product_id, amount, unit, **extra) -> None:
    response = client.post("/inventory/lots", json={"product_id": product_id, "amount": amount, "unit": unit, **extra})
    assert response.status_code == 201, response.text


def left(client, product_id) -> float:
    return sum(lot["remaining"] for lot in client.get("/inventory/lots").json()
               if lot["product_id"] == product_id and lot["finished_at"] is None)


@pytest.fixture
def kitchen(client):
    """Rajma 500 g, 6 onions, 4 tomatoes, 100 g of paneer, 1 L of Amul milk, and soap (not food)."""
    ids = {"rajma": product(client, "Rajma", "g"), "onion": product(client, "Onion", "pcs"),
           "tomato": product(client, "Tomato", "pcs"), "paneer": product(client, "Paneer", "g"),
           "milk": product(client, "Milk", "ml", brand="Amul"),
           "soap": product(client, "Soap", "pcs", category="personal care")}
    for name, amount, unit in (("rajma", 500, "g"), ("onion", 6, "pcs"), ("tomato", 4, "pcs"), ("paneer", 100, "g"),
                               ("milk", 1, "l"), ("soap", 2, "pcs")):
        stock(client, ids[name], amount, unit)
    return ids


def rajma(ids, kg=False):
    return dish("Rajma Chawal", ("rajma", ids["rajma"], 0.25 if kg else 250, "kg" if kg else "g"),
                ("onions", ids["onion"], 2, "pcs"), ("tomatoes", ids["tomato"], 2, "pcs"), ("water", None, 600, "ml"),
                minutes=40)  # water never counts as missing


def paneer_masala(ids):
    return dish("Paneer Butter Masala", ("paneer", ids["paneer"], 200, "g"), ("tomatoes", ids["tomato"], 3, "pcs"),
                ("cream", None, 100, "ml", False, "milk", "less rich"), ("kasuri methi", None, 3, "g", False),
                minutes=35, steps=["Fry the onions.", "Add the tomatoes and cook.", "Add the paneer."])


def test_ideas_come_from_what_is_at_home(client, ai, kitchen, clock):
    ai.meal = {"dishes": [paneer_masala(kitchen), rajma(kitchen, kg=True)]}
    body = tell(client, ai, "what can I make for dinner?", act("meal_ideas", category="dinner"))
    assert body["reply"] == ("For dinner you could make Rajma Chawal (about 40 minutes). You've got everything for "
                             "Rajma Chawal. Or Paneer Butter Masala.")  # the one that can be made fully first
    assert body["details"].splitlines() == [
        "Rajma Chawal (40 min): you've got everything.",
        "Paneer Butter Masala (35 min): use Amul Milk for cream; can do without kasuri methi; not enough paneer."]
    assert not body["pending"]
    prompt = ai.meal_prompts[-1]
    assert f"{kitchen['rajma']}: Rajma, 500 g left" in prompt and "Soap" not in prompt  # food only
    assert "Suggest 3 different dishes for dinner" in prompt and "Who eats: everyone at home (1 person)" in prompt


def test_a_dish_with_things_missing_can_still_be_made_and_they_go_on_the_list(client, ai, kitchen, clock):
    ai.meal = {"dishes": [paneer_masala(kitchen)]}
    body = tell(client, ai, "I want to make paneer butter masala", act("meal_check", "paneer butter masala"))
    assert body["reply"] == (
        "You've got the tomato. You can still make Paneer Butter Masala, though it won't be quite the same. No "
        "cream, but Amul Milk will do (less rich). It works without kasuri methi. You've only got 100 g of paneer; "
        "it needs 200 g. Add Kasuri methi and Paneer (200 g) to the shopping list? Say yes or no.")
    assert body["pending"] and client.get("/shopping").json() == []
    done = tell(client, ai, "yes")
    assert done["reply"] == "Added Kasuri methi and Paneer (200 g) to the shopping list."
    assert sorted(e["name"] for e in client.get("/shopping").json()) == ["Kasuri methi", "Paneer"]
    assert len(ai.meal_prompts) == 1  # the yes didn't ask the cook again
    again = tell(client, ai, "paneer butter masala banana hai", act("meal_check", "Paneer Butter Masala"))
    assert "is already on the shopping list" in again["reply"] and len(ai.meal_prompts) == 1  # the kept recipe


def test_no_adds_nothing_and_everything_there_asks_nothing(client, ai, kitchen, clock):
    ai.meal = {"dishes": [paneer_masala(kitchen)]}
    tell(client, ai, "I want to make paneer butter masala", act("meal_check", "paneer butter masala"))
    assert tell(client, ai, "no")["reply"] == "Cancelled, nothing changed."
    assert client.get("/shopping").json() == []
    ai.meal = {"dishes": [rajma(kitchen)]}
    body = tell(client, ai, "rajma banana hai", act("meal_check", "rajma"))
    assert body["reply"] == "You've got everything for Rajma Chawal." and not body["pending"]
    assert tell(client, ai, "rajma chawal?", act("meal_check", "rajma"))["reply"] == body["reply"]
    assert len(ai.meal_prompts) == 2  # "rajma" is kept as said


def test_only_enough_counts_and_units_are_converted(client, ai, kitchen, clock):
    from app import meals
    from app.db.session import get_engine
    from sqlmodel import Session
    big = dish("Rajma for a party", ("rajma", kitchen["rajma"], 1, "kg"), ("milk", kitchen["milk"], 0.5, "l"),
               ("onion", kitchen["onion"], 1, "dozen"))
    with Session(get_engine()) as session:
        found = meals.check(session, meals.Dish.model_validate(big), meals.pantry(session, None), 2)
    assert [n.name for n in found.have] == ["Amul Milk"]  # 500 ml of 1 L
    assert [(n.name, n.need, n.left) for n in found.short] == [("Rajma", 1000, 500), ("Onion", 12, 6)]
    assert found.can == "make_do" and [n.name for n in found.to_buy()] == ["Rajma", "Onion"]


def test_someone_elses_own_food_isnt_cooked_with(client, ai, clock):
    from app import meals
    from app.db.session import get_engine
    from sqlmodel import Session
    raj = client.post("/people", json={"name": full("Raj")}).json()
    priya = client.post("/people", json={"name": full("Priya")}).json()
    juice = product(client, "Juice", "ml", personal=True)
    stock(client, juice, 1, "l", owner_id=raj["id"])
    with Session(get_engine()) as session:
        assert juice in meals.pantry(session, raj["id"]) and juice not in meals.pantry(session, priya["id"])
        assert juice not in meals.pantry(session, None)


def test_a_diet_rule_keeps_a_dish_out(client, ai, kitchen, clock):
    raj = client.post("/people", json={"name": full("Raj")}).json()
    client.post("/preferences/rules", json={"person_id": raj["id"], "rule": "vegetarian"})
    egg = dish("Egg Curry", ("eggs", None, 4, "pcs"), ("onions", kitchen["onion"], 2, "pcs"))
    ai.meal = {"dishes": [egg, rajma(kitchen)]}
    body = tell(client, ai, "aaj kya banau?", act("meal_ideas"))
    assert "Egg Curry" not in body["reply"] + body["details"] and "Rajma Chawal" in body["reply"]
    assert "Raj: vegetarian." in ai.meal_prompts[-1]
    ai.meal = {"dishes": [egg]}
    body = tell(client, ai, "I want egg curry", act("meal_check", "egg curry"))
    assert body["reply"] == "Egg Curry doesn't fit: vegetarian (Raj): Egg Curry." and not body["pending"]


def test_a_failing_cook_is_said_plainly(client, ai, kitchen, clock):
    ai.meal = ProviderError("down")
    body = tell(client, ai, "what can I cook?", act("meal_ideas"))
    assert body["reply"] == "My kitchen brain isn't working just now. Ask me again in a bit?"


def test_the_recipe_goes_on_the_screen(client, ai, kitchen, clock):
    ai.meal = {"dishes": [paneer_masala(kitchen)]}
    body = tell(client, ai, "how do I make it?", act("recipe", "paneer butter masala"))
    assert body["reply"].startswith("Here's Paneer Butter Masala for 1, about 35 minutes.")
    assert "First, fry the onions. The rest is on the screen." in body["reply"]
    lines = body["details"].splitlines()
    assert lines[0] == "Paneer Butter Masala, for 1, about 35 min:"
    assert "- paneer 200 g (only some)" in lines and "- cream 100 ml (use Amul Milk)" in lines
    assert "- kasuri methi 3 g (optional)" in lines and lines[-1] == "3. Add the paneer."
    assert "the steps, short and in order" in ai.meal_prompts[-1]
    tell(client, ai, "recipe batao", act("recipe", "Paneer Butter Masala"))
    assert len(ai.meal_prompts) == 1  # the steps are kept too


def test_what_was_cooked_comes_out_of_the_stock(client, ai, kitchen, clock):
    ai.meal = {"dishes": [rajma(kitchen)]}
    body = tell(client, ai, "we made rajma chawal", act("cooked", "rajma chawal"))
    assert body["reply"] == "Use 250 g of Rajma, 2 pcs of Onion and 2 pcs of Tomato? Say yes or no."
    assert left(client, kitchen["rajma"]) == 500
    done = tell(client, ai, "yes")
    assert done["reply"] == "Used 250 g of Rajma, 2 pcs of Onion and 2 pcs of Tomato."  # said once
    assert (left(client, kitchen["rajma"]), left(client, kitchen["onion"]), left(client, kitchen["tomato"])) == (250, 4, 2)
    assert client.post("/voice/undo").status_code == 200
    assert left(client, kitchen["rajma"]) == 500


def week(ids):
    spinach = ("spinach", None, 250, "g")
    return {"dishes": [
        dict(rajma(ids), day="2026-12-31", meal="dinner"),
        dish("Rajma Masala", ("rajma", ids["rajma"], 300, "g"), day="2027-01-01", meal="dinner"),
        dish("Palak Paneer", spinach, ("paneer", ids["paneer"], 200, "g"), day="2027-01-02", meal="dinner"),
    ]}


def test_a_meal_plan_and_its_shopping(client, ai, kitchen, clock):
    ai.meal = week(kitchen)
    body = tell(client, ai, "plan dinners for the next 3 days", act("plan_meals", category="dinner", period_days=3))
    assert body["reply"].startswith("Here's the plan: today Rajma Chawal, tomorrow Rajma Masala and Sat Palak Paneer.")
    assert body["reply"].endswith("to the shopping list? Say yes or no.")
    assert "Plan dinner for 3 days, Thursday 31 December to Saturday 02 January" in ai.meal_prompts[-1]
    plan = client.get("/meals/plan?days=3").json()
    assert [(p["day"], p["dish"]) for p in plan] == [("2026-12-31", "Rajma Chawal"), ("2027-01-01", "Rajma Masala"),
                                                     ("2027-01-02", "Palak Paneer")]  # saved without the yes
    tell(client, ai, "yes")
    listed = {e["name"]: e["quantity_note"] for e in client.get("/shopping").json()}
    assert listed == {"Rajma": "50 g, for today's Rajma Chawal and tomorrow's Rajma Masala",  # 550 of 500 g
                      "Spinach": "250 g, for Sat's Palak Paneer", "Paneer": "100 g, for Sat's Palak Paneer"}


def test_asking_about_and_changing_the_plan(client, ai, kitchen, clock):
    ai.meal = week(kitchen)
    tell(client, ai, "plan 3 dinners", act("plan_meals", period_days=3))
    tell(client, ai, "no")
    body = tell(client, ai, "what's for dinner tonight?", act("ask_meal_plan", when="2026-12-31", category="dinner"))
    assert body["reply"] == "Today's dinner is Rajma Chawal. You've got everything for Rajma Chawal."
    body = tell(client, ai, "skip saturday", act("change_meal", when="2027-01-02", enabled=False))
    assert body["reply"] == "Okay, Sat's dinner is off the plan."
    ai.meal = {"dishes": [rajma(kitchen)]}
    body = tell(client, ai, "make friday's dinner rajma chawal", act("change_meal", "rajma chawal", when="2027-01-01"))
    assert body["reply"] == "Tomorrow's dinner is now Rajma Chawal. You've got everything for Rajma Chawal."
    body = tell(client, ai, "is hafte kya banega?", act("ask_meal_plan", period_days=7))
    assert body["reply"] == "Planned: today's dinner is Rajma Chawal and tomorrow's dinner is Rajma Chawal."
    assert len(ai.meal_prompts) == 1  # one plan; "rajma chawal" was kept from it


def test_cooking_a_planned_meal_marks_it(client, ai, kitchen, clock):
    ai.meal = week(kitchen)
    tell(client, ai, "plan 3 dinners", act("plan_meals", period_days=3))
    tell(client, ai, "no")
    tell(client, ai, "we made rajma chawal", act("cooked", "rajma chawal"))
    tell(client, ai, "yes")
    [today] = client.get("/meals/plan?days=1").json()
    assert today["status"] == "cooked" and today["check"] is None
    client.post("/voice/undo")
    assert client.get("/meals/plan?days=1").json()[0]["status"] == "planned"


def test_the_morning_summary_says_the_planned_dinner(client, ai, kitchen, clock):
    ai.meal = week(kitchen)
    tell(client, ai, "plan 3 dinners", act("plan_meals", period_days=3))
    tell(client, ai, "no")
    body = tell(client, ai, "what's my day?", act("my_day"))
    assert "Meals today: dinner: Rajma Chawal (everything's there)." in body["details"]


def test_food_about_to_expire_brings_a_dinner_idea_once_a_day(client, ai, kitchen, clock):
    spinach = product(client, "Spinach", "g")
    stock(client, spinach, 250, "g", expires_on=(NINE_AM.date() + timedelta(days=1)).isoformat())
    ai.meal = {"dishes": [dish("Palak Paneer", ("spinach", spinach, 250, "g"), ("paneer", kitchen["paneer"], 100, "g"))]}
    body = tell(client, ai, "what's my day?", act("my_day"))
    assert "Dinner idea: Palak Paneer, to use up the spinach." in body["details"]
    assert "uses the spinach before it goes off" in ai.meal_prompts[-1]
    tell(client, ai, "what's my day?", act("my_day"))
    assert len(ai.meal_prompts) == 1


def test_no_dinner_idea_when_the_cook_fails(client, ai, kitchen, clock):
    spinach = product(client, "Spinach", "g")
    stock(client, spinach, 250, "g", expires_on=(NINE_AM.date() + timedelta(days=1)).isoformat())
    ai.meal = ProviderError("down")
    body = tell(client, ai, "what's my day?", act("my_day"))
    assert "Dinner idea" not in body["details"] and "Expiring: Spinach (tomorrow)." in body["details"]


def test_several_list_adds_are_asked_about_at_once(client, ai, clock):
    body = tell(client, ai, "we need onions and tomatoes", act("list_add", "onions"), act("list_add", "tomatoes"))
    assert body["reply"] == "Add Onions and Tomatoes to the shopping list? Say yes or no."
    assert tell(client, ai, "yes")["reply"] == "Added Onions and Tomatoes to the shopping list."


# ---------- the screen's routes ----------

def test_ideas_check_and_recipe_routes(client, ai, kitchen, clock):
    ai.meal = {"dishes": [paneer_masala(kitchen), rajma(kitchen)]}
    ideas = client.get("/meals/ideas?meal=dinner&servings=2").json()
    assert ideas["meal"] == "dinner" and [d["name"] for d in ideas["dishes"]] == ["Rajma Chawal", "Paneer Butter Masala"]
    paneer = ideas["dishes"][1]
    assert paneer["can"] == "make_do" and paneer["servings"] == 2
    assert paneer["missing"] == [{"name": "cream", "amount": "100 ml", "must": False, "instead": "Amul Milk",
                                  "note": "less rich"},
                                 {"name": "kasuri methi", "amount": "3 g", "must": False, "instead": None, "note": None}]
    assert paneer["short"] == [{"name": "Paneer", "have": "100 g", "need": "200 g"}]
    checked = client.post("/meals/check", json={"dish": "Rajma Chawal", "servings": 2}).json()
    assert checked["can"] == "yes" and len(ai.meal_prompts) == 1  # kept from the ideas
    ai.meal = {"dishes": [paneer_masala(kitchen)]}
    recipe = client.get("/meals/recipe?dish=Paneer Butter Masala&servings=2").json()
    assert recipe["steps"][0] == "Fry the onions." and "paneer 200 g" in recipe["ingredients"]


def test_cooked_route_shows_then_takes_out(client, ai, kitchen, clock):
    ai.meal = {"dishes": [rajma(kitchen)]}
    preview = client.post("/meals/cooked", json={"dish": "rajma chawal"}).json()
    assert preview["done"] is False and preview["reply"] == ("Rajma Chawal uses 250 g of Rajma, 2 pcs of Onion and "
                                                             "2 pcs of Tomato.")
    assert left(client, kitchen["rajma"]) == 500
    done = client.post("/meals/cooked", json={"dish": "rajma chawal", "confirm": True}).json()
    assert done["done"] and left(client, kitchen["rajma"]) == 250 and done["command_id"]


def test_plan_routes(client, ai, kitchen, clock):
    ai.meal = week(kitchen)
    made = client.post("/meals/plan", json={"days": 3, "meals": ["dinner"]})
    assert made.status_code == 201, made.text
    body = made.json()
    assert [m["dish"] for m in body["meals"]] == ["Rajma Chawal", "Rajma Masala", "Palak Paneer"]
    assert {b["name"] for b in body["to_buy"]} == {"Rajma", "spinach", "Paneer"}
    first = body["meals"][0]
    changed = client.patch(f"/meals/plan/{first['id']}", json={"status": "skipped"}).json()
    assert changed["status"] == "skipped" and changed["check"] is None
    assert [m["dish"] for m in client.get("/meals/plan?days=3").json()] == ["Rajma Masala", "Palak Paneer"]
    assert client.delete(f"/meals/plan/{body['meals'][1]['id']}").status_code == 204
    added = client.post("/meals/plan/shopping", json={"days": 3}).json()
    assert added["reply"] == "Added Paneer (100 g, for Sat's Palak Paneer) and Spinach (250 g, for Sat's Palak Paneer) " \
                             "to the shopping list."
    assert client.post("/meals/plan", json={"days": 3, "meals": ["dinner"]}).status_code == 201  # replaces it
    assert len(client.get("/meals/plan?days=3").json()) == 3


def test_restore_defaults_and_deleting_someone_clear_meals(client, ai, kitchen, clock):
    from app.db.models import MealPlan, Recipe
    from app.db.session import get_engine
    from sqlmodel import Session, select
    raj = client.post("/people", json={"name": full("Raj")}).json()
    ai.meal = week(kitchen)
    tell(client, ai, "plan my dinners", act("plan_meals", period_days=3, person="Raj"))
    tell(client, ai, "no")
    with Session(get_engine()) as session:
        assert {r.person_id for r in session.exec(select(MealPlan)).all()} == {raj["id"]}
    assert client.delete(f"/people/{raj['id']}").status_code == 200
    with Session(get_engine()) as session:
        assert session.exec(select(MealPlan)).all() == [] and session.exec(select(Recipe)).all() != []
    from app.reset.clear import CLEARED
    assert {"recipe", "mealplan"} <= set(CLEARED)


def test_the_meal_plan_waits_for_no_date_mixup(client, ai, kitchen, clock):
    """The model's days are off (yesterday, twice the same day): the plan still fills each day once."""
    answer = week(kitchen)
    answer["dishes"][1]["day"] = "2026-12-31"  # the same day as the first
    answer["dishes"][2]["day"] = "2026-12-30"  # before the plan starts
    ai.meal = answer
    client.post("/meals/plan", json={"days": 3, "meals": ["dinner"]})
    days = [p["day"] for p in client.get("/meals/plan?days=3").json()]
    assert days == [date(2026, 12, 31).isoformat(), date(2027, 1, 1).isoformat(), date(2027, 1, 2).isoformat()]
