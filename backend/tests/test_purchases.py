"""Bills through the API: drafts with bills, purchases, spending and where to buy."""

from datetime import datetime, timedelta, timezone

import pytest
from helpers import FakeSource, ScriptedProvider, ai_item, barcode_photo, bill_answer, bill_line, text_pdf, use_fakes

from app.config import get_settings
from app.dataset.archive import Archive


@pytest.fixture
def fake_ai():
    from app.main import app
    provider = ScriptedProvider([])
    use_fakes(app, provider, [FakeSource()])
    yield provider
    app.dependency_overrides.clear()


def _stores(client):
    return {s["name"]: s for s in client.get("/stores").json()}


def _items(draft):
    return {i["name"]: i for i in draft["items"]}


MILK = dict(brand="Amul", category="dairy", quantity=2, package_size=500, package_unit="ml", unit_price=28)


def test_pdf_bill_becomes_purchase_stock_and_memory(client, fake_ai):
    fake_ai.bill = bill_answer(
        [bill_line("AMUL TAAZA 500ML", "Toned milk", 56, **MILK),
         bill_line("ONION", "Onion", 45, category="vegetables", quantity=1, unit="kg", count_kind=None),
         bill_line("CARRY BAG", "Carry bag", 5, line_type="non_stock")],
        store_name="Blinkit", store_legal_name="Blink Commerce Private Limited", store_kind="delivery_app",
        bill_number="ORD-1", bill_date="20/12/2026", discount=10, charges=[{"name": "Handling fee", "amount": 4}],
        total=100)
    pdf = text_pdf(["Blinkit invoice ORD-1", "Amul Taaza 500 ml x2 56.00", "Onion 1 kg 45.00"])
    response = client.post("/drafts", files=[("files", ("invoice.jpg", pdf, "image/jpeg"))])
    assert response.status_code == 201, response.text
    draft = response.json()
    assert draft["has_bill"] and draft["warnings"][0] == "1 PDF file(s) sent as photos were read as bills"
    [prompt] = fake_ai.prompts
    assert "bill reader of SARA" in prompt and "Amul Taaza 500 ml x2 56.00" in prompt  # the PDF's own text

    [file] = draft["photos"]
    assert file["role"] == "bill" and file["media_type"] == "application/pdf" and file["pages"] == 1
    assert client.get(file["url"]).headers["content-type"] == "application/pdf"
    page = client.get(file["url"], params={"page": 1})
    assert page.status_code == 200 and page.headers["content-type"] == "image/jpeg"
    assert client.get(file["url"], params={"page": 3}).status_code == 404

    stores = _stores(client)
    assert draft["store_id"] == stores["Blinkit"]["id"] and draft["purchased_at"].startswith("2026-12-20")
    bill = draft["bill"]
    assert bill["bill_number"] == "ORD-1" and bill["charges"] == [{"name": "Handling fee", "amount": 4.0}]
    assert bill["check"]["lines_total"] == 106 and bill["check"]["adds_up"]
    items = _items(draft)
    assert items["Toned milk"]["count"] == 2 and items["Toned milk"]["bill_text"] == "AMUL TAAZA 500ML"
    assert items["Onion"]["estimated_weight"] == 1 and items["Onion"]["weight_unit"] == "kg"
    assert not items["Carry bag"]["add_to_stock"]

    confirmed = client.post(f"/drafts/{draft['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert {lot["remaining_display"] for lot in body["lots"]} == {"1 L", "1 kg"}
    purchase = body["purchase"]
    assert purchase["store_name"] == "Blinkit" and purchase["total"] == 100 and purchase["items_total"] == 106
    assert purchase["discount"] == 10 and purchase["charges"] == 4 and purchase["source"] == "bill"
    lines = {line["description"]: line for line in purchase["lines"]}
    milk = lines["AMUL TAAZA 500ML"]
    assert milk["paid"] == pytest.approx(56 * 96 / 106, abs=0.01)  # its share of the ₹10 discount
    assert milk["paid"] == 50.72 and milk["unit_price_display"] == "₹50.72/L"
    assert milk["quantity_display"] == "1 L"
    assert lines["CARRY BAG"]["product_id"] is None and not lines["CARRY BAG"]["added_to_stock"]
    assert "Carry bag" not in {p["name"] for p in client.get("/products").json()}

    archive = Archive(get_settings().dataset_dir)
    [sample] = list(archive.samples())
    assert sample["images"] == [] and len(sample["bills"]) == 1 and sample["bills"][0].endswith(".pdf")
    assert {label["seen_in"] for label in sample["labels"]} == {"bill"} and len(sample["labels"]) == 2

    # the next bill: the store is found by its company name, the milk by how the bill prints it
    fake_ai.bill = bill_answer([bill_line("AMUL TAAZA 500ML", "Milk", 28, quantity=1)],
                               store_legal_name="BLINK COMMERCE PVT LTD", total=28)
    again = client.post("/drafts", files=[("bills", ("b.pdf", text_pdf(["second order"]), "application/pdf"))]).json()
    assert again["store_id"] == stores["Blinkit"]["id"]
    assert again["items"][0]["product_id"] == milk["product_id"]


def test_haul_photo_and_bill_photo_together(client, fake_ai):
    fake_ai.answer["items"] = [
        ai_item("Onion", count=6, count_kind="piece", category="vegetables", estimated_weight=800, weight_unit="g"),
        ai_item("Toned milk", "Amul", count=1, package_size=500, package_unit="ml"),
    ]
    fake_ai.answer["bill_images"] = [2]
    fake_ai.bill = bill_answer([
        bill_line("AMUL TAAZA 500ML", "Toned milk", 56, **MILK),
        bill_line("ONION", "Onion", 36, quantity=0.9, unit="kg", count_kind=None),
        bill_line("BREAD", "Bread", 40, category="bakery"),
    ])
    files = [("files", ("haul.png", barcode_photo(), "image/png")),
             ("files", ("receipt.png", barcode_photo(size=(600, 1200)), "image/png"))]
    draft = client.post("/drafts", files=files).json()
    assert fake_ai.images == [2, 1]  # the grocery call saw both photos, the bill reader only the receipt
    assert [p["role"] for p in draft["photos"]] == ["photo", "bill"]
    assert "Photo 2 looked like a bill and was read as one" in draft["warnings"]
    items = _items(draft)
    onion, milk, bread = items["Onion"], items["Toned milk"], items["Bread"]
    assert onion["count"] == 6 and onion["estimated_weight"] == 0.9 and onion["price"] == 36
    assert onion["bill_match"] == "name" and onion["origin"] == "ai"
    assert milk["count"] == 2 and "the bill says 2" in milk["warnings"][0]
    assert bread["origin"] == "bill" and "not matched" in bread["warnings"][0]
    assert draft["bill"]["check"]["adds_up"] is None  # no printed total

    purchase = client.post(f"/drafts/{draft['id']}/confirm").json()["purchase"]
    assert purchase["total"] == 132 and purchase["store_id"] is None
    stock = {line["name"]: line["remaining_display"] for line in client.get("/inventory").json()}
    assert stock == {"Onion": "6 pcs", "Toned milk": "1 L", "Bread": "1 pcs"}

    archive = Archive(get_settings().dataset_dir)
    [sample] = list(archive.samples())
    assert len(sample["images"]) == 1 and len(sample["bills"]) == 1
    assert {label["name"]: label["seen_in"] for label in sample["labels"]} == {
        "Onion": "both", "Toned milk": "both", "Bread": "bill"}


def test_add_the_bill_later(client, fake_ai):
    fake_ai.answer["items"] = [ai_item("Toned milk", "Amul", count=2, package_size=500, package_unit="ml")]
    draft = client.post("/drafts", files=[("files", ("p.png", barcode_photo(), "image/png"))]).json()
    assert not draft["has_bill"] and draft["bill"] is None

    fake_ai.bill = bill_answer([bill_line("AMUL TAAZA 500ML", "Toned milk", 56, **MILK)], store_name="Zepto",
                               total=56)
    response = client.post(f"/drafts/{draft['id']}/bill",
                           files=[("bills", ("z.pdf", text_pdf(["Zepto order"]), "application/pdf"))])
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["has_bill"] and updated["store_id"] == _stores(client)["Zepto"]["id"]
    [milk] = updated["items"]
    assert milk["price"] == 56 and milk["bill_match"] == "name" and milk["warnings"] == []
    assert [p["role"] for p in updated["photos"]] == ["photo", "bill"] and updated["ai_input_tokens"] == 2000
    again = client.post(f"/drafts/{draft['id']}/bill", files=[("bills", ("z.pdf", text_pdf(["x"]), "application/pdf"))])
    assert again.status_code == 409
    assert client.post(f"/drafts/{draft['id']}/confirm").json()["purchase"]["total"] == 56


def test_new_stores_are_created_and_remembered(client, fake_ai):
    def bill_draft(**store):
        fake_ai.bill = bill_answer([bill_line("BREAD", "Bread", 40)], total=40, **store)
        return client.post("/drafts", files=[("bills", ("r.png", barcode_photo(), "image/png"))]).json()

    first = bill_draft(store_name="Ratnadeep Supermarket", store_kind="supermarket")
    assert first["store_id"] is None and first["bill"]["store_name"] == "Ratnadeep Supermarket"
    client.post(f"/drafts/{first['id']}/confirm")
    ratnadeep = _stores(client)["Ratnadeep Supermarket"]
    assert ratnadeep["kind"] == "supermarket"
    assert bill_draft(store_name="RATNADEEP", store_legal_name="Ratnadeep Retail Pvt Ltd")["store_id"] == ratnadeep["id"]

    # a name SARA doesn't know: the user picks the store, and the bill's name is remembered for it
    unknown = bill_draft(store_name="Avenue Supermarts Ltd")
    assert unknown["store_id"] is None
    supermarket = _stores(client)["Supermarket"]
    client.patch(f"/drafts/{unknown['id']}", json={"store_id": supermarket["id"]})
    client.post(f"/drafts/{unknown['id']}/confirm")
    assert bill_draft(store_name="AVENUE SUPERMARTS")["store_id"] == supermarket["id"]
    assert "Avenue Supermarts Ltd" not in _stores(client)


def test_typed_in_totals_and_the_live_check(client, fake_ai):
    fake_ai.answer["items"] = [ai_item("Toned milk", "Amul", count=2, package_size=500, package_unit="ml")]
    draft = client.post("/drafts", files=[("files", ("p.png", barcode_photo(), "image/png"))]).json()
    item = draft["items"][0]["id"]
    client.patch(f"/drafts/{draft['id']}/items/{item}", json={"price": 56})
    typed = client.patch(f"/drafts/{draft['id']}", json={"bill_total": 60}).json()
    assert typed["has_bill"] and not typed["bill"]["check"]["adds_up"]
    assert typed["bill"]["check"]["difference"] == 4 and "₹60" in typed["bill"]["check"]["message"]
    fixed = client.patch(f"/drafts/{draft['id']}", json={"bill_charges": [{"name": "Delivery", "amount": 4}]}).json()
    assert fixed["bill"]["check"]["adds_up"]
    gift = client.patch(f"/drafts/{draft['id']}/items/{item}", json={"add_to_stock": False}).json()
    assert not gift["items"][0]["add_to_stock"]
    client.patch(f"/drafts/{draft['id']}/items/{item}", json={"add_to_stock": None})  # ignored, not an error
    body = client.post(f"/drafts/{draft['id']}/confirm").json()
    assert body["lots"] == [] and body["purchase"]["total"] == 60 and body["purchase"]["charges"] == 4
    assert body["purchase"]["lines"][0]["product_id"] is None  # a gift of a new product: no product made


def test_manual_purchases_spending_and_where_to_buy(client, fake_ai):
    stores = _stores(client)
    vendor = client.post("/purchases", json={
        "store_name": "Ramesh vegetables", "note": "Sunday market",
        "lines": [{"name": "Coriander", "price": 20, "category": "vegetables"},
                  {"name": "Onion", "amount": 2, "unit": "kg", "price": 80, "category": "vegetables"}]})
    assert vendor.status_code == 201, vendor.text
    first = vendor.json()
    assert first["store_name"] == "Ramesh vegetables" and first["total"] == 100 and first["source"] == "manual"
    assert first["note"] == "Sunday market"
    coriander, onion_line = first["lines"]
    assert not coriander["added_to_stock"] and coriander["lot_id"] is None
    assert onion_line["lot_id"] and onion_line["unit_price_display"] == "₹40/kg"
    assert _stores(client)["Ramesh vegetables"]["kind"] == "local_shop"
    onion = onion_line["product_id"]

    blinkit = client.post("/purchases", json={
        "store_id": stores["Blinkit"]["id"], "charges": [{"name": "Delivery fee", "amount": 15}],
        "lines": [{"name": "Onion", "product_id": onion, "amount": 1, "unit": "kg", "price": 50}]}).json()
    assert blinkit["total"] == 65 and blinkit["charges"] == 15
    old = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
    client.post("/purchases", json={"store_id": stores["Zepto"]["id"], "purchased_at": old,
                                    "lines": [{"name": "Onion", "product_id": onion, "amount": 1, "unit": "kg",
                                               "price": 30}]})
    client.post("/purchases", json={"store_id": stores["Zepto"]["id"],
                                    "lines": [{"name": "Shallots", "amount": 1, "unit": "kg", "price": 35,
                                               "category": "vegetables"}]})

    advice = client.get(f"/products/{onion}/where-to-buy").json()
    assert [o["store_name"] for o in advice["options"]] == ["Ramesh vegetables", "Blinkit"]  # Zepto's is too old
    ramesh = advice["options"][0]
    assert ramesh["observations"] == 1 and ramesh["last_display"] == "₹80 for 2 kg"
    assert advice["summary"] == "Onion: cheapest at Ramesh vegetables, ₹40/kg; Blinkit ₹50/kg"
    [shallots] = advice["substitutes"]
    assert shallots["name"] == "Shallots" and shallots["store_name"] == "Zepto"
    assert shallots["unit_price_display"] == "₹35/kg"

    note = client.post("/prices", json={"product_id": onion, "store_id": stores["Blinkit"]["id"], "price": 10,
                                        "amount": 500, "unit": "g", "note": "shelf label"})
    assert note.status_code == 201 and note.json()["unit_price"] == pytest.approx(0.02)
    advice = client.get(f"/products/{onion}/where-to-buy").json()
    cheapest = advice["cheapest"]  # ₹50/kg and ₹20/kg, both recent: ₹35/kg
    assert cheapest["store_name"] == "Blinkit" and cheapest["unit_price_display"] == "₹35/kg"
    assert cheapest["observations"] == 2 and advice["substitutes"] == []  # shallots aren't cheaper any more
    prices = client.get(f"/products/{onion}/prices").json()
    assert len(prices) == 4 and prices[0]["source"] == "note" and prices[-1]["store_name"] == "Zepto"

    report = client.get("/spending", params={"period": "all"}).json()
    assert report["total"] == 230 and report["purchases"] == 4 and report["charges"] == 15
    assert {r["name"]: r["amount"] for r in report["by_store"]} == {
        "Ramesh vegetables": 100, "Blinkit": 65, "Zepto": 65}
    assert {r["name"]: r["amount"] for r in report["by_category"]} == {"vegetables": 215, "Delivery & fees": 15}
    assert report["top_products"][0] == {"id": onion, "name": "Onion", "amount": 160.0,
                                         "share": round(160 / 230, 4), "purchases": None}
    this_month = client.get("/spending").json()
    assert this_month["total"] == 200 and this_month["start"].endswith("-01")
    assert client.get("/spending", params={"start": "2026-02-01", "end": "2026-01-01"}).status_code == 422
    assert client.get("/spending", params={"period": "decade"}).status_code == 422


def test_purchase_and_price_input_checks(client, fake_ai):
    blinkit = _stores(client)["Blinkit"]["id"]
    assert client.post("/purchases", json={"lines": []}).status_code == 422
    bad_unit = client.post("/purchases", json={"lines": [{"name": "Rice", "amount": 2, "unit": "bags", "price": 9}]})
    assert bad_unit.status_code == 422 and "Unknown unit" in bad_unit.json()["detail"]
    assert client.post("/purchases", json={"store_id": 999, "lines": [{"name": "Rice"}]}).status_code == 404
    assert client.post("/purchases", json={"lines": [{"name": "Rice", "product_id": 999}]}).status_code == 404
    assert client.get("/purchases").json() == [] and client.get("/products").json() == []

    milk = client.post("/purchases", json={"lines": [{"name": "Milk", "amount": 1, "unit": "l", "price": 60}]})
    product = milk.json()["lines"][0]["product_id"]
    wrong_kind = client.post("/purchases", json={"lines": [
        {"name": "Bread", "amount": 1, "unit": "pcs", "price": 40},
        {"name": "Milk", "product_id": product, "amount": 1, "unit": "kg", "price": 60}]})
    assert wrong_kind.status_code == 422 and "measured in ml" in wrong_kind.json()["detail"]
    assert len(client.get("/purchases").json()) == 1  # nothing of the refused purchase was kept
    assert "Bread" not in {p["name"] for p in client.get("/products").json()}
    wrong = client.post("/prices", json={"product_id": product, "store_id": blinkit, "price": 9, "amount": 1,
                                         "unit": "kg"})
    assert wrong.status_code == 422 and "measured in ml" in wrong.json()["detail"]
    assert client.post("/prices", json={"product_id": product, "store_id": 999, "price": 9, "amount": 1,
                                        "unit": "l"}).status_code == 404
    assert client.get("/products/999/where-to-buy").status_code == 404
    advice = client.get(f"/products/{product}/where-to-buy").json()
    assert advice["cheapest"] is None and advice["summary"].startswith("No recent prices for Milk")
    assert client.get(f"/purchases/{milk.json()['id']}").json()["lines"][0]["quantity_display"] == "1 L"
    assert client.get("/purchases/999").status_code == 404
    assert len(client.get("/purchases", params={"store_id": blinkit}).json()) == 0


def test_upload_checks_and_keeping_bills_out_of_the_archive(client, fake_ai, monkeypatch):
    assert client.post("/drafts").status_code == 422
    heic = client.post("/drafts", files=[("files", ("x.heic", b"\x00\x00\x00\x18ftypheic....", "image/heic"))])
    assert heic.status_code == 422 and "HEIC" in heic.json()["detail"]
    broken = client.post("/drafts", files=[("bills", ("x.pdf", b"%PDF-1.4 broken", "application/pdf"))])
    assert broken.status_code == 422 and "Not a readable PDF" in broken.json()["detail"]

    monkeypatch.setenv("SARA_ARCHIVE_BILLS", "false")
    get_settings.cache_clear()
    fake_ai.answer["items"] = [ai_item("Bread")]
    fake_ai.bill = bill_answer([bill_line("BREAD", "Bread", 40)], total=40)
    draft = client.post("/drafts", files=[("files", ("p.png", barcode_photo(), "image/png")),
                                          ("bills", ("b.pdf", text_pdf(["bread 40"]), "application/pdf"))]).json()
    assert [p["role"] for p in draft["photos"]] == ["photo", "bill"]
    assert client.post(f"/drafts/{draft['id']}/confirm").status_code == 200
    [sample] = list(Archive(get_settings().dataset_dir).samples())
    assert len(sample["images"]) == 1 and sample["bills"] == []
