import json

import pytest
from barcode_helpers import FakeSource, barcode_photo
from sqlmodel import Session

from app.ai.base import Provider, RawResponse, Usage
from app.ai.registry import ModelRegistry, ModelSpec, ModelsConfig, get_registry
from app.barcode.lookup import ProductFacts, get_barcode_sources
from app.db.models import BaseUnit
from app.db.session import get_engine
from app.ingest.pipeline import SeenBy, analyze_photos

CHINGS = "8901595862962"
DAVIDOFF = "4061445366652"
CHINGS_FACTS = ProductFacts(name="Schezwan Chutney", brand="Ching's Secret", category=None,
                            package_size=250, base_unit=BaseUnit.g)
DAVIDOFF_FACTS = ProductFacts(name="Coffee", brand="Davidoff", category="beverages",
                              package_size=90, base_unit=BaseUnit.g)


def ai_item(name, brand=None, **extra):
    item = {"name": name, "brand": brand, "variant": None, "category": None, "count": 1, "count_kind": "package",
            "package_size": None, "package_unit": None, "estimated_weight": None, "weight_unit": None,
            "barcode": None, "price": None, "confidence": 0.8, "notes": None}
    item.update(extra)
    return item


class ScriptedProvider(Provider):
    """Answers with a fixed item list and remembers the prompt it was given."""

    def __init__(self, items, kind="haul"):
        super().__init__(ModelSpec(id="fake", provider="fake", model="fake-1"), None)
        self.answer = {"image_kind": kind, "items": items, "notes": None}
        self.prompts = []

    def generate(self, prompt, images, schema):
        self.prompts.append(prompt)
        return RawResponse(json.dumps(self.answer), Usage(1000, 100), "STOP")


def _run(photos, provider, sources, **kwargs):
    with Session(get_engine()) as session:
        return analyze_photos(session, photos, lambda: provider, sources, **kwargs)


def _no_ai():
    raise AssertionError("the AI model should not be called")


def test_single_item_with_known_barcode_skips_ai(client):
    with Session(get_engine()) as session:
        analysis = analyze_photos(session, [barcode_photo(CHINGS)], _no_ai, [FakeSource({CHINGS: CHINGS_FACTS})],
                                  single_item=True)
    result = analysis.result
    assert analysis.call is None and not result.ai_used
    [item] = result.items
    assert (item.brand, item.name, item.package_size, item.package_unit, item.count) == \
        ("Ching's Secret", "Schezwan Chutney", 250, "g", 1)
    assert item.barcode == CHINGS and item.barcode_seen_by == SeenBy.scanner and item.facts_from == "fakefacts"


def test_single_item_with_unknown_barcode_still_uses_ai(client):
    provider = ScriptedProvider([ai_item("Pickle", "Mother's Recipe")], kind="single_item")
    analysis = _run([barcode_photo(CHINGS)], provider, [FakeSource()], single_item=True)
    assert analysis.result.ai_used and len(provider.prompts) == 1
    # the only product and the only barcode belong together
    assert analysis.result.items[0].barcode == CHINGS


def test_scanned_barcode_is_told_to_ai_and_wins(client):
    provider = ScriptedProvider([
        ai_item("Chilli sauce", "Ching's", barcode=CHINGS, package_size=200, package_unit="g", category="other"),
        ai_item("Turmeric powder", "MTR"),
    ])
    analysis = _run([barcode_photo(CHINGS)], provider, [FakeSource({CHINGS: CHINGS_FACTS})])

    prompt = provider.prompts[0]
    assert f"- {CHINGS}: Ching's Secret Schezwan Chutney, 250 g" in prompt
    chings, turmeric = analysis.result.items
    assert chings.brand == "Ching's Secret" and chings.name == "Chilli sauce"  # AI keeps the common name
    assert chings.variant == "Schezwan Chutney" and chings.category == "other"
    assert (chings.package_size, chings.package_unit) == (250, "g")
    assert "Label looks like 200 g" in chings.warnings[0]
    assert chings.barcode_seen_by == SeenBy.scanner
    assert turmeric.barcode is None and turmeric.facts_from is None
    assert analysis.result.barcodes[0].matched


def test_scanned_barcode_matched_by_brand_when_ai_left_it_out(client):
    provider = ScriptedProvider([ai_item("Instant coffee", "DAVIDOFF"), ai_item("Chutney", "Ching's Secret")])
    analysis = _run([barcode_photo(DAVIDOFF)], provider, [FakeSource({DAVIDOFF: DAVIDOFF_FACTS})])
    coffee, chutney = analysis.result.items
    assert coffee.barcode == DAVIDOFF and coffee.package_size == 90 and coffee.category == "beverages"
    assert chutney.barcode is None


def test_unmatched_known_barcode_becomes_its_own_item_and_unknown_warns(client):
    unknown = "5000112637922"
    provider = ScriptedProvider([ai_item("Puffed rice"), ai_item("Peanuts")])
    analysis = _run([barcode_photo(CHINGS, unknown)], provider, [FakeSource({CHINGS: CHINGS_FACTS})])
    result = analysis.result
    added = result.items[-1]
    assert len(result.items) == 3 and added.barcode == CHINGS and added.name == "Schezwan Chutney"
    assert "duplicate" in added.notes
    assert any(unknown in w for w in result.warnings)


def test_barcode_read_by_ai_is_checked_and_looked_up(client):
    source = FakeSource({DAVIDOFF: DAVIDOFF_FACTS})
    provider = ScriptedProvider([
        ai_item("Instant coffee", barcode=DAVIDOFF),
        ai_item("Chutney", barcode="8901595862963"),  # one digit misread
    ])
    analysis = _run([barcode_photo()], provider, [source])
    coffee, chutney = analysis.result.items
    assert coffee.barcode_seen_by == SeenBy.ai and coffee.brand == "Davidoff" and coffee.package_size == 90
    assert chutney.barcode is None and "check digit" in chutney.warnings[0]
    assert [(b.code, b.seen_by) for b in analysis.result.barcodes] == [(DAVIDOFF, SeenBy.ai)]
    assert source.calls == [DAVIDOFF]


def test_same_barcode_on_two_items_is_flagged(client):
    provider = ScriptedProvider([ai_item("Coffee", barcode=DAVIDOFF), ai_item("Coffee jar", barcode=DAVIDOFF)])
    analysis = _run([barcode_photo()], provider, [FakeSource()])
    first, second = analysis.result.items
    assert first.barcode == DAVIDOFF and second.barcode is None and "another item" in second.warnings[0]


def test_catalog_product_fills_everything(client, toothpaste):
    provider = ScriptedProvider([ai_item("Paste", "Colgate", category="other")])
    analysis = _run([barcode_photo("8901314010506")], provider, [FakeSource()])
    [item] = analysis.result.items
    assert item.product_id == toothpaste["id"] and item.facts_from == "catalog"
    assert (item.name, item.category, item.package_size, item.package_unit) == \
        ("Toothpaste", "personal care", 150, "g")


def test_bad_photo_raises_image_error(client):
    from app.ai.images import ImageError
    with pytest.raises(ImageError):
        _run([b"nope"], ScriptedProvider([]), [])


# ---------- API ----------

def _use(provider, sources):
    from app.main import app
    config = ModelsConfig.model_construct(default="fake", models=[provider.spec])
    registry = ModelRegistry(config, secrets=lambda n: None, providers={"fake": lambda *a, **k: provider})
    app.dependency_overrides[get_registry] = lambda: registry
    app.dependency_overrides[get_barcode_sources] = lambda: sources
    return app


def test_intake_endpoint(client):
    provider = ScriptedProvider([ai_item("Instant coffee", "Davidoff")])
    app = _use(provider, [FakeSource({CHINGS: CHINGS_FACTS})])
    try:
        with_ai = client.post("/intake/analyze", files={"files": ("a.png", barcode_photo(), "image/png")})
        no_ai = client.post("/intake/analyze", data={"single_item": "true"},
                            files={"files": ("b.png", barcode_photo(CHINGS), "image/png")})
        bad = client.post("/intake/analyze", files={"files": ("c.png", b"nope", "image/png")})
    finally:
        app.dependency_overrides.clear()
    assert with_ai.status_code == 200, with_ai.text
    assert with_ai.json()["call"]["model_id"] == "fake" and with_ai.json()["result"]["ai_used"]
    assert no_ai.status_code == 200 and no_ai.json()["call"] is None
    assert no_ai.json()["result"]["items"][0]["barcode"] == CHINGS
    assert bad.status_code == 422
