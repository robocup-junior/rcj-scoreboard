"""Image normalization helpers for robot inspection photos."""

import io
from contextlib import suppress
from pathlib import Path

from django.core.exceptions import SuspiciousFileOperation
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.utils.text import get_valid_filename
from PIL import Image, ImageOps, UnidentifiedImageError

ROBOT_PHOTO_MAX_EDGE = 1920
ROBOT_PHOTO_JPEG_QUALITY = 80


def _jpg_name(original_name: str | None) -> str:
    stem = Path(original_name or "robot-photo").stem or "robot-photo"
    # get_valid_filename raises SuspiciousFileOperation (not OSError) when a
    # stem sanitizes to empty (emoji-only, whitespace-only); such names must
    # not fail an otherwise-valid upload, so fall back to a fixed stem.
    try:
        safe_stem = get_valid_filename(stem) or "robot-photo"
    except SuspiciousFileOperation:
        safe_stem = "robot-photo"
    return f"{safe_stem}.jpg"


def normalize_robot_photo_upload(image: UploadedFile) -> SimpleUploadedFile:
    """Return a bounded JPEG upload for storage as ``RobotPhoto.image``.

    Pixel-level normalization: max dimensions, EXIF orientation, RGB JPEG output,
    and filename/format consistency.
    """
    try:
        image.seek(0)
        with Image.open(image) as opened:
            normalized = ImageOps.exif_transpose(opened)
            normalized.thumbnail(
                (ROBOT_PHOTO_MAX_EDGE, ROBOT_PHOTO_MAX_EDGE),
                Image.Resampling.LANCZOS,
            )
            if normalized.mode == "P":
                # Palette images carry transparency in a tRNS chunk, not an
                # ``A`` band, so promote to RGBA first; otherwise the branch
                # below drops transparency via convert("RGB") and the white
                # background it builds goes unused.
                normalized = normalized.convert("RGBA")
            if normalized.mode not in {"RGB", "L"}:
                background = Image.new("RGB", normalized.size, "white")
                if "A" in normalized.getbands():
                    background.paste(normalized, mask=normalized.getchannel("A"))
                    normalized = background
                else:
                    normalized = normalized.convert("RGB")
            elif normalized.mode == "L":
                normalized = normalized.convert("RGB")
            else:
                normalized = normalized.copy()
            output = io.BytesIO()
            normalized.save(
                output,
                format="JPEG",
                quality=ROBOT_PHOTO_JPEG_QUALITY,
                optimize=True,
            )
    except (
        OSError,
        UnidentifiedImageError,
        ValueError,
    ):
        # No seek here: the finally block already rewinds under suppress.
        raise
    finally:
        with suppress(AttributeError, OSError):
            image.seek(0)

    payload = output.getvalue()
    return SimpleUploadedFile(
        _jpg_name(image.name),
        payload,
        content_type="image/jpeg",
    )
