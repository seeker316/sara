"""Prepare photos for AI models: fix phone rotation, shrink, and re-encode as JPEG.

The original file is kept unchanged elsewhere (training archive, step 3); only the copy sent
to the model is shrunk, which cuts upload time and token cost.
"""

from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from app.ai.base import ImageInput


class ImageError(ValueError):
    pass


def prepare_image(data: bytes, max_side: int = 2000, quality: int = 88) -> ImageInput:
    try:
        with Image.open(BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image)  # photos taken sideways on a phone
            image = image.convert("RGB")
            image.thumbnail((max_side, max_side))
            out = BytesIO()
            image.save(out, format="JPEG", quality=quality)
    except (UnidentifiedImageError, OSError) as exc:
        raise ImageError("Not a readable image (use JPEG or PNG)") from exc
    return ImageInput(data=out.getvalue(), mime_type="image/jpeg")
