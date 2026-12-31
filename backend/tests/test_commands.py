"""Voice commands: what was said turned into changes to stock and the shopping list, confirming
them first, and undo."""

from datetime import date

import pytest
from helpers import FakeSource, ScriptedProvider, act, use_fakes

from app.commands.understand import build_command_prompt


@pytest.fixture
def fake_ai():
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def ask(client, fake_ai, *actions, text="something") -> dict:
    """Type a command; the scripted model 'understands' it as the given actions."""
    fake_ai.command = {"actions": list(actions)}
    response = client.post("/voice/text", json={"text": text})
    assert response.status_code == 200, response.text
    return response.json()


def say(client, fake_ai, *actions, text="something"):
    """Type a command and say "yes" if SARA asks to confirm. Returns what SARA finally replied."""
    body = ask(client, fake_ai, *actions, text=text)
    if body["pending"]:
        assert body["reply"].endswith("? Say yes or no."), body["reply"]
        confirmed = client.post("/voice/text", json={"text": "yes"}).json()
        assert not confirmed["pending"] and confirmed["command_id"] == body["command_id"]
        return confirmed["reply"]
    return body["reply"]


def stock(client) -> dict[str, float]:
    return {line["name"]: line["remaining"] for line in client.get("/inventory").json()}


def shopping(client) -> list[str]:
    return [entry["name"] for entry in client.get("/shopping").json()]


def test_stock_from_voice(client, fake_ai, toothpaste):
    tp = toothpaste["id"]
    assert say(client, fake_ai, act("add_stock", "toothpaste", product_id=tp, amount=2, unit="pack")) == \
        "Added 300 g of Colgate Toothpaste."
    assert say(client, fake_ai, act("add_stock", "milk", amount=2, unit="l", category="dairy")) == \
        "Added 2 L of Milk (new product)."
    assert stock(client) == {"Toothpaste": 300, "Milk": 2000}

    # found by name when the model gives no id
    assert say(client, fake_ai, act("use", "milk", amount=500, unit="ml")) == "Used 500 ml of Milk; 1.5 L left."
    assert say(client, fake_ai, act("left", "toothpaste", product_id=tp, fraction=0.5)) == \
        "Noted: 150 g of Colgate Toothpaste left."
    assert say(client, fake_ai, act("finished", "milk")) == \
        "Marked Milk as finished. Added it to the shopping list."
    assert stock(client) == {"Toothpaste": 150} and shopping(client) == ["Milk"]
    assert say(client, fake_ai, act("ask_list")) == "Shopping list: Milk."

    # buying it again ticks it off the list
    assert say(client, fake_ai, act("add_stock", "milk", amount=1, unit="l")) == \
        "Added 1 L of Milk. Ticked it off the shopping list."
    assert shopping(client) == []
    assert say(client, fake_ai, act("ask_stock", "milk")) == "1 L of Milk left."
    assert say(client, fake_ai, act("ask_stock")) == "In stock: Milk 1 L, Colgate Toothpaste 150 g."

    # two things in one sentence
    reply = say(client, fake_ai, act("use", "toothpaste", amount=50, unit="g"), act("list_add", "bread"))
    assert reply == "Used 50 g of Colgate Toothpaste; 100 g left. Added Bread to the shopping list."

    history = client.get("/voice/history").json()
    assert history[0]["reply"] == reply and history[0]["source"] == "text" and history[0]["changed"]
    assert history[0]["status"] == "done"
    assert [a["kind"] for a in history[0]["actions"]] == ["use", "list_add"]


def test_undo(client, fake_ai):
    assert client.post("/voice/undo").json()["reply"] == "There's nothing to undo."
    say(client, fake_ai, act("add_stock", "paneer", amount=200, unit="g"))
    assert say(client, fake_ai, act("undo")) == "Undone: Added 200 g of Paneer (new product)."
    assert stock(client) == {} and client.get("/products", params={"q": "paneer"}).json() == []

    # undo steps back one command at a time
    say(client, fake_ai, act("add_stock", "rice", amount=5, unit="kg"))
    say(client, fake_ai, act("use", "rice", amount=1, unit="kg"))
    say(client, fake_ai, act("finished", "rice"))
    assert stock(client) == {} and shopping(client) == ["Rice"]
    assert client.post("/voice/undo").json()["reply"].startswith("Undone: Marked Rice as finished.")
    assert stock(client) == {"Rice": 4000} and shopping(client) == []
    client.post("/voice/undo")
    assert stock(client) == {"Rice": 5000}

    # refused when the stock changed since (here with the touch screen's "-" button)
    say(client, fake_ai, act("add_stock", "eggs", amount=12, unit="pcs"))
    eggs = next(line for line in client.get("/inventory").json() if line["name"] == "Eggs")
    assert client.post(f"/inventory/products/{eggs['product_id']}/use", json={"amount": 2, "unit": "pcs"}).status_code == 200
    assert "can't undo" in client.post("/voice/undo").json()["reply"]
    assert stock(client)["Eggs"] == 10


def test_asks_back_instead_of_guessing(client, fake_ai, toothpaste):
    assert say(client, fake_ai, act("add_stock", "ghee")) == "How much ghee did you buy?"
    assert client.get("/products", params={"q": "ghee"}).json() == []  # nothing half-made
    assert say(client, fake_ai, act("use", "chocolate", amount=1, unit="pcs")) == "I couldn't find chocolate in stock."
    assert say(client, fake_ai, act("add_stock", "toothpaste", product_id=toothpaste["id"], amount=1, unit="l")) == \
        "Colgate Toothpaste is measured in g, not l."
    assert say(client, fake_ai, act("unclear")) == "Sorry, I didn't catch that. Say it again?"
    assert say(client, fake_ai) == "Sorry, I didn't catch that. Say it again?"
    assert stock(client) == {}
    # nothing changed, so there is nothing to undo
    assert client.post("/voice/undo").json()["reply"] == "There's nothing to undo."


def test_shopping_list_by_voice(client, fake_ai, toothpaste):
    assert say(client, fake_ai, act("list_add", "bread", note="brown")) == "Added Bread (brown) to the shopping list."
    assert say(client, fake_ai, act("list_add", "bread")) == "Bread (brown) is already on the shopping list."
    assert say(client, fake_ai, act("list_add", "toothpaste", product_id=toothpaste["id"])) == \
        "Added Colgate Toothpaste to the shopping list."
    assert say(client, fake_ai, act("ask_list")) == "Shopping list: Bread (brown), Colgate Toothpaste."
    assert say(client, fake_ai, act("list_remove", "bread")) == "Took Bread (brown) off the shopping list."
    assert say(client, fake_ai, act("list_remove", "onions")) == "Onions isn't on the shopping list."
    assert shopping(client) == ["Colgate Toothpaste"]


def test_command_prompt_shows_the_household(client, fake_ai, toothpaste):
    say(client, fake_ai, act("add_stock", "toothpaste", product_id=toothpaste["id"], amount=1, unit="pack"))
    say(client, fake_ai, act("list_add", "bread"))
    fake_ai.prompts.clear()
    say(client, fake_ai, act("ask_list"), text="kya kya lena hai")
    [prompt] = fake_ai.prompts
    assert "hands of SARA" in prompt and '"kya kya lena hai"' in prompt
    assert f"{toothpaste['id']}: Colgate Toothpaste, 150 g left" in prompt
    assert "Bread" in prompt and "{" not in prompt.split("in this shape:")[0]  # no placeholder left unfilled
    text = build_command_prompt("doodh khatam", "the milk is finished",
                                {"stock": "-", "products": "-", "shopping": "-", "people": "-"}, today=date(2026, 12, 27))
    assert "Sunday 27 December 2026" in text and 'In English: "the milk is finished"' in text


# ---------- confirming first ----------

def test_changes_wait_for_yes(client, fake_ai, toothpaste):
    body = ask(client, fake_ai, act("add_stock", "milk", amount=2, unit="l"), act("list_add", "bread"),
               act("ask_list"))
    assert body["pending"] and body["status"] == "pending"
    assert body["reply"] == ("The shopping list is empty. Add 2 L of Milk (new product) and add Bread to the "
                             "shopping list? Say yes or no.")
    assert [a["message"] for a in body["actions"] if a["changed"]] == ["add 2 L of Milk (new product)",
                                                                       "add Bread to the shopping list"]
    assert stock(client) == {} and shopping(client) == []  # nothing yet
    assert client.get("/products", params={"q": "milk"}).json() == []

    prompts = len(fake_ai.prompts)
    yes = client.post("/voice/text", json={"text": "Haan, theek hai"}).json()
    assert yes["reply"] == "Added 2 L of Milk (new product). Added Bread to the shopping list."
    assert yes["status"] == "done" and not yes["pending"]
    assert len(fake_ai.prompts) == prompts  # yes/no needs no model
    assert stock(client) == {"Milk": 2000} and shopping(client) == ["Bread"]
    assert client.post("/voice/undo").json()["reply"].startswith("Undone: Added 2 L of Milk")
    assert stock(client) == {} and shopping(client) == []

    # no: nothing changes, and there is nothing to undo
    ask(client, fake_ai, act("add_stock", "toothpaste", product_id=toothpaste["id"], amount=1, unit="pack"))
    no = client.post("/voice/text", json={"text": "nahi"}).json()
    assert no["reply"] == "Cancelled, nothing changed." and no["status"] == "cancelled"
    assert stock(client) == {}
    assert client.post("/voice/undo").json()["reply"] == "There's nothing to undo."
    assert [c["status"] for c in client.get("/voice/history").json()[:2]] == ["cancelled", "done"]


def test_buttons_and_expiry(client, fake_ai, monkeypatch):
    first = ask(client, fake_ai, act("list_add", "eggs"))
    done = client.post(f"/voice/{first['command_id']}/confirm").json()
    assert done == {"command_id": first["command_id"], "status": "done",
                    "reply": "Added Eggs to the shopping list.", "actions": done["actions"],
                    "speech_url": done["speech_url"]}
    again = client.post(f"/voice/{first['command_id']}/confirm")
    assert again.status_code == 409 and again.json()["detail"] == "That was already done."
    assert client.post("/voice/999/confirm").status_code == 404

    second = ask(client, fake_ai, act("list_add", "onions"))
    assert client.post(f"/voice/{second['command_id']}/cancel").json()["reply"] == "Cancelled, nothing changed."
    assert shopping(client) == ["Eggs"]

    # a new request instead of yes/no replaces the waiting one
    third = ask(client, fake_ai, act("list_add", "jam"))
    fourth = ask(client, fake_ai, act("list_add", "butter"))
    assert client.post(f"/voice/{third['command_id']}/confirm").status_code == 409
    assert client.post("/voice/text", json={"text": "yes"}).json()["reply"] == "Added Butter to the shopping list."
    assert shopping(client) == ["Butter", "Eggs"] and fourth["pending"]  # the list is alphabetical

    # too old: dropped
    from app.config import get_settings
    monkeypatch.setenv("SARA_VOICE_CONFIRM_SECONDS", "0")
    get_settings.cache_clear()
    late = ask(client, fake_ai, act("list_add", "salt"))
    expired = client.post(f"/voice/{late['command_id']}/confirm")
    assert expired.status_code == 409 and "waited too long" in expired.json()["detail"]
    assert "salt" not in " ".join(shopping(client)).lower()


def test_longer_answers_go_to_the_model(client, fake_ai):
    ask(client, fake_ai, act("list_add", "tea"))
    fake_ai.prompts.clear()
    fake_ai.command = {"actions": [act("confirm")]}
    body = client.post("/voice/text", json={"text": "haan bhai jaldi se kar do please"}).json()
    assert body["reply"] == "Added Tea to the shopping list."
    [prompt] = fake_ai.prompts
    assert 'SARA just asked: "Add Tea to the shopping list? Say yes or no."' in prompt
    # with nothing waiting, a yes just says so
    fake_ai.command = {"actions": [act("confirm")]}
    assert client.post("/voice/text", json={"text": "yes"}).json()["reply"] == "There's nothing waiting for a yes or no."


def test_confirmation_can_be_turned_off(client, fake_ai, monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("SARA_VOICE_CONFIRM", "false")
    get_settings.cache_clear()
    body = ask(client, fake_ai, act("list_add", "rice"))
    assert not body["pending"] and body["reply"] == "Added Rice to the shopping list."


def test_yes_or_no_words():
    from app.commands.act import yes_or_no
    for text in ["yes", "Haan.", "haan ji", "theek hai", "OK, go ahead", "sahi hai", "yes please", "Yeah, add it"]:
        assert yes_or_no(text) is True, text
    for text in ["no", "Nahi.", "cancel", "mat karo", "no, that's wrong", "rehne do"]:
        assert yes_or_no(text) is False, text
    for text in ["", "add milk", "yes add 2 litres of milk and bread too", "haan aur bread bhi"]:
        assert yes_or_no(text) is None, text


# ---------- sizes of packs and bottles ----------

def test_bottle_sizes(client, fake_ai):
    # bought by the bottle, size unknown: counted in pieces
    assert say(client, fake_ai, act("add_stock", "milk", amount=4, unit="pack")) == "Added 4 pcs of Milk (new product)."
    say(client, fake_ai, act("use", "milk", amount=1, unit="pcs"))
    assert say(client, fake_ai, act("add_stock", "milk", amount=2, unit="l")) == \
        'Milk is counted in pieces. How big is one? Say, for example, "one bottle of Milk is 1 litre".'
    # "one bottle of milk is 1 litre": converted, history included
    assert say(client, fake_ai, act("set_pack", "milk", pack_size=1, pack_unit="l")) == \
        "Noted: one Milk is 1 L. Milk is now measured in ml; 3 L in stock."
    assert stock(client) == {"Milk": 3000}
    assert say(client, fake_ai, act("add_stock", "milk", amount=2, unit="pack")) == "Added 2 L of Milk."
    assert say(client, fake_ai, act("use", "milk", amount=500, unit="ml")) == "Used 500 ml of Milk; 4.5 L left."
    # undo the use, the purchase, then the conversion
    for _ in range(3):
        client.post("/voice/undo")
    assert stock(client) == {"Milk": 3}
    milk = client.get("/products", params={"q": "milk"}).json()[0]
    assert milk["base_unit"] == "pcs" and milk["package_size"] is None

    # a new product with its size said: "1 bottle of water, 2 litres"
    assert say(client, fake_ai, act("add_stock", "water", amount=1, unit="pack", pack_size=2, pack_unit="l")) == \
        "Added 2 L of Water (new product)."
    assert say(client, fake_ai, act("add_stock", "water", amount=3, unit="pack")) == "Added 6 L of Water."
    # an existing product counted in pieces, bought with its size
    assert say(client, fake_ai, act("add_stock", "milk", amount=2, unit="pack", pack_size=500, pack_unit="ml")) == \
        "Added 1 L of Milk."
    assert stock(client)["Milk"] == 2500  # the 3 bottles became 500 ml each


def test_something_unknown_ran_out(client, fake_ai):
    assert say(client, fake_ai, act("finished", "coffee")) == "Coffee isn't in stock. Added it to the shopping list."
    assert say(client, fake_ai, act("finished", "coffee")) == "Coffee isn't in stock. It's on the shopping list."
    assert shopping(client) == ["Coffee"]
