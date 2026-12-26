"""Read product barcodes from a photo, on this machine (zxing-cpp; no network, ~50-100 ms).

Always decode the original upload, not the shrunk copy sent to AI models: thin bars need
every pixel.
"""

from dataclasses import dataclass
from io import BytesIO

import zxingcpp
from PIL import Image, ImageOps, UnidentifiedImageError

from app.barcode.codes import expand_upce, normalize_code

PRODUCT_FORMATS = zxingcpp.BarcodeFormat.EANUPC  # EAN-13, EAN-8, UPC-A, UPC-E; QR codes are ignored
# For live video: blurred bars often decode as short UPC-E codes, so those are left out there.
VIDEO_FORMATS = (zxingcpp.BarcodeFormat.EAN13, zxingcpp.BarcodeFormat.EAN8, zxingcpp.BarcodeFormat.UPCA)


class BarcodeImageError(ValueError):
    pass


@dataclass(frozen=True)
class ScannedBarcode:
    code: str  # canonical digits, see codes.normalize_code
    format: str  # e.g. "EAN13"


def decode_image(image: Image.Image, formats=PRODUCT_FORMATS, thorough: bool = True) -> list[ScannedBarcode]:
    gray = ImageOps.exif_transpose(image).convert("L")
    results = zxingcpp.read_barcodes(gray, formats=formats)
    if not results and thorough:  # second, slower pass for noisy phone photos
        results = zxingcpp.read_barcodes(gray, formats=formats, try_denoise=True)

    found: dict[str, ScannedBarcode] = {}
    for result in results:
        text = result.text
        if result.format == zxingcpp.BarcodeFormat.UPCE:
            text = expand_upce(text) or text
        code = normalize_code(text)
        if code and code not in found:
            found[code] = ScannedBarcode(code=code, format=result.format.name)
    return list(found.values())


def decode_barcodes(data: bytes, formats=PRODUCT_FORMATS, thorough: bool = True) -> list[ScannedBarcode]:
    """Product barcodes visible in an image file, each once, in reading order."""
    try:
        with Image.open(BytesIO(data)) as image:
            return decode_image(image, formats, thorough)
    except (UnidentifiedImageError, OSError) as exc:
        raise BarcodeImageError("Not a readable image (use JPEG or PNG)") from exc
