"""Schema, parsing, prompt, image preparation and the retry logic, using a fake provider."""

import json
from io import BytesIO

import pytest
from PIL import Image

from app.ai.base import ImageInput, Provider, RawResponse, Usage
from app.ai.extract import ExtractionFailedError, InvalidOutputError, build_prompt, extract_groceries, parse_result
from app.ai.images import ImageError, prepare_image
from app.ai.registry import ModelSpec
from app.ai.schema import EXTRACTION_JSON_SCHEMA, CountKind, ImageKind

GOOD = {
    "image_kind": "haul",
    "items": [
        {"name": "Onion", "brand": None, "variant": None, "category": "vegetables", "count": 6,
         "count_kind": "pieces", "package_size": None, "package_unit": None, "estimated_weight": 1,
         "weight_unit": "kg", "barcode": None, "price": None, "confidence": 0.9, "notes": None},
        {"name": "Toothpaste", "brand": "Colgate", "variant": "Strong Teeth", "category": "personal care",
         "count": 1, "count_kind": "package", "package_size": 150, "package_unit": "g",
         "estimated_weight": None, "weight_unit": None, "barcode": "8901314 010506", "price": None,
         "confidence": 85, "notes": None},
    ],
    "notes": None,
}


def _strict_objects(schema: dict):
    if schema.get("type") == "object":
        yield schema
    for value in schema.values():
        if isinstance(value, dict):
            yield from _strict_objects(value)
        elif isinstance(value, list):
            for entry in value:
                if isinstance(entry, dict):
                    yield from _strict_objects(entry)


def test_schema_is_strict_everywhere():
    """Every object must list all keys as required and forbid extras (portable structured output)."""
    objects = list(_strict_objects(EXTRACTION_JSON_SCHEMA))
    assert len(objects) == 2
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])
    text = json.dumps(EXTRACTION_JSON_SCHEMA)
    assert "nullable" not in text and "minimum" not in text


def test_parse_result_normalizes_values():
    result = parse_result(json.dumps(GOOD))
    onion, paste = result.items
    assert result.image_kind == ImageKind.haul
    assert onion.count_kind == CountKind.piece  # "pieces" accepted
    assert paste.confidence == 0.85  # percent converted
    assert paste.barcode == "8901314010506"  # spaces removed


@pytest.mark.parametrize("wrapper", ["```json\n{}\n```", "Here you go:\n{}\nThanks!", "{}"])
def test_parse_result_tolerates_wrapping(wrapper):
    assert len(parse_result(wrapper.replace("{}", json.dumps(GOOD))).items) == 2


@pytest.mark.parametrize("bad", ["no json here", "{not json}", '{"items": "nope"}'])
def test_parse_result_rejects_bad_output(bad):
    with pytest.raises(InvalidOutputError):
        parse_result(bad)


def test_prompt_contains_schema_and_hints():
    prompt = build_prompt("Blinkit order")
    assert "Blinkit order" in prompt and '"count_kind"' in prompt and "{schema}" not in prompt
    assert "Extra information" not in build_prompt(None)


class FakeProvider(Provider):
    """Replays scripted answers."""

    def __init__(self, answers, spec=None):
        spec = spec or ModelSpec(id="fake", provider="fake", model="fake-1",
                                 input_price_per_mtok=1.0, output_price_per_mtok=2.0)
        super().__init__(spec, None)
        self.answers = list(answers)
        self.prompts = []

    def generate(self, prompt, images, schema):
        self.prompts.append(prompt)
        return self.answers.pop(0)


IMG = [ImageInput(b"x", "image/jpeg")]


def test_extract_success_first_try():
    provider = FakeProvider([RawResponse(json.dumps(GOOD), Usage(1000, 200), "STOP")])
    response = extract_groceries(provider, IMG)
    assert len(response.result.items) == 2
    assert response.call.attempts == 1
    assert response.call.cost_usd == pytest.approx((1000 * 1 + 200 * 2) / 1_000_000)


def test_extract_retries_once_with_feedback():
    provider = FakeProvider([
        RawResponse("sorry, here's a list: onions", Usage(1000, 50), "STOP"),
        RawResponse(json.dumps(GOOD), Usage(1100, 200), "STOP"),
    ])
    response = extract_groceries(provider, IMG)
    assert response.call.attempts == 2
    assert response.call.usage == Usage(2100, 250)  # both attempts counted
    assert "previous answer was rejected" in provider.prompts[1]


def test_extract_retries_unusable_stop_reason():
    provider = FakeProvider([
        RawResponse("", Usage(10, 0), "schema_enforcement_failed", ok=False),
        RawResponse(json.dumps(GOOD), Usage(10, 10), "end_turn"),
    ])
    assert extract_groceries(provider, IMG).call.attempts == 2


def test_extract_gives_up_after_two_bad_answers():
    provider = FakeProvider([RawResponse("nope", Usage(5, 5)), RawResponse("still nope", Usage(5, 5))])
    with pytest.raises(ExtractionFailedError) as info:
        extract_groceries(provider, IMG)
    assert info.value.call.attempts == 2 and len(info.value.call.errors) == 2


def _png(width, height) -> bytes:
    out = BytesIO()
    Image.new("RGB", (width, height), "green").save(out, format="PNG")
    return out.getvalue()


def test_prepare_image_shrinks_and_converts():
    prepared = prepare_image(_png(4000, 3000), max_side=2000)
    assert prepared.mime_type == "image/jpeg"
    with Image.open(BytesIO(prepared.data)) as image:
        assert image.size == (2000, 1500)


def test_prepare_image_rejects_garbage():
    with pytest.raises(ImageError):
        prepare_image(b"definitely not an image")
