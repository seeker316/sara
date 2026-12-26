"""Shared test helpers: generated barcode photos, a fake product database and a scripted AI model."""

import json
from io import BytesIO
from typing import Optional

import zxingcpp
from PIL import Image

from app.ai.base import Provider, RawResponse, Usage
from app.ai.registry import ModelRegistry, ModelSpec, ModelsConfig
from app.barcode.lookup import BarcodeSource, LookupUnavailable, ProductFacts


def barcode_photo(*codes: str, fmt=zxingcpp.BarcodeFormat.EAN13, size=(1400, 1000)) -> bytes:
    """A white 'photo' with the given barcodes printed on it, as PNG bytes."""
    canvas = Image.new("L", size, 255)
    for i, code in enumerate(codes):
        view = memoryview(zxingcpp.create_barcode(code, fmt).to_image(scale=3))
        bars = Image.frombytes("L", (view.shape[1], view.shape[0]), view.tobytes())
        canvas.paste(bars, (100 + (i % 2) * 650, 100 + (i // 2) * 300))
    out = BytesIO()
    canvas.convert("RGB").save(out, format="PNG")
    return out.getvalue()


class FakeSource(BarcodeSource):
    def __init__(self, products: Optional[dict[str, ProductFacts]] = None, name: str = "fakefacts",
                 unavailable: bool = False):
        self.name = name
        self.products = products or {}
        self.unavailable = unavailable
        self.calls: list[str] = []

    def fetch(self, code: str) -> Optional[ProductFacts]:
        self.calls.append(code)
        if self.unavailable:
            raise LookupUnavailable("offline")
        return self.products.get(code)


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


def use_fakes(app, provider, sources):
    """Point the app at a scripted model and fake barcode sources (undo with dependency_overrides.clear())."""
    from app.ai.registry import get_registry
    from app.barcode.lookup import get_barcode_sources
    config = ModelsConfig.model_construct(default="fake", models=[provider.spec])
    registry = ModelRegistry(config, secrets=lambda n: None, providers={"fake": lambda *a, **k: provider})
    app.dependency_overrides[get_registry] = lambda: registry
    app.dependency_overrides[get_barcode_sources] = lambda: sources
