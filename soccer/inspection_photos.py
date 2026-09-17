"""Normalise robot inspection photo uploads to bounded RGB JPEGs."""

import io
from contextlib import suppress
from pathlib import Path

from django.core.exceptions import SuspiciousFileOperation
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.utils.text import get_valid_filename
from PIL import Image, ImageOps

ROBOT_PHOTO_MAX_EDGE = 1920
ROBOT_PHOTO_JPEG_QUALITY = 80


def _jpg_name(original_name: str | None) -> str:
    stem = Path(original_name or "robot-photo").stem or "robot-photo"
    # An emoji-only stem sanitises to empty and raises; that must not fail the upload.
    try:
        safe_stem = get_valid_filename(stem) or "robot-photo"
    except SuspiciousFileOperation:
        safe_stem = "robot-photo"
    return f"{safe_stem}.jpg"


def normalize_robot_photo_upload(image: UploadedFile) -> SimpleUploadedFile:
    """Bounded, EXIF-transposed RGB JPEG for ``RobotPhoto.image``; PIL errors propagate."""
    try:
        image.seek(0)
        with Image.open(image) as opened:
            normalized = ImageOps.exif_transpose(opened)
            normalized.thumbnail(
                (ROBOT_PHOTO_MAX_EDGE, ROBOT_PHOTO_MAX_EDGE), Image.Resampling.LANCZOS
            )
            if normalized.mode == "P":
                # Palette transparency lives in a tRNS chunk, not an A band.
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
            normalized.save(output, format="JPEG", quality=ROBOT_PHOTO_JPEG_QUALITY, optimize=True)
    finally:
        with suppress(AttributeError, OSError):
            image.seek(0)
    return SimpleUploadedFile(_jpg_name(image.name), output.getvalue(), content_type="image/jpeg")
