"""Bills without the API: files, PDFs, reading lines, sums, and matching bill lines to photo items."""

import sqlite3

import pytest
from helpers import barcode_photo, bill_line, image_pdf, text_pdf
from sqlmodel import Session, SQLModel, create_engine, select

from app.ai.schema import BillLine, BillResult
from app.dataset.archive import Archive, Label
from app.db.models import BaseUnit, Product, ProductAlias, Store, StoreAlias, StoreKind
from app.ingest.bills import apply_line, bill_check, bill_inputs, drop_overlap, line_to_item, merge_bill, similarity
from app.ingest.catalog import find_store, learn_store_alias, store_key
from app.ingest.documents import PDF, DocumentError, pdf_pages, sniff
from app.ingest.pipeline import IntakeItem
from app.purchases.service import share_out


@pytest.fixture
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        yield db


# ---------- files ----------

def test_sniff_goes_by_content_not_name():
    assert sniff(text_pdf(["x"])) == PDF
    assert sniff(b"junk before %PDF-1.7 ...") == PDF
    assert sniff(barcode_photo()) == "image/png"
    assert sniff(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert sniff(b"\x00\x00\x00\x18ftypheic....") == "image/heic"
    assert sniff(b"hello") is None


def test_pdf_pages_text_scans_and_limits():
    pages = pdf_pages(text_pdf(["Blinkit Invoice", "Tata Salt 1 kg 2 56.00"], ["Total 56.00 paid by UPI"]))
    assert pages.total_pages == 2 and len(pages.images) == 2 and pages.warnings == []
    assert pages.images[0].mime_type == "image/jpeg" and "Tata Salt 1 kg" in pages.texts[0]

    scan = pdf_pages(image_pdf())
    assert len(scan.images) == 1 and scan.texts == [""]

    long_bill = pdf_pages(text_pdf(*[[f"page {n} of the bill"] for n in range(1, 5)]), max_pages=2)
    assert len(long_bill.images) == 2 and long_bill.warnings == ["Only the first 2 of 4 PDF pages were read"]

    with pytest.raises(DocumentError, match="Not a readable PDF"):
        pdf_pages(b"%PDF-1.4 this is not really a pdf")


def test_bill_inputs_label_pdf_text_by_image_number():
    images, text, warnings = bill_inputs([barcode_photo(), text_pdf(["Zepto order #123", "Amul milk 500 ml 2 56"]),
                                          image_pdf()])
    assert len(images) == 3 and warnings == []
    assert text.startswith("[image 2]\nZepto order #123")  # the photo is image 1; the scan adds no text
    with pytest.raises(DocumentError, match="HEIC"):
        bill_inputs([b"\x00\x00\x00\x18ftypheic...."])


# ---------- reading lines ----------

def test_bill_result_cleans_model_answers():
    bill = BillResult.model_validate({
        "lines": [bill_line("TATA SLT 1KG", "Salt", "Rs. 56", line_type="non-stock", confidence=90)],
        "bill_date": "05/01/2026", "store_kind": "Delivery App", "total": "1,081.00",
        "charges": [{"name": "Delivery fee", "amount": "25"}, {"name": "no amount"}],
    })
    line = bill.lines[0]
    assert line.line_total == 56 and line.line_type.value == "non_stock" and line.confidence == 0.9
    assert bill.bill_date.isoformat() == "2026-01-05" and bill.store_kind == "delivery_app"
    assert bill.total == 1081 and [c.name for c in bill.charges] == ["Delivery fee"]
    assert BillResult.model_validate({"lines": [], "bill_date": "yesterday"}).bill_date is None


def _lines(*specs):
    return [BillLine.model_validate(bill_line(text, text.title(), total, image=image)) for text, total, image in specs]


def test_overlapping_receipt_photos_count_lines_once():
    lines = _lines(("ATTA", 245, 1), ("MILK", 28, 1), ("MILK", 28, 1), ("BREAD", 40, 1),
                   ("MILK", 28, 2), ("BREAD", 40, 2), ("EGGS", 84, 2))
    kept, warnings = drop_overlap(lines)
    assert [line.text for line in kept] == ["ATTA", "MILK", "MILK", "BREAD", "EGGS"]  # scanned twice: kept
    assert warnings == ["2 line(s) appeared in both image 1 and image 2 (photos overlap); counted once"]

    different, none = drop_overlap(_lines(("MILK", 28, 1), ("MILK", 30, 2)))
    assert len(different) == 2 and none == []


def test_bill_text_keeps_the_description_only():
    from app.ingest.bills import clean_bill_text
    assert clean_bill_text("CHINGS SCHZ CHTNY 250G\n1 99.00 99.00") == "CHINGS SCHZ CHTNY 250G"
    assert clean_bill_text("ONION LOOSE  0.850 40.00 34.00") == "ONION LOOSE"
    assert clean_bill_text("Fortune Sunflower Oil 1 L 1 180.00 1,165.00") == "Fortune Sunflower Oil 1 L"
    assert clean_bill_text("7UP 2.25") == "7UP" and clean_bill_text("2.25") == "2.25"


def test_line_to_item_keeps_weighed_amounts_counts_and_non_stock():
    onion = line_to_item(BillLine.model_validate(bill_line("ONION", "Onion", 34, quantity=0.85, unit="kg",
                                                           count_kind=None)))
    assert onion.estimated_weight == 0.85 and onion.weight_unit == "kg" and onion.count is None
    eggs = line_to_item(BillLine.model_validate(bill_line("EGGS", "Eggs", 84, quantity=12, unit="pcs")))
    assert eggs.count == 12 and eggs.count_kind.value == "piece"
    salt = line_to_item(BillLine.model_validate(bill_line("TATA SLT 1KG", "Salt", 56, quantity=2, package_size=1,
                                                          package_unit="kg", unit_price=28)))
    assert salt.count == 2 and salt.package_size == 1 and salt.price == 56 and salt.unit_price == 28
    assert salt.origin == "bill" and salt.bill_text == "TATA SLT 1KG" and salt.add_to_stock
    bag = line_to_item(BillLine.model_validate(bill_line("CARRY BAG", "Carry bag", 5, line_type="non_stock")))
    assert not bag.add_to_stock


def test_bill_check_and_share_out():
    ok = bill_check([100, 300, None], discount=40, tax=0, charges=[25], total=385.6)
    assert ok.lines_total == 400 and ok.expected == 385 and ok.adds_up and ok.message is None
    wrong = bill_check([100, 300], discount=None, tax=None, charges=[], total=450)
    assert not wrong.adds_up and wrong.difference == 50 and "₹400" in wrong.message and "₹450" in wrong.message
    assert bill_check([10], None, None, [], None).adds_up is None
    assert share_out([100, 300, None], discount=40, tax=0) == [90, 270, None]
    assert share_out([None], discount=10, tax=0) == [None]


# ---------- matching ----------

def _photo(name, brand=None, **extra):
    return IntakeItem(name=name, brand=brand, count=extra.pop("count", 1), count_kind="package", **extra)


def _bill(text, name, total, **extra):
    return line_to_item(BillLine.model_validate(bill_line(text, name, total, **extra)))


def test_similarity_reads_bill_abbreviations_but_not_other_sizes():
    salt = _photo("Salt", "Tata", package_size=1, package_unit="kg")
    assert similarity(salt, _bill("TATA SLT 1KG", "Salt", 28, brand="Tata", package_size=1, package_unit="kg")) > 0.8
    assert similarity(salt, _bill("TATA SALT 500G", "Salt", 15, brand="Tata", package_size=500,
                                  package_unit="g")) == 0
    assert similarity(salt, _bill("AMUL TAAZA 500ML", "Toned milk", 28, brand="Amul")) < 0.5


def test_merge_attaches_lines_and_flags_the_rest():
    photos = [_photo("Salt", "Tata", package_size=1, package_unit="kg"), _photo("Toned milk", "Amul", count=1),
              _photo("Coriander", count=None)]
    lines = [_bill("AMUL TAAZA 500ML", "Toned milk", 56, brand="Amul", quantity=2, package_size=500,
                   package_unit="ml"),
             _bill("TATA SLT 1KG", "Salt", 28, brand="Tata"),
             _bill("SURF EXCEL 1KG", "Detergent", 120, brand="Surf Excel"),
             _bill("CARRY BAG", "Carry bag", 5, line_type="non_stock")]
    items, warnings = merge_bill(photos, lines, resolve=lambda item: None)
    salt, milk, coriander, detergent, bag = items
    assert salt.price == 28 and salt.bill_text == "TATA SLT 1KG" and salt.bill_match == "name"
    assert milk.price == 56 and milk.count == 2 and milk.package_size == 500
    assert milk.warnings == ["The photo shows 1 but the bill says 2; using the bill"]
    assert coriander.price is None and "Not found on the bill" in coriander.warnings[0]
    assert detergent.origin == "bill" and "not matched" in detergent.warnings[0]
    assert not bag.add_to_stock and bag.warnings == []  # a carry bag isn't a missing grocery
    assert warnings == ["1 bill line(s) didn't match a photo item"]


def test_merge_prefers_barcode_and_catalog_matches():
    photos = [_photo("Chutney", "Ching's", barcode="8901595862962"), _photo("Toothpaste", "Colgate")]
    lines = [_bill("CHINGS SCHZ 250G", "Schezwan sauce", 99, barcode="8901595862962"),
             _bill("COLGATE STRNG TTH 150G", "Toothpaste", 95)]
    ids = {"Toothpaste": 7, "Strong toothpaste": 7}
    lines[1].name = "Strong toothpaste"  # words differ; the catalog knows both are product 7
    items, _ = merge_bill(photos, lines, resolve=lambda item: ids.get(item.name))
    assert [i.bill_match for i in items] == ["barcode", "catalog"] and [i.price for i in items] == [99, 95]


def test_apply_line_weighed_goods_take_the_bill_weight():
    onion = IntakeItem(name="Onion", count=6, count_kind="piece", estimated_weight=900, weight_unit="g")
    apply_line(onion, _bill("ONION", "Onion", 34, quantity=0.85, unit="kg", count_kind=None), "name")
    assert onion.count == 6 and onion.estimated_weight == 0.85 and onion.weight_unit == "kg" and onion.price == 34


# ---------- stores ----------

def test_find_store_by_name_alias_and_containment(session):
    for name, kind in (("Supermarket", StoreKind.supermarket), ("Swiggy Instamart", StoreKind.delivery_app),
                       ("Blinkit", StoreKind.delivery_app), ("DMart", StoreKind.supermarket)):
        session.add(Store(name=name, kind=kind))
    session.commit()
    assert store_key("Avenue Supermarts Ltd.") == "avenue supermarts"
    assert find_store(session, "BLINKIT").name == "Blinkit"
    assert find_store(session, "Instamart").name == "Swiggy Instamart"
    assert find_store(session, "Ratnadeep Supermarket") is None  # not the placeholder "Supermarket"
    assert find_store(session, None, "Avenue Supermarts Ltd") is None
    learn_store_alias(session, find_store(session, "DMart"), "D Mart", "Avenue Supermarts Limited")
    session.commit()
    assert {a.alias for a in session.exec(select(StoreAlias)).all()} == {"d mart", "avenue supermarts"}
    assert find_store(session, "Unknown name", "AVENUE SUPERMARTS PVT LTD").name == "DMart"
    assert find_store(session, None, None) is None


def test_bill_text_alias_finds_product(session):
    from app.ingest.catalog import find_product, learn_alias
    salt = Product(name="Salt", brand="Tata", base_unit=BaseUnit.g, package_size=1000)
    session.add(salt)
    session.commit()
    learn_alias(session, salt, "TATA SLT 1KG")
    learn_alias(session, salt, "salt")  # its own name: nothing to learn
    session.commit()
    assert [a.alias for a in session.exec(select(ProductAlias)).all()] == ["tata slt 1kg"]
    assert find_product(session, "Iodised salt", bill_text="Tata slt  1kg").id == salt.id


# ---------- archive ----------

def test_archive_upgrades_version_1(tmp_path):
    folder = tmp_path / "dataset"
    folder.mkdir()
    db = sqlite3.connect(folder / "dataset.db")
    db.executescript("""
        CREATE TABLE photos (sha256 TEXT PRIMARY KEY, file TEXT NOT NULL, added_at TEXT NOT NULL);
        CREATE TABLE samples (id INTEGER PRIMARY KEY, draft_id INTEGER NOT NULL UNIQUE, image_kind TEXT,
                              source TEXT, confirmed_at TEXT NOT NULL);
        CREATE TABLE sample_photos (sample_id INTEGER NOT NULL, sha256 TEXT NOT NULL, position INTEGER NOT NULL,
                                    PRIMARY KEY (sample_id, sha256));
        CREATE TABLE labels (id INTEGER PRIMARY KEY, sample_id INTEGER NOT NULL, name TEXT NOT NULL, brand TEXT,
            variant TEXT, category TEXT, count REAL, count_kind TEXT, quantity REAL, base_unit TEXT,
            package_size REAL, package_unit TEXT, estimated_weight REAL, weight_unit TEXT, barcode TEXT,
            price REAL, product_id INTEGER);
        INSERT INTO photos VALUES ('old', 'images/old.jpg', 'then');
        INSERT INTO samples VALUES (1, 1, 'haul', 'upload', 'then');
        INSERT INTO sample_photos VALUES (1, 'old', 1);
        INSERT INTO labels (sample_id, name) VALUES (1, 'Onion');
        PRAGMA user_version = 1;
    """)
    db.close()
    archive = Archive(folder)
    photo, bill = tmp_path / "p.jpg", tmp_path / "b.pdf"
    photo.write_bytes(b"photo")
    bill.write_bytes(text_pdf(["bill"]))
    archive.add_sample(2, [("p", photo, "photo"), ("b", bill, "bill")],
                       [Label(name="Salt", seen_in="both", bill_text="TATA SLT 1KG")])
    old, new = list(archive.samples())
    assert old["images"] == ["images/old.jpg"] and old["labels"][0]["seen_in"] is None
    assert new["images"] == ["images/p.jpg"] and new["bills"] == ["images/b.pdf"]
    assert new["labels"][0]["bill_text"] == "TATA SLT 1KG"
