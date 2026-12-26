"""Find a barcode in the camera's live video. Two frames must agree, so one misread never counts."""

import time
from typing import Callable, Optional

from app.barcode.decode import VIDEO_FORMATS, BarcodeImageError, ScannedBarcode, decode_barcodes
from app.camera.esp32 import Esp32Camera


def scan_for_barcode(camera: Esp32Camera, timeout_s: float = 20.0, agree: int = 2,
                     clock: Callable[[], float] = time.monotonic) -> Optional[ScannedBarcode]:
    """Watch the stream until the same barcode is read in `agree` frames, or give up after timeout_s."""
    deadline = clock() + timeout_s
    seen: dict[str, int] = {}
    for frame in camera.frames("svga"):
        if clock() > deadline:
            return None
        try:
            found = decode_barcodes(frame, formats=VIDEO_FORMATS, thorough=False)
        except BarcodeImageError:
            continue  # a damaged frame; the next one will do
        for hit in found:
            seen[hit.code] = seen.get(hit.code, 0) + 1
            if seen[hit.code] >= agree:
                return hit
    return None
