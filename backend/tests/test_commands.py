"""Voice commands: what was said turned into changes to stock and the shopping list, and undo."""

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


def say(client, fake_ai, *actions, text="something"):
    """Type a command; the scripted model 'understands' it as the given actions. Returns the reply."""
    fake_ai.command = {"actions": list(actions)}
    response = client.post("/voice/text", json={"text": text})
    assert response.status_code == 200, response.text
    return response.json()["reply"]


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
    assert say(client, fake_ai, act("unclear")) == "Sorry, I can't do that yet."
    assert say(client, fake_ai) == "Sorry, I can't do that yet."
    assert stock(client) == {}
    # nothing changed, so there is nothing to undo
    assert client.post("/voice/undo").json()["reply"] == "There's nothing to undo."


def test_shopping_list_by_voice(client, fake_ai, toothpaste):
    assert say(client, fake_ai, act("list_add", "bread", note="brown")) == "Added Bread to the shopping list."
    assert say(client, fake_ai, act("list_add", "bread")) == "Bread is already on the shopping list."
    assert say(client, fake_ai, act("list_add", "toothpaste", product_id=toothpaste["id"])) == \
        "Added Colgate Toothpaste to the shopping list."
    assert say(client, fake_ai, act("ask_list")) == "Shopping list: Bread (brown), Colgate Toothpaste."
    assert say(client, fake_ai, act("list_remove", "bread")) == "Took Bread off the shopping list."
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
    assert "Bread" in prompt and "{" not in prompt.split("JSON Schema:")[0]  # no placeholder left unfilled
    text = build_command_prompt("doodh khatam", "the milk is finished",
                                {"stock": "-", "products": "-", "shopping": "-"}, today=date(2026, 12, 27))
    assert "Sunday 27 December 2026" in text and 'In English: "the milk is finished"' in text
