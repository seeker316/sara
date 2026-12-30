"""Run-out prediction: routines, the rate learned from stock, personal products per person,
alerts, and setting it all by voice."""

from datetime import timedelta

import pytest
from helpers import FakeSource, ScriptedProvider, act, use_fakes, full
from sqlmodel import Session

from app.db.models import BaseUnit, StockLot, utcnow
from app.db.session import get_engine
from app.predict.service import blend, days_text, learned_rate, rate_text


@pytest.fixture
def fake_ai():
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def ask(client, fake_ai, *actions, text="something", person=None) -> dict:
    fake_ai.command = {"actions": list(actions)}
    headers = {"X-Sara-Person": person} if person else {}
    response = client.post("/voice/text", json={"text": text}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def say(client, fake_ai, *actions, text="something", person=None) -> str:
    """A command, confirmed with "yes" if SARA asks. Returns SARA's last reply."""
    body = ask(client, fake_ai, *actions, text=text, person=person)
    if body["pending"]:
        return client.post("/voice/text", json={"text": "yes"}).json()["reply"]
    return body["reply"]


def product(client, name, base_unit, **fields) -> int:
    response = client.post("/products", json={"name": name, "base_unit": base_unit, **fields})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def person(client, name) -> int:
    return client.post("/people", json={"name": full(name)}).json()["id"]


def lot(product_id, quantity, remaining, bought_days_ago, counted_days_ago, owner_id=None, finished=False):
    """Stock with a history: bought some days ago, `remaining` counted some days ago."""
    now = utcnow()
    with Session(get_engine()) as session:
        row = StockLot(product_id=product_id, quantity=quantity, remaining=remaining, owner_id=owner_id,
                       purchased_at=now - timedelta(days=bought_days_ago),
                       remaining_at=now - timedelta(days=counted_days_ago),
                       finished_at=now - timedelta(days=counted_days_ago) if finished else None)
        session.add(row)
        session.commit()


def predictions(client, **params) -> list[dict]:
    response = client.get("/predictions", params=params)
    assert response.status_code == 200, response.text
    return response.json()


# ---------- the arithmetic ----------

def test_learned_rate_and_blend():
    now = utcnow()
    first = StockLot(product_id=1, quantity=1000, remaining=0, purchased_at=now - timedelta(days=10),
                     remaining_at=now - timedelta(days=5))
    second = StockLot(product_id=1, quantity=1000, remaining=500, purchased_at=now - timedelta(days=6),
                      remaining_at=now)  # bought while the first was in use
    rate, samples = learned_rate([first, second])
    assert rate == pytest.approx(150) and samples == 2  # 1.5 kg over 10 days
    fresh = StockLot(product_id=1, quantity=1000, remaining=900, purchased_at=now - timedelta(hours=2),
                     remaining_at=now)
    assert learned_rate([fresh]) == (None, 1)  # under a day: too soon to tell
    assert blend(None, None, 0) is None and blend(100, None, 0) == 100 and blend(None, 50, 1) == 50
    assert blend(100, 40, 2) == pytest.approx(70)  # two packs: half learned, half routine
    assert days_text(0.4) == "less than a day" and days_text(1.2) == "about 1 day"
    assert days_text(12.4) == "about 12 days" and days_text(30) == "about 4 weeks"
    assert rate_text(1000, BaseUnit.ml) == "1 L a day" and rate_text(10, BaseUnit.g) == "10 g a day"
    assert rate_text(0.5, BaseUnit.g) == "3.5 g a week"
    assert rate_text(1 / 21, BaseUnit.pcs) == "1 pcs every 3 weeks" and rate_text(0.25, BaseUnit.pcs) == \
        "1 pcs every 4 days"


# ---------- forecasts and routines ----------

def test_forecast_blends_routine_with_history(client):
    milk = product(client, "Milk", "ml", lead_days=2)
    lot(milk, 3000, 2000, bought_days_ago=3, counted_days_ago=1)  # 1 L used in 2 days
    [line] = predictions(client)
    assert line["learned_per_day"] == pytest.approx(500, rel=1e-3) and line["routine_per_day"] is None
    assert line["estimated"] == pytest.approx(1500, rel=1e-3)  # a day of use since it was counted
    assert line["days_left"] == pytest.approx(3, abs=0.1) and line["status"] == "ok"

    routine = client.put("/routines", json={"product_id": milk, "amount": 1, "unit": "l", "note": "2 cups"})
    assert routine.status_code == 200, routine.text
    assert routine.json()["per_day_display"] == "1 L a day" and routine.json()["person"] is None
    [line] = predictions(client)
    assert line["per_day"] == pytest.approx(1000 * 2 / 3 + 500 / 3, rel=1e-3)  # one pack: 1/3 learned
    assert line["days_left"] == pytest.approx(1.4, abs=0.1) and line["message"] == "Milk: about 1 day left"
    assert line["status"] == "low" and line["lead_days"] == 2
    # setting it again replaces it
    client.put("/routines", json={"product_id": milk, "amount": 3.5, "unit": "l", "every_days": 7})
    [saved] = client.get("/routines").json()
    assert saved["per_day"] == pytest.approx(500) and saved["note"] is None

    assert client.delete(f"/routines/{saved['id']}").status_code == 204
    assert client.get("/routines").json() == []


def test_out_and_unknown(client):
    rice = product(client, "Rice", "g")
    lot(rice, 5000, 0, bought_days_ago=40, counted_days_ago=10, finished=True)  # ran out 10 days ago
    sugar = product(client, "Sugar", "g")
    client.post("/inventory/lots", json={"product_id": sugar, "amount": 1, "unit": "kg"})  # no history yet
    old = product(client, "Old jam", "g")
    lot(old, 500, 0, bought_days_ago=200, counted_days_ago=100, finished=True)  # long gone: not shown
    lines = {line["name"]: line for line in predictions(client)}
    assert set(lines) == {"Rice", "Sugar"}
    assert lines["Rice"]["status"] == "out" and not lines["Rice"]["in_stock"]
    assert lines["Rice"]["learned_per_day"] == pytest.approx(5000 / 30, rel=1e-3)
    assert lines["Sugar"]["status"] == "unknown" and lines["Sugar"]["days_left"] is None
    assert lines["Sugar"]["message"] == "Sugar: not enough history to tell"
    assert [a["name"] for a in client.get("/alerts").json()] == ["Rice"]
    assert predictions(client, status="unknown")[0]["name"] == "Sugar"


def test_personal_products_per_owner(client):
    me, raj = person(client, "Prateek"), person(client, "Raj")
    soap = product(client, "Soap", "pcs", brand="Dove", personal=True)
    milk = product(client, "Milk", "ml")
    assert client.post("/inventory/lots", json={"product_id": soap, "amount": 1, "unit": "pcs",
                                                "owner_id": me, "person_id": raj}).json()["owner_id"] == me
    client.post("/inventory/lots", json={"product_id": soap, "amount": 2, "unit": "pcs", "owner_id": raj})
    refused = client.post("/inventory/lots", json={"product_id": milk, "amount": 1, "unit": "l", "owner_id": me})
    assert refused.status_code == 422 and "shared" in refused.json()["detail"]
    lot(milk, 2000, 1000, bought_days_ago=2, counted_days_ago=0)

    [line] = [i for i in client.get("/inventory").json() if i["name"] == "Soap"]
    assert line["personal"] and line["remaining"] == 3
    assert [(o["owner"], o["remaining"]) for o in line["owners"]] == [("Prateek Kumar", 1), ("Raj Sharma", 2)]

    client.put("/routines", json={"product_id": soap, "person_id": raj, "amount": 1, "unit": "pack",
                                  "every_days": 21})
    client.put("/routines", json={"product_id": soap, "person_id": me, "amount": 1, "unit": "pcs", "every_days": 3})
    soaps = {line["owner"]: line for line in predictions(client) if line["name"] == "Soap"}
    assert soaps["Raj"]["days_left"] == pytest.approx(42, abs=0.1) and soaps["Raj"]["status"] == "ok"
    assert soaps["Prateek"]["status"] == "low" and soaps["Prateek"]["message"] == \
        "Prateek's Dove Soap: about 3 days left"

    alerts = client.get("/alerts").json()
    assert [(a["name"], a["owner"]) for a in alerts] == [("Milk", None), ("Soap", "Prateek")]
    assert alerts[1]["where_to_buy"].startswith("No recent prices")
    # Raj sees shared things and their own soap only
    assert [a["name"] for a in client.get("/alerts", params={"person_id": raj}).json()] == ["Milk"]
    assert {(p["name"], p["owner"]) for p in predictions(client, person_id=raj)} == {("Milk", None), ("Soap", "Raj")}
    assert client.get("/alerts", params={"person_id": 99}).status_code == 404

    used = client.post(f"/inventory/products/{soap}/use", json={"amount": 1, "unit": "pcs", "owner_id": raj})
    assert used.status_code == 200 and used.json()["used"] == 1
    owners = [i for i in client.get("/inventory").json() if i["name"] == "Soap"][0]["owners"]
    assert [(o["owner"], o["remaining"]) for o in owners] == [("Prateek Kumar", 1), ("Raj Sharma", 1)]

    updated = client.patch(f"/products/{soap}", json={"personal": None, "lead_days": 5}).json()
    assert updated["personal"] and updated["lead_days"] == 5


# ---------- by voice ----------

def test_people_and_personal_products_by_voice(client, fake_ai):
    assert say(client, fake_ai, act("add_person", person="Prateek")) == "What's Prateek's last name?"
    assert client.get("/people").json() == []  # not added without it
    assert say(client, fake_ai, act("add_person", person="Prateek Kumar")) == "Added Prateek Kumar to the household."
    assert say(client, fake_ai, act("add_person", person="raj sharma")) == "Added Raj Sharma to the household."
    assert say(client, fake_ai, act("add_person", person="Raj Sharma")) == "Raj Sharma is already in the household."
    say(client, fake_ai, act("add_stock", "soap", brand="Dove", amount=1, unit="pcs"))  # shared for now

    body = ask(client, fake_ai, act("set_personal", "soap", personal=True, person="me"), person="Raj")
    assert body["reply"] == ("Make Dove Soap personal (each person has their own) and give the 1 pcs of Dove Soap "
                             "in stock to Raj? Say yes or no.")
    assert client.post("/voice/text", json={"text": "yes"}).json()["reply"] == \
        "Dove Soap is personal now. The 1 pcs in stock is Raj's."

    # buying it: whose is it? (who bought it doesn't decide)
    asked = ask(client, fake_ai, act("add_stock", "soap", amount=2, unit="pcs"), text="bought 2 soaps",
                person="Raj")
    assert asked["reply"] == "Whose Dove Soap is it? Prateek or Raj?" and not asked["pending"]
    fake_ai.prompts.clear()
    reply = say(client, fake_ai, act("add_stock", "soap", amount=2, unit="pcs", person="Prateek"), text="Prateek's")
    assert reply == "Added 2 pcs of Dove Soap for Prateek."
    assert 'Just before, someone said "bought 2 soaps" and SARA asked back: "Whose Dove Soap is it?' in \
        fake_ai.prompts[0]
    assert "People in the household: Prateek Kumar, Raj Sharma" in fake_ai.prompts[0]
    assert "(personal: Raj Sharma 1 pcs)" in fake_ai.prompts[0]

    # using it: the speaker's own, when they have some
    assert say(client, fake_ai, act("use", "soap", amount=1, unit="pcs"), person="Prateek") == \
        "Used 1 pcs of Prateek's Dove Soap; 1 pcs left."
    # nobody known to be speaking and both have some: ask
    assert ask(client, fake_ai, act("finished", "soap"))["reply"] == "Whose Dove Soap is it? Prateek or Raj?"
    assert say(client, fake_ai, act("finished", "soap", person="raj")) == \
        "Marked Raj's Dove Soap as finished. Added it to the shopping list."
    [entry] = client.get("/shopping").json()
    assert (entry["for_name"], entry["label"]) == ("Raj Sharma", "Dove Soap (for Raj)")
    assert ask(client, fake_ai, act("use", "soap", amount=1, unit="pcs", person="Amit"))["reply"] == \
        'I don\'t know Amit yet. Say "add Amit" first.'
    assert ask(client, fake_ai, act("use", "soap", amount=1, unit="pcs", person="me"))["reply"] == \
        "Who is speaking? Say the name, for example \"Raj's soap\"."

    # how fast, by voice
    reply = say(client, fake_ai, act("set_routine", "soap", amount=1, unit="pack", period_days=21, person="me"),
                person="Prateek")
    assert reply == "Noted: Prateek uses 1 pcs of Dove Soap every 3 weeks."
    assert ask(client, fake_ai, act("ask_stock", "soap"))["reply"] == \
        "Dove Soap: Prateek 1 pcs (enough for about 3 weeks)."
    history = client.get("/voice/history").json()
    assert history[1]["text"] == "something" and history[1]["status"] == "done"

    # undo, one change at a time
    assert ask(client, fake_ai, act("undo"))["reply"].startswith("Undone: Noted: Prateek uses")
    assert client.get("/routines").json() == []


def test_routines_warnings_and_low_by_voice(client, fake_ai):
    say(client, fake_ai, act("add_stock", "milk", amount=2, unit="l"))
    say(client, fake_ai, act("add_stock", "rice", amount=5, unit="kg"))
    assert ask(client, fake_ai, act("ask_low"))["reply"] == "Nothing is running low."

    body = ask(client, fake_ai, act("set_routine", "milk", amount=1, unit="l", period_days=1,
                                    note="2 people, a glass each"))
    assert body["reply"] == ("Note that the household uses 1 L of Milk a day (2 people, a glass each)? "
                             "Say yes or no.")
    client.post("/voice/text", json={"text": "haan"})
    reply = ask(client, fake_ai, act("ask_stock", "milk"))["reply"]
    assert reply == "2 L of Milk left, enough for about 2 days."
    assert ask(client, fake_ai, act("ask_low"))["reply"] == "Running low: Milk (about 2 days)."
    assert [a["name"] for a in client.get("/alerts").json()] == ["Milk"]

    assert say(client, fake_ai, act("set_warning", "rice", period_days=10)) == "I'll warn 10 days before Rice runs out."
    say(client, fake_ai, act("set_routine", "rice", amount=5, unit="kg", period_days=30))
    rice = [p for p in predictions(client) if p["name"] == "Rice"][0]
    assert rice["lead_days"] == 10 and rice["status"] == "ok" and rice["days_left"] == pytest.approx(30, abs=0.1)
    assert ask(client, fake_ai, act("set_routine", "ghee", amount=1, unit="kg", period_days=30))["reply"] == \
        "I don't know ghee yet. Tell me when you buy some."

    # undo puts the warning and the routine back
    assert ask(client, fake_ai, act("undo"))["reply"].startswith("Undone: Noted: the household uses 5 kg of Rice")
    assert ask(client, fake_ai, act("undo"))["reply"] == "Undone: I'll warn 10 days before Rice runs out."
    rice = [p for p in predictions(client) if p["name"] == "Rice"][0]
    assert rice["lead_days"] == 3 and rice["routine_per_day"] is None


def test_undo_person_and_unknown_speaker(client, fake_ai):
    say(client, fake_ai, act("add_person", person="Raj Sharma"))
    assert ask(client, fake_ai, act("undo"))["reply"] == "Undone: Added Raj Sharma to the household."
    assert client.get("/people").json() == []
    response = client.post("/voice/text", json={"text": "hi"}, headers={"X-Sara-Person": "Nobody"})
    assert response.status_code == 404
    raj = person(client, "Raj")
    fake_ai.command = {"actions": [act("ask_list")]}
    by_id = client.post("/voice/text", params={"person": str(raj)}, json={"text": "list"})
    assert by_id.status_code == 200
    fake_ai.prompts.clear()
    client.post("/voice/text", json={"text": "list"}, headers={"X-Sara-Person": "raj"})
    assert "Who is speaking: Raj" in fake_ai.prompts[0]


def test_split_request_is_merged(client, fake_ai):
    raj = person(client, "Raj")
    person(client, "Prateek")
    say(client, fake_ai, act("add_stock", "soap", amount=1, unit="pcs"))
    say(client, fake_ai, act("add_stock", "soap", amount=1, unit="pcs"))
    body = ask(client, fake_ai, act("set_personal", "soap", personal=True),
               act("set_personal", "soap", personal=True, person="Raj"), act("ask_list"), act("ask_list"))
    assert body["reply"] == ("The shopping list is empty. Make Soap personal (each person has their own) and give "
                             "the 2 pcs of Soap in stock to Raj? Say yes or no.")
    client.post("/voice/text", json={"text": "yes"})
    assert say(client, fake_ai, act("finished", "soap"), person="Raj") == \
        "Marked Raj's current Soap as finished; 1 pcs still in stock."
    assert [o["owner_id"] for o in client.get("/inventory").json()[0]["owners"]] == [raj]


# ---------- "finished": one piece or pack, and a check when it's too soon ----------

def test_finished_takes_one_piece_or_pack(client, fake_ai, toothpaste):
    say(client, fake_ai, act("add_stock", "soap", amount=3, unit="pcs"))
    assert say(client, fake_ai, act("finished", "soap")) == "Marked one Soap as finished; 2 pcs still in stock."
    say(client, fake_ai, act("add_stock", "toothpaste", product_id=toothpaste["id"], amount=2, unit="pack"))
    assert say(client, fake_ai, act("finished", "toothpaste", product_id=toothpaste["id"])) == \
        "Marked one Colgate Toothpaste as finished; 150 g still in stock."
    assert say(client, fake_ai, act("finished", "toothpaste", product_id=toothpaste["id"])) == \
        "Marked Colgate Toothpaste as finished. Added it to the shopping list."
    assert ask(client, fake_ai, act("undo"))["reply"].startswith("Undone: Marked Colgate Toothpaste")
    assert ask(client, fake_ai, act("undo"))["reply"].startswith("Undone: Marked one Colgate Toothpaste")
    stock = {line["name"]: line["remaining"] for line in client.get("/inventory").json()}
    assert stock == {"Soap": 2, "Toothpaste": 300}


def test_finishing_too_soon_is_checked(client, fake_ai, monkeypatch):
    from app.config import get_settings
    raj = person(client, "Raj")
    soap = product(client, "Soap", "pcs", brand="Dove", personal=True)
    client.put("/routines", json={"product_id": soap, "person_id": raj, "amount": 1, "unit": "pcs",
                                  "every_days": 28})
    lot(soap, 2, 2, bought_days_ago=10, counted_days_ago=10, owner_id=raj)

    body = ask(client, fake_ai, act("finished", "soap", person="Raj"))
    assert body["pending"] and body["reply"] == (
        "Just checking: one Dove Soap usually lasts Raj about 4 weeks, but this one was bought 10 days ago. "
        "Mark Raj's current Dove Soap as finished (1 pcs stays in stock)? Say yes or no.")
    assert client.post("/voice/text", json={"text": "haan"}).json()["reply"] == \
        "Marked Raj's current Dove Soap as finished; 1 pcs still in stock."

    # the next one, straight after: checked against when the last one ran out; "no" keeps it
    body = ask(client, fake_ai, act("left", "soap", person="Raj", fraction=0))
    # (the confirmed early one taught the rate: 4 weeks blended with 10 days)
    assert body["reply"] == ("Just checking: one Dove Soap usually lasts Raj about 18 days, but the last one ran "
                             "out today. Mark Raj's Dove Soap as finished and put it on the shopping list? "
                             "Say yes or no.")
    assert client.post("/voice/text", json={"text": "nahi"}).json()["reply"] == "Cancelled, nothing changed."
    assert [o["remaining"] for o in client.get("/inventory").json()[0]["owners"]] == [1]

    # with confirming off, ordinary changes go straight through but this still asks
    monkeypatch.setenv("SARA_VOICE_CONFIRM", "false")
    get_settings.cache_clear()
    assert not ask(client, fake_ai, act("add_stock", "milk", amount=2, unit="l"))["pending"]
    assert ask(client, fake_ai, act("finished", "soap", person="Raj"))["pending"]

    # no check when one usually lasts only a day or two
    client.put("/routines", json={"product_id": 2, "amount": 1, "unit": "l"})
    body = ask(client, fake_ai, act("finished", "milk"))
    assert not body["pending"] and body["reply"].startswith("Marked Milk as finished.")


def test_running_out_on_time_needs_no_yes(client, fake_ai):
    raj = person(client, "Raj")
    soap = product(client, "Soap", "pcs", brand="Dove", personal=True)
    lot(soap, 2, 2, bought_days_ago=27, counted_days_ago=27, owner_id=raj)
    # no usual rate yet: the ordinary yes/no (it may have been misheard)
    assert ask(client, fake_ai, act("finished", "soap", person="Raj"))["pending"]
    client.post("/voice/text", json={"text": "no"})

    client.put("/routines", json={"product_id": soap, "person_id": raj, "amount": 1, "unit": "pcs",
                                  "every_days": 30})
    body = ask(client, fake_ai, act("finished", "soap", person="Raj"))  # 27 days for a 30-day soap
    assert not body["pending"] and body["status"] == "done"
    assert body["reply"] == "Marked Raj's current Dove Soap as finished; 1 pcs still in stock."
    # mixed with something else in the same sentence: that still asks
    body = ask(client, fake_ai, act("finished", "soap", person="Raj"), act("list_add", "bread"))
    assert body["pending"]
