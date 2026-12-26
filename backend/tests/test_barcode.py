from datetime import timedelta

import httpx
import pytest
import zxingcpp
from barcode_helpers import FakeSource, barcode_photo
from sqlmodel import Session

from app.barcode.codes import check_digit_ok, expand_upce, normalize_code
from app.barcode.decode import BarcodeImageError, decode_barcodes
from app.barcode.lookup import (
    LookupUnavailable, OpenFoodFactsSource, ProductFacts, build_sources, lookup_barcode, map_category,
)
from app.db.models import BarcodeLookup, BaseUnit
from app.db.session import get_engine

CHINGS = "8901595862962"
DAVIDOFF = "4061445366652"


# ---------- codes ----------

def test_check_digit():
    assert check_digit_ok(CHINGS) and check_digit_ok(DAVIDOFF)
    assert not check_digit_ok("8901595862963")  # one digit off
    assert not check_digit_ok("12345") and not check_digit_ok("abc")


def test_normalize_code():
    assert normalize_code(" 8901595 862962 ") == CHINGS
    assert normalize_code("036000291452") == "0036000291452"  # UPC-A -> EAN-13
    assert normalize_code("08901595862962") == CHINGS  # GTIN-14 with leading 0
    assert normalize_code("8901595862963") is None
    assert normalize_code(None) is None and normalize_code("") is None


def test_expand_upce():
    assert expand_upce("01234565") == "012345000065"
    assert check_digit_ok(expand_upce("01234565"))
    assert expand_upce("91234565") is None


# ---------- decoding ----------

def test_decode_finds_product_barcodes():
    found = decode_barcodes(barcode_photo(CHINGS, DAVIDOFF))
    assert sorted(b.code for b in found) == sorted([CHINGS, DAVIDOFF])
    assert {b.format for b in found} == {"EAN13"}


def test_decode_upca_is_canonical_and_qr_is_ignored():
    assert [b.code for b in decode_barcodes(barcode_photo("036000291452", fmt=zxingcpp.BarcodeFormat.UPCA))] \
        == ["0036000291452"]
    assert decode_barcodes(barcode_photo("https://example.com", fmt=zxingcpp.BarcodeFormat.QRCode)) == []


def test_decode_nothing_and_bad_file():
    assert decode_barcodes(barcode_photo()) == []
    with pytest.raises(BarcodeImageError):
        decode_barcodes(b"not an image")


# ---------- Open Food Facts ----------

def _off(handler) -> OpenFoodFactsSource:
    return OpenFoodFactsSource(http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_open_food_facts_found():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"status": 1, "product": {
            "product_name": "Coffee", "brands": "Davidoff, Tchibo", "quantity": "90g",
            "product_quantity": 90, "product_quantity_unit": "g",
            "categories_tags": ["en:beverages", "en:coffees", "en:instant-coffees"]}})

    facts = _off(handler).fetch(DAVIDOFF)
    assert f"/api/v2/product/{DAVIDOFF}.json" in seen["url"]
    assert facts == ProductFacts(name="Coffee", brand="Davidoff", category="beverages", quantity_text="90g",
                                 package_size=90, base_unit=BaseUnit.g)


def test_open_food_facts_quantity_text_only_and_litres():
    handler = lambda r: httpx.Response(200, json={"status": 1, "product": {  # noqa: E731
        "product_name": "Sunflower oil", "quantity": "1 L"}})
    facts = _off(handler).fetch(CHINGS)
    assert facts.package_size == 1000 and facts.base_unit == BaseUnit.ml


def test_open_food_facts_not_found_and_failures():
    assert _off(lambda r: httpx.Response(404, json={"status": 0})).fetch(CHINGS) is None
    assert _off(lambda r: httpx.Response(200, json={"status": 0})).fetch(CHINGS) is None
    assert _off(lambda r: httpx.Response(200, json={"status": 1, "product": {}})).fetch(CHINGS) is None
    with pytest.raises(LookupUnavailable):
        _off(lambda r: httpx.Response(503, text="busy")).fetch(CHINGS)

    def down(request):
        raise httpx.ConnectError("no network")

    with pytest.raises(LookupUnavailable):
        _off(down).fetch(CHINGS)


def test_map_category():
    assert map_category(["en:beverages", "en:coffees"]) == "beverages"
    assert map_category(["en:snacks", "en:salted-snacks"]) == "snacks"
    assert map_category(["en:toothpastes"]) == "personal care"
    assert map_category(["en:Schezean Chutney"]) is None
    assert map_category(["en:steaks"]) is None  # whole-word start, so "steaks" is not "tea"


def test_build_sources():
    assert [s.name for s in build_sources(["openfoodfacts", "openbeautyfacts"])] == \
        ["openfoodfacts", "openbeautyfacts"]
    with pytest.raises(ValueError):
        build_sources(["nope"])


# ---------- lookup with catalog and cache ----------

def test_catalog_wins_over_online(client, toothpaste):
    source = FakeSource({"8901314010506": ProductFacts(name="Other name")})
    with Session(get_engine()) as session:
        info = lookup_barcode(session, "8901314010506", [source])
    assert info.found and info.source == "catalog" and info.product_id == toothpaste["id"]
    assert info.name == "Toothpaste" and info.package_size == 150 and source.calls == []


def test_online_answer_is_cached(client):
    source = FakeSource({CHINGS: ProductFacts(name="Schezwan Chutney", brand="Ching's Secret",
                                              package_size=250, base_unit=BaseUnit.g)})
    with Session(get_engine()) as session:
        first = lookup_barcode(session, CHINGS, [source])
        second = lookup_barcode(session, CHINGS, [source])
    assert first == second and first.source == "fakefacts" and first.describe() == \
        "Ching's Secret Schezwan Chutney, 250 g"
    assert source.calls == [CHINGS]


def test_sources_tried_in_order(client):
    food, beauty = FakeSource(name="food"), FakeSource({CHINGS: ProductFacts(name="Toothpaste")}, name="beauty")
    with Session(get_engine()) as session:
        info = lookup_barcode(session, CHINGS, [food, beauty])
    assert info.source == "beauty" and food.calls == beauty.calls == [CHINGS]


def test_not_found_is_cached_then_retried_later(client):
    source = FakeSource()
    with Session(get_engine()) as session:
        assert not lookup_barcode(session, CHINGS, [source]).found
        assert not lookup_barcode(session, CHINGS, [source]).found
        assert source.calls == [CHINGS]

        row = session.get(BarcodeLookup, CHINGS)
        row.fetched_at = row.fetched_at - timedelta(days=31)
        session.add(row)
        session.commit()
        source.products[CHINGS] = ProductFacts(name="Schezwan Chutney")
        assert lookup_barcode(session, CHINGS, [source]).found
    assert source.calls == [CHINGS, CHINGS]


def test_offline_is_not_cached(client):
    offline = FakeSource(unavailable=True)
    with Session(get_engine()) as session:
        info = lookup_barcode(session, CHINGS, [offline])
        assert not info.found and "offline" in info.error
        assert session.get(BarcodeLookup, CHINGS) is None


def test_store_codes_invalid_codes_and_no_sources(client):
    source = FakeSource()
    with Session(get_engine()) as session:
        assert not lookup_barcode(session, "2000000000008", [source]).found  # shop's own code
        assert lookup_barcode(session, "8901595862963", [source]).error.startswith("not a valid")
        assert not lookup_barcode(session, CHINGS, []).found
    assert source.calls == []


# ---------- API ----------

def _use_sources(sources):
    from app.barcode.lookup import get_barcode_sources
    from app.main import app
    app.dependency_overrides[get_barcode_sources] = lambda: sources


def test_barcode_endpoints(client):
    from app.main import app
    _use_sources([FakeSource({CHINGS: ProductFacts(name="Schezwan Chutney", brand="Ching's Secret")})])
    try:
        known = client.get(f"/barcodes/{CHINGS}")
        invalid = client.get("/barcodes/123")
        scanned = client.post("/barcodes/scan", files=[("files", ("a.png", barcode_photo(CHINGS), "image/png")),
                                                       ("files", ("b.png", barcode_photo(), "image/png"))])
        bad = client.post("/barcodes/scan", files={"files": ("a.png", b"nope", "image/png")})
    finally:
        app.dependency_overrides.clear()
    assert known.status_code == 200 and known.json()["brand"] == "Ching's Secret"
    assert invalid.status_code == 422
    assert scanned.status_code == 200
    assert [(s["image"], s["format"], s["info"]["code"]) for s in scanned.json()] == [(1, "EAN13", CHINGS)]
    assert bad.status_code == 422


def test_product_barcodes_are_normalized(client):
    upc = client.post("/products", json={"name": "Cola", "base_unit": "ml", "barcode": "036000291452"})
    assert upc.status_code == 201 and upc.json()["barcode"] == "0036000291452"
    assert client.get("/products/by-barcode/036000291452").json()["id"] == upc.json()["id"]
    bad = client.post("/products", json={"name": "X", "base_unit": "g", "barcode": "8901595862963"})
    assert bad.status_code == 422 and "check digit" in bad.json()["detail"]
