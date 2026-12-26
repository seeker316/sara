import json
from io import BytesIO

from PIL import Image

from app.ai.base import Provider, RawResponse, Usage
from app.ai.registry import ModelRegistry, ModelSpec, ModelsConfig, get_registry
from app.main import app

ANSWER = {
    "image_kind": "single_item",
    "items": [{"name": "Toned milk", "brand": "Amul", "variant": "Taaza", "category": "dairy", "count": 2,
               "count_kind": "package", "package_size": 500, "package_unit": "ml", "estimated_weight": None,
               "weight_unit": None, "barcode": None, "price": None, "confidence": 0.95, "notes": None}],
    "notes": None,
}


class EchoProvider(Provider):
    requires_key = True

    def generate(self, prompt, images, schema):
        assert images and images[0].mime_type == "image/jpeg"
        return RawResponse(json.dumps(ANSWER), Usage(800, 100), "STOP")


def _registry(secrets):
    # model_construct skips the check against the real provider list, so the fake provider is allowed
    config = ModelsConfig.model_construct(default="echo", models=[
        ModelSpec(id="echo", provider="echo", model="echo-1", api_key_env="ECHO_KEY",
                  input_price_per_mtok=0.5, output_price_per_mtok=1.0),
    ])
    return ModelRegistry(config, secrets=lambda n: secrets.get(n), providers={"echo": EchoProvider})


def _photo() -> bytes:
    out = BytesIO()
    Image.new("RGB", (800, 600), "white").save(out, format="PNG")
    return out.getvalue()


def _use(registry):
    app.dependency_overrides[get_registry] = lambda: registry


def test_models_endpoint(client):
    _use(_registry({"ECHO_KEY": "x"}))
    try:
        models = client.get("/models").json()
    finally:
        app.dependency_overrides.clear()
    assert models == [{"id": "echo", "provider": "echo", "model": "echo-1", "description": None, "default": True,
                       "key_configured": True, "input_price_per_mtok": 0.5, "output_price_per_mtok": 1.0}]


def test_extract_endpoint(client):
    _use(_registry({"ECHO_KEY": "x"}))
    try:
        response = client.post("/ai/extract", files={"files": ("milk.png", _photo(), "image/png")},
                               data={"hints": "Blinkit"})
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["result"]["items"][0]["brand"] == "Amul"
    assert body["call"]["model_id"] == "echo" and body["call"]["input_tokens"] == 800
    assert body["call"]["cost_usd"] == (800 * 0.5 + 100 * 1.0) / 1_000_000


def test_extract_errors(client):
    _use(_registry({}))
    try:
        no_key = client.post("/ai/extract", files={"files": ("a.png", _photo(), "image/png")})
        bad_image = client.post("/ai/extract", files={"files": ("a.png", b"nope", "image/png")})
        unknown = client.post("/ai/extract", params={"model": "zzz"},
                              files={"files": ("a.png", _photo(), "image/png")})
    finally:
        app.dependency_overrides.clear()
    assert no_key.status_code == 400 and "ECHO_KEY" in no_key.json()["detail"]
    assert bad_image.status_code == 422
    assert unknown.status_code == 404
