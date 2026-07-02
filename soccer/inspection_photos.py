"""Image normalization helpers for robot inspection photos."""

import io
from contextlib import suppress
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.utils.text import get_valid_filename
from PIL import Image, UnidentifiedImageError

ROBOT_PHOTO_MAX_EDGE = 1920
ROBOT_PHOTO_JPEG_QUALITY = 80


def _jpg_name(original_name: str | None) -> str:
    stem = Path(original_name or "robot-photo").stem or "robot-photo"
    return f"{get_valid_filename(stem) or 'robot-photo'}.jpg"


def normalize_robot_photo_upload(image: UploadedFile) -> SimpleUploadedFile:
    """Return a bounded JPEG upload for storage as ``RobotPhoto.image``.

    Pixel-level normalization: max dimensions, RGB JPEG output, and
    filename/format consistency. EXIF orientation is added in Task 2 after its
    own failing test.
    """
    try:
        image.seek(0)
        with Image.open(image) as opened:
            normalized = opened.copy()
            normalized.thumbnail(
                (ROBOT_PHOTO_MAX_EDGE, ROBOT_PHOTO_MAX_EDGE),
                Image.Resampling.LANCZOS,
            )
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
        image.seek(0)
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
