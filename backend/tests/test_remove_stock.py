"""Taking things out of the stock ("remove the milk from the inventory"): not use, not the list."""

from datetime import timedelta

import pytest
from helpers import FakeSource, ScriptedProvider, act, use_fakes
from sqlmodel import Session

from app.db.models import StockLot, utcnow
from app.db.session import get_engine


@pytest.fixture
def fake_ai():
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def say(client, fake_ai, *actions, text="something", person=None) -> str:
    """A command, confirmed with "yes" if SARA asks. Returns SARA's last reply."""
    fake_ai.command = {"actions": list(actions)}
    headers = {"X-Sara-Person": person} if person else {}
    body = client.post("/voice/text", json={"text": text}, headers=headers).json()
    if body["pending"]:
        return client.post("/voice/text", json={"text": "yes"}).json()["reply"]
    return body["reply"]


def remaining(client, name) -> float:
    return next((i["remaining"] for i in client.get("/inventory").json() if i["name"] == name), 0)


def test_remove_all_or_some(client, fake_ai):
    milk = client.post("/products", json={"name": "Milk", "base_unit": "ml", "package_size": "1 l"}).json()["id"]
    eggs = client.post("/products", json={"name": "Eggs", "base_unit": "pcs"}).json()["id"]
    client.post("/inventory/lots", json={"product_id": milk, "amount": 2, "unit": "l"})
    client.post("/inventory/lots", json={"product_id": eggs, "amount": 12, "unit": "pcs"})
    # some: newest stock first
    assert say(client, fake_ai, act("remove_stock", "eggs", product_id=eggs, amount=2, unit="pcs")) == \
        "Removed 2 pcs of Eggs from the stock; 10 pcs left."
    # all of it, and it is not put on the shopping list
    assert say(client, fake_ai, act("remove_stock", "milk", product_id=milk)) == \
        "Removed all 2 L of Milk from the stock; none left."
    assert remaining(client, "Milk") == 0 and client.get("/shopping").json() == []
    # more than there is: all of it
    assert say(client, fake_ai, act("remove_stock", "eggs", product_id=eggs, amount=20, unit="pcs")) == \
        "Removed all 10 pcs of Eggs from the stock; none left."
    assert say(client, fake_ai, act("remove_stock", "milk", product_id=milk)) == "I couldn't find milk in stock."
    # undo puts it back
    assert client.post("/voice/undo").status_code == 200
    assert remaining(client, "Eggs") == 10


def test_removed_stock_is_not_counted_as_use(client, fake_ai):
    rice = client.post("/products", json={"name": "Rice", "base_unit": "g"}).json()["id"]
    now = utcnow()
    with Session(get_engine()) as session:  # 1 kg bought 10 days ago, half used
        session.add(StockLot(product_id=rice, quantity=1000, remaining=500, purchased_at=now - timedelta(days=10),
                             remaining_at=now))
        session.commit()
    before = next(p for p in client.get("/predictions").json() if p["product_id"] == rice)["per_day"]
    client.post("/inventory/lots", json={"product_id": rice, "amount": 5, "unit": "kg"})  # added by mistake
    assert say(client, fake_ai, act("remove_stock", "rice", product_id=rice, amount=5, unit="kg")).startswith(
        "Removed 5 kg of Rice from the stock")
    after = next(p for p in client.get("/predictions").json() if p["product_id"] == rice)
    assert after["per_day"] == pytest.approx(before) and remaining(client, "Rice") == 500


def test_personal_stock_and_the_list_hint(client, fake_ai):
    client.post("/people", json={"name": "Prateek Kumar"})
    raj = client.post("/people", json={"name": "Raj Sharma"}).json()["id"]
    soap = client.post("/products", json={"name": "Soap", "base_unit": "pcs", "personal": True}).json()["id"]
    prateek = client.get("/people").json()[0]["id"]
    for owner in (prateek, raj):
        client.post("/inventory/lots", json={"product_id": soap, "amount": 2, "unit": "pcs", "owner_id": owner})
    assert say(client, fake_ai, act("remove_stock", "soap", product_id=soap, person="Raj"), person="Prateek") == \
        "Removed all 2 pcs of Raj's Soap from the stock; none left."
    owners = next(i for i in client.get("/inventory").json() if i["name"] == "Soap")["owners"]
    assert [(o["owner_id"], o["remaining"]) for o in owners] == [(prateek, 2)]
    # SARA took "remove" to mean the list, but it's only in stock: say how to remove it from there
    assert say(client, fake_ai, act("list_remove", "soap", product_id=soap)) == (
        "Soap isn't on the shopping list. To take it out of the stock, say \"remove soap from the stock\".")
