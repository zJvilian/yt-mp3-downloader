"""Center-crop embedded front covers without touching audio or unrelated pictures."""

from io import BytesIO

from mutagen.id3 import PictureType
from PIL import Image, ImageOps


def valid_catalog_jpeg(data):
    """Keep the original thumbnail if a catalog response cannot be decoded."""
    try:
        with Image.open(BytesIO(data), formats=["JPEG"]) as image:
            if max(image.size) > 4096:
                return False
            image.load()
            return True
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def square_covers(tags, *, preview=False):
    """Report each rectangular cover and optionally crop it in memory."""
    crops = []
    for picture in tags.getall("APIC"):
        # Some encoders mark the thumbnail as 'other' instead of 'front cover'.
        if picture.type not in (PictureType.COVER_FRONT, PictureType.OTHER):
            continue
        try:
            image = Image.open(BytesIO(picture.data))
        except (OSError, ValueError, Image.DecompressionBombError):
            continue  # Keep unrecognized legacy attachments intact.
        with image:
            width, height = image.size
            if width == height:
                continue
            side = min(width, height)
            crops.append({"width": width, "height": height, "side": side})
            if preview:
                continue

            left, top = (width - side) // 2, (height - side) // 2
            square = image.crop((left, top, left + side, top + side))
            ImageOps.exif_transpose(square, in_place=True)
            output = BytesIO()
            if image.format == "JPEG":
                square.save(output, "JPEG", quality=95, subsampling=0)
                picture.mime = "image/jpeg"
            else:
                square.save(output, "PNG")
                picture.mime = "image/png"
            picture.data = output.getvalue()
    return crops
