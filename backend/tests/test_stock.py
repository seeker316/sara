"""Expiry dates, using stock by product, the shopping list and the API token."""

from datetime import date, timedelta

from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.session import reset_engine
from helpers import copy_db


def _milk(client, shelf_life_days=5):
    response = client.post("/products", json={"name": "Toned milk", "brand": "Amul", "base_unit": "ml",
                                              "package_size": "500 ml", "shelf_life_days": shelf_life_days})
    assert response.status_code == 201, response.text
    return response.json()


def _buy(client, product_id, amount, unit, **extra):
    response = client.post("/inventory/lots", json={"product_id": product_id, "amount": amount, "unit": unit,
                                                    **extra})
    assert response.status_code == 201, response.text
    return response.json()


def test_expiry_from_shelf_life_or_printed_date(client):
    milk = _milk(client)
    assert milk["shelf_life_days"] == 5
    from_shelf = _buy(client, milk["id"], 500, "ml")
    printed = _buy(client, milk["id"], 1, "l", expires_on="2027-01-02")
    assert from_shelf["expires_on"] == (date.today() + timedelta(days=5)).isoformat()
    assert printed["expires_on"] == "2027-01-02"


def test_use_takes_what_expires_first(client):
    milk = _milk(client, shelf_life_days=None)
    late = _buy(client, milk["id"], 500, "ml", expires_on=(date.today() + timedelta(days=9)).isoformat())
    soon = _buy(client, milk["id"], 500, "ml", expires_on=(date.today() + timedelta(days=2)).isoformat())

    first = client.post(f"/inventory/products/{milk['id']}/use", json={"amount": 700, "unit": "ml"}).json()
    assert first["used"] == 700 and first["short"] == 0
    assert [(lot["id"], lot["remaining"]) for lot in first["lots"]] == [(soon["id"], 0), (late["id"], 300)]
    assert first["lots"][0]["finished_at"] is not None

    second = client.post(f"/inventory/products/{milk['id']}/use", json={"amount": 0.5, "unit": "l"}).json()
    assert second["used"] == 300 and second["short"] == 200

    empty = client.post(f"/inventory/products/{milk['id']}/use", json={"amount": 1, "unit": "ml"})
    assert empty.status_code == 422 and "No Toned milk in stock" in empty.json()["detail"]
    wrong_unit = client.post(f"/inventory/products/{milk['id']}/use", json={"amount": 1, "unit": "g"})
    assert wrong_unit.status_code == 422


def test_expiring_list_and_inventory_summary(client):
    milk = _milk(client, shelf_life_days=None)
    _buy(client, milk["id"], 500, "ml", expires_on=(date.today() - timedelta(days=1)).isoformat())
    _buy(client, milk["id"], 500, "ml", expires_on=(date.today() + timedelta(days=3)).isoformat())
    _buy(client, milk["id"], 500, "ml", expires_on=(date.today() + timedelta(days=30)).isoformat())

    expiring = client.get("/inventory/expiring", params={"days": 5}).json()
    assert [e["days_left"] for e in expiring] == [-1, 3]
    assert expiring[0]["name"] == "Toned milk" and expiring[0]["remaining_display"] == "500 ml"

    [line] = client.get("/inventory").json()
    assert line["remaining"] == 1500 and line["next_expiry"] == (date.today() - timedelta(days=1)).isoformat()
    assert line["on_shopping_list"] is False


def test_shopping_list(client, toothpaste):
    added = client.post("/shopping", json={"product_id": toothpaste["id"], "quantity_note": "2 packs"})
    again = client.post("/shopping", json={"product_id": toothpaste["id"]})
    free = client.post("/shopping", json={"name": "  birthday   candles "})
    assert added.status_code == 201 and added.json()["name"] == "Colgate Toothpaste"
    assert again.status_code == 200 and again.json()["id"] == added.json()["id"]
    assert free.json()["name"] == "birthday candles" and free.json()["product_id"] is None
    assert client.post("/shopping", json={}).status_code == 422
    assert client.post("/shopping", json={"product_id": 999}).status_code == 404

    assert [e["name"] for e in client.get("/shopping").json()] == ["birthday candles", "Colgate Toothpaste"]
    done = client.post(f"/shopping/{free.json()['id']}/done")
    assert done.json()["done_at"] is not None
    assert len(client.get("/shopping").json()) == 1
    assert len(client.get("/shopping", params={"include_done": True}).json()) == 2
    assert client.delete(f"/shopping/{free.json()['id']}").status_code == 204
    assert client.post("/shopping/999/done").status_code == 404


def test_buying_ticks_off_the_shopping_list(client, toothpaste):
    entry = client.post("/shopping", json={"product_id": toothpaste["id"]}).json()
    _buy(client, toothpaste["id"], 150, "g")
    _buy(client, toothpaste["id"], 150, "g")  # a second lot doesn't fail on the already-done entry
    assert client.get("/shopping").json() == []
    history = client.get("/shopping", params={"include_done": True}).json()
    assert history[0]["id"] == entry["id"] and history[0]["done_at"] is not None
    [line] = client.get("/inventory").json()
    assert line["on_shopping_list"] is False


def test_token_protects_everything_but_health(tmp_path, monkeypatch, template_db):
    monkeypatch.setenv("SARA_DATA_DIR", str(tmp_path / "data"))
    copy_db(template_db, tmp_path / "data")
    monkeypatch.setenv("SARA_API_TOKEN", "s3cret")
    get_settings.cache_clear()
    reset_engine()
    from app.main import app
    try:
        with TestClient(app) as client:
            assert client.get("/health").status_code == 200
            assert client.get("/inventory").status_code == 401
            assert client.get("/inventory", headers={"X-Sara-Token": "wrong"}).status_code == 401
            assert client.get("/inventory", headers={"X-Sara-Token": "s3cret"}).status_code == 200
            assert client.get("/shopping", headers={"X-Sara-Token": "s3cret"}).status_code == 200
    finally:
        reset_engine()
        get_settings.cache_clear()
