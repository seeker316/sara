"""Uploaded files: tell photos from PDFs by their first bytes, and turn PDF pages into images.

The file name and the type the browser claims are ignored: a bill saved as "invoice.jpg" that is
really a PDF still works. PDF pages are rendered on this machine (PDFium, the engine in Chrome),
so any AI model can read them; the PDF's own text, when it has some, goes along with them.
"""

from dataclasses import dataclass, field
from io import BytesIO
from typing import Optional

import pypdfium2 as pdfium

from app.ai.base import ImageInput
from app.ai.images import ImageError

PDF = "application/pdf"
_HEIC_BRANDS = (b"ftypheic", b"ftypheix", b"ftyphevc", b"ftypmif1", b"ftypmsf1")


class DocumentError(ImageError):
    """A file that can't be read (shown to the user as a 422)."""


def sniff(data: bytes) -> Optional[str]:
    """The real type of an upload from its first bytes, or None if unknown."""
    if b"%PDF-" in data[:1024]:  # PDF readers accept junk before the header
        return PDF
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] in _HEIC_BRANDS:
        return "image/heic"
    return None


def is_pdf(data: bytes) -> bool:
    return sniff(data) == PDF


def file_extension(media_type: Optional[str]) -> str:
    return {PDF: ".pdf", "image/png": ".png", "image/webp": ".webp"}.get(media_type or "", ".jpg")


def check_image(data: bytes) -> None:
    """Refuse formats we know we can't read, with a hint instead of a vague error."""
    if sniff(data) == "image/heic":
        raise DocumentError("HEIC photos (iPhone default) can't be read yet: share the photo as JPEG, "
                            "or set Settings > Camera > Formats > Most Compatible")


@dataclass
class PdfPages:
    images: list[ImageInput]
    texts: list[str]  # the text of each rendered page, "" when it has none (a scan)
    total_pages: int
    warnings: list[str] = field(default_factory=list)


def has_text(text: str, minimum: int = 20) -> bool:
    """Whether a page has real text, not just a stray character or two (scans have none)."""
    return sum(ch.isalnum() for ch in text) >= minimum


def pdf_pages(data: bytes, max_pages: int = 6, max_side: int = 2000, quality: int = 88) -> PdfPages:
    """Render the first `max_pages` pages to JPEG (longest side about `max_side`) and read their text."""
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        if "password" in str(exc).lower():
            raise DocumentError("This PDF is password-protected: open it and save or print a copy "
                                "without the password") from exc
        raise DocumentError("Not a readable PDF") from exc
    try:
        total = len(document)
        if total == 0:
            raise DocumentError("This PDF has no pages")
        images, texts = [], []
        for index in range(min(total, max_pages)):
            page = document[index]
            try:
                width, height = page.get_size()  # points, 1/72 inch
                scale = min(max_side / max(width, height, 1), 4.0)
                bitmap = page.render(scale=scale)
                image = bitmap.to_pil().convert("RGB")
                out = BytesIO()
                image.save(out, format="JPEG", quality=quality)
                images.append(ImageInput(data=out.getvalue(), mime_type="image/jpeg"))
                textpage = page.get_textpage()
                texts.append(textpage.get_text_bounded().replace("\r\n", "\n").strip())
                textpage.close()
            finally:
                page.close()
    finally:
        document.close()
    warnings = []
    if total > max_pages:
        warnings.append(f"Only the first {max_pages} of {total} PDF pages were read")
    return PdfPages(images=images, texts=texts, total_pages=total, warnings=warnings)


def render_page(data: bytes, page: int, max_side: int = 1600) -> bytes:
    """One PDF page as a JPEG, for showing a PDF bill on screens that can't open PDFs."""
    try:
        document = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        raise DocumentError("Not a readable PDF") from exc
    try:
        if not 1 <= page <= len(document):
            raise DocumentError(f"This PDF has {len(document)} page(s)")
        pdf_page = document[page - 1]
        width, height = pdf_page.get_size()
        image = pdf_page.render(scale=min(max_side / max(width, height, 1), 4.0)).to_pil().convert("RGB")
        pdf_page.close()
    finally:
        document.close()
    out = BytesIO()
    image.save(out, format="JPEG", quality=85)
    return out.getvalue()
