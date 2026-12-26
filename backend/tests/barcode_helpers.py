"""Shared helpers for barcode tests: generated barcode photos and a fake online database."""

from io import BytesIO
from typing import Optional

import zxingcpp
from PIL import Image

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
