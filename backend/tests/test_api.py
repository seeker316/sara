from app.config import get_settings


def test_health_and_data_folders(client):
    assert client.get("/health").json()["status"] == "ok"
    settings = get_settings()
    assert settings.sara_db_path.exists()
    assert (settings.dataset_dir / "images").is_dir()
    assert (settings.dataset_dir / "receipts").is_dir()


def test_default_stores_seeded_once(client):
    names = {s["name"] for s in client.get("/stores").json()}
    assert {"Zepto", "Blinkit", "Swiggy Instamart", "Supermarket", "Local shop"} <= names
    assert client.post("/stores", json={"name": "Zepto"}).status_code == 409


def test_people(client):
    assert client.post("/people", json={"name": "Prateek Kumar"}).status_code == 201
    assert client.post("/people", json={"name": "Prateek Kumar"}).status_code == 409
    assert [(p["name"], p["first_name"], p["last_name"]) for p in client.get("/people").json()] == [
        ("Prateek Kumar", "Prateek", "Kumar")]
    # both names are needed, so two Prateeks aren't mixed up; separate fields work too
    one = client.post("/people", json={"name": "Prateek"})
    assert one.status_code == 422 and "first and last name" in one.text
    assert client.post("/people", json={"first_name": "prateek", "last_name": "kumar"}).status_code == 409
    assert client.post("/people", json={"first_name": "Prateek", "last_name": "Verma"}).json()["name"] == "Prateek Verma"


def test_product_create_search_and_barcode(client, toothpaste):
    assert toothpaste["package_size"] == 150
    assert toothpaste["package_size_display"] == "150 g"
    assert toothpaste["aliases"] == ["colgate strong teeth 150g"]

    assert client.get("/products/by-barcode/8901314010506").json()["id"] == toothpaste["id"]
    assert client.get("/products/by-barcode/000").status_code == 404
    # search by name, brand and alias
    for q in ("tooth", "colgate", "strong teeth"):
        assert [p["id"] for p in client.get("/products", params={"q": q}).json()] == [toothpaste["id"]]
    # duplicate barcode refused
    dup = client.post("/products", json={"name": "Other", "base_unit": "g", "barcode": "8901314010506"})
    assert dup.status_code == 409


def test_package_size_must_match_unit(client):
    response = client.post("/products", json={"name": "Milk", "base_unit": "ml", "package_size": "500 g"})
    assert response.status_code == 422


def test_stock_lifecycle(client, toothpaste):
    person = client.post("/people", json={"name": "Prateek Kumar"}).json()
    blinkit = next(s for s in client.get("/stores").json() if s["name"] == "Blinkit")

    lot = client.post("/inventory/lots", json={
        "product_id": toothpaste["id"], "amount": 150, "unit": "g",
        "store_id": blinkit["id"], "person_id": person["id"],
    })
    assert lot.status_code == 201, lot.text
    lot = lot.json()
    assert lot["remaining"] == 150 and lot["opened_at"] is None

    lot = client.post(f"/inventory/lots/{lot['id']}/use", json={"amount": 10, "unit": "g"}).json()
    assert lot["remaining"] == 140 and lot["opened_at"] is not None

    lot = client.post(f"/inventory/lots/{lot['id']}/remaining", json={"fraction": 0.5}).json()
    assert lot["remaining"] == 75 and lot["remaining_display"] == "75 g"

    inventory = client.get("/inventory").json()
    assert inventory[0]["name"] == "Toothpaste" and inventory[0]["remaining"] == 75

    lot = client.post(f"/inventory/lots/{lot['id']}/finish", json={}).json()
    assert lot["remaining"] == 0 and lot["finished_at"] is not None
    assert client.get("/inventory").json() == []
    # can't use something already finished
    assert client.post(f"/inventory/lots/{lot['id']}/use", json={"amount": 1, "unit": "g"}).status_code == 422


def test_wrong_unit_and_bad_correction(client, toothpaste):
    bad = client.post("/inventory/lots", json={"product_id": toothpaste["id"], "amount": 1, "unit": "L"})
    assert bad.status_code == 422
    lot = client.post("/inventory/lots", json={"product_id": toothpaste["id"], "amount": 150, "unit": "g"}).json()
    both = client.post(f"/inventory/lots/{lot['id']}/remaining", json={"fraction": 0.5, "amount": 10, "unit": "g"})
    assert both.status_code == 422


def test_purchase_time_without_timezone_is_accepted(client, toothpaste):
    lot = client.post("/inventory/lots", json={
        "product_id": toothpaste["id"], "amount": 150, "unit": "g",
        "purchased_at": "2026-12-20T18:30:00",
    })
    assert lot.status_code == 201, lot.text


def test_unknown_references(client, toothpaste):
    assert client.post("/inventory/lots", json={"product_id": 999, "amount": 1, "unit": "g"}).status_code == 404
    assert client.post("/inventory/lots", json={
        "product_id": toothpaste["id"], "amount": 1, "unit": "g", "store_id": 999,
    }).status_code == 404
