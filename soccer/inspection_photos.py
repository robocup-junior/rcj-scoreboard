"""Robot inspection photos: validate the original (stored unchanged) and make a thumbnail."""

import io
from contextlib import suppress
from pathlib import Path

from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile
from django.utils.text import get_valid_filename
from PIL import Image, ImageOps

#: The app-level upload limit. The reverse proxy allows 25 MB on the photo route (docs/deploy.md).
ROBOT_PHOTO_MAX_BYTES = 20 * 1024 * 1024
ROBOT_PHOTO_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})
ROBOT_PHOTO_THUMB_EDGE = 480
ROBOT_PHOTO_THUMB_QUALITY = 80


def _jpg_name(original_name: str | None) -> str:
    stem = Path(original_name or "robot-photo").stem or "robot-photo"
    # An emoji-only stem sanitises to empty and raises; that must not fail the upload.
    try:
        safe_stem = get_valid_filename(stem) or "robot-photo"
    except SuspiciousFileOperation:
        safe_stem = "robot-photo"
    return f"{safe_stem}.jpg"


def validate_original(upload: UploadedFile) -> None:
    """Raise ``ValidationError`` unless ``upload`` is a JPEG/PNG/WebP within the size limit.

    The bytes are not modified; the file pointer is rewound afterwards.
    """
    if upload.size > ROBOT_PHOTO_MAX_BYTES:
        raise ValidationError(
            f"Photo is too large (maximum {ROBOT_PHOTO_MAX_BYTES // (1024 * 1024)} MB)."
        )
    try:
        upload.seek(0)
        with Image.open(upload) as opened:
            image_format = opened.format
            opened.verify()
    except Image.DecompressionBombError as exc:
        raise ValidationError("Photo has too many pixels.") from exc
    except (OSError, ValueError, SyntaxError) as exc:
        raise ValidationError("Upload a valid image file.") from exc
    finally:
        with suppress(AttributeError, OSError):
            upload.seek(0)
    if image_format not in ROBOT_PHOTO_FORMATS:
        raise ValidationError("Upload a JPEG, PNG or WebP photo.")


def make_thumbnail(upload: UploadedFile) -> ContentFile:
    """A display thumbnail (JPEG, longest edge 480 px, EXIF-rotated); PIL errors propagate.

    This decodes the whole image, so it also rejects truncated files that
    ``verify()`` lets through. JPEGs use ``draft`` so a 50-200 MP photo decodes
    at a fraction of its size.
    """
    try:
        upload.seek(0)
        with Image.open(upload) as opened:
            if opened.format == "JPEG":
                opened.draft("RGB", (ROBOT_PHOTO_THUMB_EDGE * 2, ROBOT_PHOTO_THUMB_EDGE * 2))
            thumb = ImageOps.exif_transpose(opened)
            thumb.thumbnail(
                (ROBOT_PHOTO_THUMB_EDGE, ROBOT_PHOTO_THUMB_EDGE), Image.Resampling.LANCZOS
            )
            if thumb.mode == "P":
                # Palette transparency lives in a tRNS chunk, not an A band.
                thumb = thumb.convert("RGBA")
            if "A" in thumb.getbands():
                background = Image.new("RGB", thumb.size, "white")
                background.paste(thumb, mask=thumb.getchannel("A"))
                thumb = background
            else:
                thumb = thumb.convert("RGB")
            output = io.BytesIO()
            thumb.save(output, format="JPEG", quality=ROBOT_PHOTO_THUMB_QUALITY, optimize=True)
    finally:
        with suppress(AttributeError, OSError):
            upload.seek(0)
    return ContentFile(output.getvalue(), name=_jpg_name(getattr(upload, "name", None)))
