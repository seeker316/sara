"""Drafts: create from photos, review, confirm into stock and the training archive."""

import json

import pytest
from helpers import FakeSource, ScriptedProvider, ai_item, barcode_photo, use_fakes

from app.barcode.lookup import ProductFacts
from app.config import get_settings
from app.dataset.archive import Archive
from app.dataset.export import main as export_main
from app.db.models import BaseUnit

CHINGS = "8901595862962"


@pytest.fixture
def fake_ai():
    """A scripted model whose answer each test sets; barcodes come from a fake database."""
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource({CHINGS: ProductFacts(name="Schezwan Chutney", brand="Ching's Secret",
                                                               package_size=250, base_unit=BaseUnit.g)})])
    yield provider
    app.dependency_overrides.clear()


def _create(client, *photos):
    files = [("files", (f"p{i}.png", data, "image/png")) for i, data in enumerate(photos or [barcode_photo()])]
    response = client.post("/drafts", files=files, data={"hints": "Blinkit"})
    assert response.status_code == 201, response.text
    return response.json()


HAUL = [
    ai_item("Onion", count=6, count_kind="piece", category="vegetables", estimated_weight=900, weight_unit="g"),
    ai_item("Toned milk", "Amul", count=2, package_size=500, package_unit="ml", category="dairy", price=56),
    ai_item("Mystery box", count=1),
]


def test_create_review_and_confirm(client, fake_ai, toothpaste):
    fake_ai.answer["items"] = HAUL + [ai_item("Toothpaste", "Colgate", count=1)]
    draft = _create(client, barcode_photo(CHINGS))
    assert draft["status"] == "open" and draft["model_id"] == "fake" and draft["ai_used"]
    assert draft["hints"] == "Blinkit" and draft["ai_input_tokens"] == 1000
    names = [i["name"] for i in draft["items"]]
    assert names == ["Onion", "Toned milk", "Mystery box", "Toothpaste", "Schezwan Chutney"]
    toothpaste_line = draft["items"][3]
    assert toothpaste_line["product_id"] == toothpaste["id"] and toothpaste_line["product_name"] == "Toothpaste"
    assert draft["items"][4]["origin"] == "barcode" and draft["items"][4]["barcode"] == CHINGS

    photo = client.get(draft["photos"][0]["url"])
    assert photo.status_code == 200 and photo.headers["content-type"] == "image/png"

    draft_id, items = draft["id"], {i["name"]: i["id"] for i in draft["items"]}
    client.post("/shopping", json={"product_id": toothpaste["id"]})
    client.patch(f"/drafts/{draft_id}/items/{items['Onion']}", json={"count": 7})
    client.delete(f"/drafts/{draft_id}/items/{items['Mystery box']}")
    added = client.post(f"/drafts/{draft_id}/items", json={"name": "Lemon", "count": 4, "count_kind": "piece"})
    assert added.status_code == 201 and added.json()["items"][-1]["origin"] == "user"
    stores = client.get("/stores").json()
    client.patch(f"/drafts/{draft_id}", json={"store_id": stores[0]["id"]})

    confirmed = client.post(f"/drafts/{draft_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["draft"]["status"] == "confirmed"
    lots = {lot["remaining_display"] for lot in body["lots"]}
    assert lots == {"7 pcs", "1 L", "150 g", "250 g", "4 pcs"}
    assert all(lot["store_id"] == stores[0]["id"] for lot in body["lots"])

    products = {p["name"]: p for p in client.get("/products").json()}
    assert products["Onion"]["base_unit"] == "pcs"
    assert products["Toned milk"]["base_unit"] == "ml" and products["Toned milk"]["package_size"] == 500
    assert products["Schezwan Chutney"]["barcode"] == CHINGS
    assert "Mystery box" not in products
    assert client.get("/shopping").json() == []  # buying the toothpaste ticked it off

    archive = Archive(get_settings().dataset_dir)
    assert archive.stats() == {"samples": 1, "photos": 1, "labels": 5}
    [sample] = list(archive.samples())
    assert {label["name"] for label in sample["labels"]} == {"Onion", "Toned milk", "Toothpaste",
                                                             "Schezwan Chutney", "Lemon"}
    milk = next(label for label in sample["labels"] if label["name"] == "Toned milk")
    assert milk["quantity"] == 1000 and milk["base_unit"] == "ml" and milk["price"] == 56
    assert (archive.folder / sample["images"][0]).is_file()

    assert client.post(f"/drafts/{draft_id}/confirm").status_code == 409
    assert client.patch(f"/drafts/{draft_id}/items/{items['Onion']}", json={"count": 1}).status_code == 409


def test_a_personal_item_goes_to_its_owner_or_whoever_shopped(client, fake_ai):
    prateek = client.post("/people", json={"name": "Prateek Kumar"}).json()["id"]
    raj = client.post("/people", json={"name": "Raj Sharma"}).json()["id"]
    soap = client.post("/products", json={"name": "Soap", "base_unit": "pcs", "personal": True}).json()["id"]
    razor = client.post("/products", json={"name": "Razor", "base_unit": "pcs", "personal": True}).json()["id"]
    client.post("/shopping", json={"product_id": razor, "for_id": raj})
    fake_ai.answer["items"] = [ai_item("Soap", count=1), ai_item("Razor", count=1),
                               ai_item("Onion", count=3, count_kind="piece")]
    draft = _create(client)
    items = {i["name"]: i for i in draft["items"]}
    client.patch(f"/drafts/{draft['id']}/items/{items['Soap']['id']}", json={"product_id": soap})
    linked = client.patch(f"/drafts/{draft['id']}/items/{items['Razor']['id']}",
                          json={"product_id": razor, "owner_id": raj}).json()
    marked = {i["name"]: i for i in linked["items"]}
    assert marked["Razor"]["personal"] and marked["Razor"]["owner_id"] == raj
    assert marked["Soap"]["personal"] and marked["Soap"]["owner_id"] is None
    assert not marked["Onion"]["personal"]
    assert client.patch(f"/drafts/{draft['id']}/items/{items['Soap']['id']}",
                        json={"owner_id": 999}).status_code == 404
    client.patch(f"/drafts/{draft['id']}", json={"person_id": prateek})  # Prateek shopped

    lots = client.post(f"/drafts/{draft['id']}/confirm").json()["lots"]
    owners = {lot["product_id"]: lot["owner_id"] for lot in lots}
    onion = next(p["id"] for p in client.get("/products").json() if p["name"] == "Onion")
    assert owners == {soap: prateek, razor: raj, onion: None}
    assert client.get("/shopping").json() == []  # Raj's razor is ticked off his list


def test_confirm_refuses_items_without_quantity_and_changes_nothing(client, fake_ai):
    fake_ai.answer["items"] = [HAUL[1], ai_item("Rice", count_kind=None, count=None)]
    draft = _create(client)
    response = client.post(f"/drafts/{draft['id']}/confirm")
    assert response.status_code == 422 and "'Rice' needs an amount" in response.json()["detail"]
    assert client.get("/inventory").json() == [] and client.get("/products").json() == []
    assert client.get(f"/drafts/{draft['id']}").json()["status"] == "open"

    rice = draft["items"][1]["id"]
    client.patch(f"/drafts/{draft['id']}/items/{rice}", json={"estimated_weight": 5, "weight_unit": "kg"})
    assert client.post(f"/drafts/{draft['id']}/confirm").status_code == 200
    stock = {line["name"]: line["remaining_display"] for line in client.get("/inventory").json()}
    assert stock == {"Toned milk": "1 L", "Rice": "5 kg"}


def test_edit_checks_and_empty_confirm(client, fake_ai):
    fake_ai.answer["items"] = [HAUL[0]]
    draft = _create(client)
    item = draft["items"][0]["id"]
    assert client.patch(f"/drafts/{draft['id']}/items/{item}", json={"product_id": 99}).status_code == 404
    assert client.patch(f"/drafts/{draft['id']}/items/{item}", json={"barcode": "123"}).status_code == 422
    assert client.patch(f"/drafts/{draft['id']}/items/{item}", json={"count_kind": "box"}).status_code == 422
    assert client.patch(f"/drafts/{draft['id']}/items/999", json={"count": 1}).status_code == 404
    client.delete(f"/drafts/{draft['id']}/items/{item}")
    response = client.post(f"/drafts/{draft['id']}/confirm")
    assert response.status_code == 422 and "every item was removed" in response.json()["detail"]


def test_discard_deletes_unshared_photos(client, fake_ai):
    fake_ai.answer["items"] = [HAUL[0]]
    shared, own = barcode_photo(), barcode_photo(CHINGS)
    keep = _create(client, shared)
    drop = _create(client, shared, own)
    data_dir = get_settings().data_dir
    files = sorted((data_dir / "uploads").iterdir())
    assert len(files) == 2  # the shared photo is stored once

    discarded = client.post(f"/drafts/{drop['id']}/discard")
    assert discarded.status_code == 200 and discarded.json()["status"] == "discarded"
    assert len(list((data_dir / "uploads").iterdir())) == 1
    assert client.get(keep["photos"][0]["url"]).status_code == 200
    assert client.get(drop["photos"][1]["url"]).status_code == 404
    assert [d["id"] for d in client.get("/drafts").json()] == [keep["id"]]
    assert len(client.get("/drafts", params={"status": "discarded"}).json()) == 1


def test_single_known_barcode_draft_and_export(client, fake_ai, tmp_path):
    response = client.post("/drafts", data={"single_item": "true"},
                           files={"files": ("c.png", barcode_photo(CHINGS), "image/png")})
    draft = response.json()
    assert response.status_code == 201 and not draft["ai_used"] and fake_ai.prompts == []
    assert client.post(f"/drafts/{draft['id']}/confirm").status_code == 200

    out = tmp_path / "dataset.jsonl"
    assert export_main([str(out)]) == 0
    [line] = out.read_text().splitlines()
    sample = json.loads(line)
    assert sample["image_kind"] == "single_item" and sample["labels"][0]["barcode"] == CHINGS
