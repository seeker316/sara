"""Whose things are: "juice for me" on a shared product asks whether it should be just theirs,
the shopping list keeps whose an entry is, and people can be renamed and deleted."""

import pytest
from helpers import FakeSource, ScriptedProvider, act, use_fakes, full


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


def answer(client, word: str) -> dict:
    response = client.post("/voice/text", json={"text": word})
    assert response.status_code == 200, response.text
    return response.json()


def person(client, name) -> int:
    return client.post("/people", json={"name": full(name)}).json()["id"]


def juice(client) -> int:
    response = client.post("/products", json={"name": "Juice", "base_unit": "pcs"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def stock(client, product_id) -> dict:
    """The product's line in /inventory, or (nothing in stock) remaining 0 and whether it is personal."""
    line = next((i for i in client.get("/inventory").json() if i["product_id"] == product_id), None)
    if line is None:
        line = {"remaining": 0, "owners": [], "personal": client.get(f"/products/{product_id}").json()["personal"]}
    return line


def lots(client, product_id) -> list[dict]:
    return client.get("/inventory/lots", params={"product_id": product_id}).json()


# ---------- "for me" on stock ----------

def test_shared_product_for_me_asks_and_yes_makes_it_mine(client, fake_ai):
    prateek = person(client, "Prateek")
    person(client, "Raj")
    product_id = juice(client)
    body = ask(client, fake_ai, act("add_stock", "juice", product_id=product_id, amount=1, unit="pcs",
                                    person="me"), person="Prateek")
    assert body["pending"]
    assert body["reply"] == ("Juice is shared by everyone. Should it be just yours? "
                             "Say yes to keep it as yours, or no to share it.")
    assert body["yes_means"] == "keep Juice as yours"
    assert body["no_means"] == "add Juice to the shared stock"
    assert stock(client, product_id)["remaining"] == 0  # nothing yet
    done = answer(client, "haan")
    assert done["reply"] == "Added 1 pcs of Juice for Prateek. Juice is personal now."
    item = stock(client, product_id)
    assert item["personal"] is True
    assert [(o["owner_id"], o["remaining"]) for o in item["owners"]] == [(prateek, 1)]
    # undo puts it back as it was: shared, no stock
    assert client.post("/voice/undo").status_code == 200
    item = stock(client, product_id)
    assert item["personal"] is False and item["remaining"] == 0


def test_no_adds_it_to_the_shared_stock_and_cancel_drops_it(client, fake_ai):
    person(client, "Prateek")
    product_id = juice(client)
    action = act("add_stock", "juice", product_id=product_id, amount=2, unit="pcs", person="me")
    ask(client, fake_ai, action, person="Prateek")
    done = answer(client, "nahi")
    assert done["reply"] == "Added 2 pcs of Juice to the shared stock."
    item = stock(client, product_id)
    assert item["personal"] is False and item["remaining"] == 2
    assert all(lot["owner_id"] is None for lot in lots(client, product_id))
    ask(client, fake_ai, action, person="Prateek")
    assert answer(client, "cancel")["reply"] == "Cancelled, nothing changed."
    assert stock(client, product_id)["remaining"] == 2


def test_buttons_for_an_either_or_question(client, fake_ai):
    person(client, "Prateek")
    raj = person(client, "Raj")
    product_id = juice(client)
    body = ask(client, fake_ai, act("add_stock", "juice", product_id=product_id, amount=1, person="Raj"),
               person="Prateek")
    assert "Should it be just Raj's?" in body["reply"] and body["yes_means"] == "keep Juice as Raj's"
    command = body["command_id"]
    dropped = client.post(f"/voice/{command}/cancel", params={"drop": True})
    assert dropped.json()["reply"] == "Cancelled, nothing changed."
    body = ask(client, fake_ai, act("add_stock", "juice", product_id=product_id, amount=1, person="Raj"),
               person="Prateek")
    shared = client.post(f"/voice/{body['command_id']}/cancel")  # ✗ = no: shared
    assert shared.json()["reply"] == "Added 1 pcs of Juice to the shared stock."
    body = ask(client, fake_ai, act("add_stock", "juice", product_id=product_id, amount=1, person="Raj"),
               person="Prateek")
    mine = client.post(f"/voice/{body['command_id']}/confirm")
    assert mine.json()["reply"] == "Added 1 pcs of Juice for Raj. Juice is personal now."
    assert {lot["owner_id"] for lot in lots(client, product_id)} == {None, raj}


def test_new_product_for_raj_and_other_changes_in_the_same_command(client, fake_ai):
    person(client, "Prateek")
    raj = person(client, "Raj")
    client.post("/products", json={"name": "Milk", "base_unit": "ml", "package_size": "1 l"})
    body = ask(client, fake_ai, act("add_stock", "face wash", amount=1, unit="pcs", person="Raj"),
               act("add_stock", "milk", amount=2, unit="l"), person="Prateek")
    assert body["reply"] == ("Face wash is new. Should it be just Raj's, or shared by everyone? "
                             "I'll also add 2 L of Milk. Say yes to keep it as Raj's, or no to share it.")
    done = answer(client, "yes")
    assert done["reply"] == ("Added 1 pcs of Face wash for Raj (new product). Face wash is personal now. "
                             "Added 2 L of Milk.")
    wash = next(i for i in client.get("/inventory").json() if i["name"] == "Face wash")
    assert wash["personal"] and wash["owners"][0]["owner_id"] == raj


def test_no_question_when_personal_already_or_said(client, fake_ai):
    prateek = person(client, "Prateek")
    person(client, "Raj")
    soap = client.post("/products", json={"name": "Soap", "base_unit": "pcs", "personal": True}).json()["id"]
    body = ask(client, fake_ai, act("add_stock", "soap", product_id=soap, amount=1, person="me"),
               person="Prateek")
    assert "Should it be" not in body["reply"]
    reply = answer(client, "yes")["reply"] if body["pending"] else body["reply"]
    assert reply == "Added 1 pcs of Soap for Prateek."
    product_id = juice(client)
    body = ask(client, fake_ai, act("add_stock", "juice", product_id=product_id, amount=1, person="me",
                                    personal=True), text="a juice, just mine", person="Prateek")
    reply = answer(client, "yes")["reply"] if body["pending"] else body["reply"]
    assert reply == "Added 1 pcs of Juice for Prateek. Juice is personal now."
    assert stock(client, product_id)["owners"][0]["owner_id"] == prateek


# ---------- the shopping list ----------

def test_list_keeps_whose_it_is(client, fake_ai):
    prateek = person(client, "Prateek")
    raj = person(client, "Raj")
    product_id = juice(client)
    body = ask(client, fake_ai, act("list_add", "juice", product_id=product_id, person="me"), person="Prateek")
    reply = answer(client, "yes")["reply"] if body["pending"] else body["reply"]
    assert reply == "Added Juice (for Prateek) to the shopping list."
    entry = client.get("/shopping").json()[0]
    assert (entry["for_id"], entry["for_name"], entry["label"]) == (prateek, "Prateek Kumar", "Juice (for Prateek)")
    # a shared product is on the list once, whoever it is for
    body = ask(client, fake_ai, act("list_add", "juice", product_id=product_id, person="Raj"), person="Prateek")
    assert body["reply"] == "Juice (for Prateek) is already on the shopping list."
    # the list read out says whose
    body = ask(client, fake_ai, act("ask_list"))
    assert body["reply"] == "Shopping list: Juice (for Prateek)."
    # a personal product: once per person; buying Raj's ticks off only Raj's entry
    soap = client.post("/products", json={"name": "Soap", "base_unit": "pcs", "personal": True}).json()["id"]
    for who in ("Prateek", "Raj"):
        assert client.post("/shopping", json={"product_id": soap, "for_id": prateek if who == "Prateek" else raj}
                           ).status_code == 201
    assert client.post("/shopping", json={"product_id": soap, "for_id": raj}).status_code == 200  # already there
    assert client.post("/inventory/lots", json={"product_id": soap, "amount": 1, "unit": "pcs",
                                                "owner_id": raj}).status_code == 201
    labels = [e["label"] for e in client.get("/shopping").json()]
    assert labels == ["Juice (for Prateek)", "Soap (for Prateek)"]
    assert [e["label"] for e in client.get("/shopping", params={"for_id": raj}).json()] == []


def test_personal_product_on_the_list_is_the_speakers(client, fake_ai):
    person(client, "Prateek")
    soap = client.post("/products", json={"name": "Soap", "base_unit": "pcs", "personal": True}).json()["id"]
    body = ask(client, fake_ai, act("list_add", "soap", product_id=soap), person="Prateek")
    reply = answer(client, "yes")["reply"] if body["pending"] else body["reply"]
    assert reply == "Added Soap (for Prateek) to the shopping list."


# ---------- renaming and deleting people ----------

def test_rename_person(client, fake_ai):
    raj = person(client, "Raj")
    person(client, "Prateek")
    renamed = client.patch(f"/people/{raj}", json={"name": "  Raj   Kumar "})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Raj Kumar"
    assert client.patch(f"/people/{raj}", json={"name": "prateek kumar"}).status_code == 409
    assert client.patch(f"/people/{raj}", json={"name": "Raj"}).status_code == 422  # both names
    assert client.patch("/people/999", json={"name": "X Y"}).status_code == 404


def test_delete_person(client, fake_ai):
    raj = person(client, "Raj")
    prateek = person(client, "Prateek")
    soap = client.post("/products", json={"name": "Soap", "base_unit": "pcs", "personal": True}).json()["id"]
    client.post("/inventory/lots", json={"product_id": soap, "amount": 2, "unit": "pcs", "owner_id": raj})
    client.put("/routines", json={"product_id": soap, "person_id": raj, "amount": 1, "unit": "pcs",
                                  "every_days": 30})
    client.post("/shopping", json={"product_id": soap, "for_id": raj, "person_id": raj})
    client.post("/preferences", json={"person_id": raj, "product_id": soap, "liking": -1})
    client.post("/preferences", json={"brand": "Dove", "liking": 1})  # everyone's: stays
    assert client.delete(f"/people/{raj}", params={"give_to": raj}).status_code == 422
    gone = client.delete(f"/people/{raj}")
    assert gone.status_code == 200, gone.text
    assert gone.json() == {"deleted": "Raj Sharma", "stock_lots": 1, "given_to": None, "routines_removed": 1,
                           "preferences_removed": 1, "list_entries_for_everyone": 1, "facts_removed": 0,
                           "voice_samples_removed": 0, "remembered": False}  # nothing to remember
    assert [p["text"] for p in client.get("/preferences").json()] == ["Everyone likes Dove"]
    assert [p["id"] for p in client.get("/people").json()] == [prateek]
    assert all(lot["owner_id"] is None for lot in lots(client, soap))
    entry = client.get("/shopping").json()[0]
    assert entry["for_id"] is None and entry["added_by"] is None
    assert client.get("/routines").json() == []
    # handing stock to someone else
    sam = person(client, "Sam")
    client.post("/inventory/lots", json={"product_id": soap, "amount": 1, "unit": "pcs", "owner_id": sam})
    gone = client.delete(f"/people/{sam}", params={"give_to": prateek})
    assert gone.json()["given_to"] == "Prateek Kumar"
    assert prateek in {lot["owner_id"] for lot in lots(client, soap)}
