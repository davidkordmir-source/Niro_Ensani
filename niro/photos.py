"""Decode personnel photos consistently on Linux and in the Windows installer."""

from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageOps

# Portraits are displayed at a small size and do not need an unbounded decode.
MAX_PHOTO_PIXELS = 65_000_000


@lru_cache(maxsize=1)
def photo_extensions():
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener(thumbnails=False)
    except (ImportError, OSError):
        pass
    return frozenset(Image.registered_extensions())


def is_photo(path):
    if path.suffix.casefold() in photo_extensions():
        return True
    # Some image files have no extension or are named with an incorrect one.
    try:
        with Image.open(path):
            return True
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


def portrait_bytes(path):
    """Return a display-ready PNG, oriented by EXIF and without source metadata."""
    photo_extensions()
    try:
        with Image.open(path) as source:
            if source.width * source.height > MAX_PHOTO_PIXELS:
                return None
            source.seek(0)
            source.draft("RGB", (640, 840))
            image = ImageOps.exif_transpose(source)
            image.thumbnail((320, 420), Image.Resampling.LANCZOS)
            portrait = image.convert("RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB")
            portrait.info.clear()
            output = BytesIO()
            portrait.save(output, "PNG")
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, RuntimeError, Image.DecompressionBombError):
        return None
