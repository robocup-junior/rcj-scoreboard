"""Robot inspection photos: validate, strip metadata from the original, make a thumbnail.

The original keeps its pixels byte-for-byte (no re-encode); only metadata (EXIF/GPS, XMP,
IPTC, comments, PNG text/time chunks) is removed. The EXIF orientation is the one value
kept, as a minimal EXIF block holding nothing else, so the photo still displays upright.
"""

import io
import struct
import zlib
from contextlib import suppress
from pathlib import Path

from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import UploadedFile
from django.utils.text import get_valid_filename
from django.utils.translation import gettext as _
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
            _("Photo is too large (maximum %(size)s MB).")
            % {"size": ROBOT_PHOTO_MAX_BYTES // (1024 * 1024)}
        )
    try:
        upload.seek(0)
        with Image.open(upload) as opened:
            image_format = opened.format
            opened.verify()
    except Image.DecompressionBombError as exc:
        raise ValidationError(_("Photo has too many pixels.")) from exc
    except (OSError, ValueError, SyntaxError) as exc:
        raise ValidationError(_("Upload a valid image file.")) from exc
    finally:
        with suppress(AttributeError, OSError):
            upload.seek(0)
    if image_format not in ROBOT_PHOTO_FORMATS:
        raise ValidationError(_("Upload a JPEG, PNG or WebP photo."))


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


_ORIENTATION_TAG = 0x0112
_EXIF_ORIENTATION_BLOCK = (
    # Big-endian TIFF header, one IFD entry (Orientation, SHORT, count 1) and no next IFD.
    b"MM\x00*\x00\x00\x00\x08\x00\x01\x01\x12\x00\x03\x00\x00\x00\x01%b\x00\x00\x00\x00\x00\x00"
)


def _orientation(data: bytes) -> int:
    try:
        with Image.open(io.BytesIO(data)) as image:
            value = image.getexif().get(_ORIENTATION_TAG, 1)
    except OSError, ValueError, SyntaxError, struct.error:
        return 1
    return value if isinstance(value, int) and 2 <= value <= 8 else 1


def _orientation_exif(orientation: int) -> bytes:
    return _EXIF_ORIENTATION_BLOCK % struct.pack(">H", orientation)


_JPEG_RST = range(0xD0, 0xD8)


def _strip_jpeg(data: bytes) -> bytes:
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")  # not translated
    orientation = _orientation(data)
    kept: list[bytes] = []
    pos, size, saw_end = 2, len(data), False
    while pos < size and not saw_end:
        if data[pos] != 0xFF:
            raise ValueError("bad JPEG marker")  # not translated
        while pos < size and data[pos] == 0xFF:
            pos += 1
        marker = data[pos]
        pos += 1
        if marker == 0xD9:  # EOI: anything after it (trailers, MPF images) is dropped
            kept.append(b"\xff\xd9")
            saw_end = True
            continue
        if marker == 0x01 or marker in _JPEG_RST:
            kept.append(bytes([0xFF, marker]))
            continue
        length = struct.unpack(">H", data[pos : pos + 2])[0]
        segment = data[pos + 2 : pos + length]
        if length < 2 or len(segment) != length - 2:
            raise ValueError("truncated JPEG segment")  # not translated
        pos += length
        keep = True
        if marker in (0xFE, 0xE1, 0xED, 0xEF) or 0xE3 <= marker <= 0xEC:
            keep = False  # COM, EXIF/XMP, IPTC and other application data
        elif marker == 0xE2 and not segment.startswith(b"ICC_PROFILE\x00"):
            keep = False  # MPF and other APP2 data; the colour profile stays
        if keep:
            kept.append(bytes([0xFF, marker]) + struct.pack(">H", length) + segment)
        if marker == 0xDA:  # entropy-coded data runs to the next real marker
            end = pos
            while end < size - 1 and not (
                data[end] == 0xFF
                and data[end + 1] not in (0x00, 0xFF)
                and data[end + 1] not in _JPEG_RST
            ):
                end += 1
            kept.append(data[pos:end])
            pos = end
    if not saw_end:
        raise ValueError("JPEG has no end marker")  # not translated
    if orientation > 1:
        exif = b"Exif\x00\x00" + _orientation_exif(orientation)
        # After a leading JFIF APP0 when there is one, else directly after SOI.
        head = 1 if kept and kept[0][:2] == b"\xff\xe0" else 0
        kept.insert(head, b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif)
    return b"\xff\xd8" + b"".join(kept)


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Everything not listed (tEXt, zTXt, iTXt, eXIf, tIME, unknown ancillary) is dropped.
_PNG_KEEP = frozenset(
    {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT"}
    | {b"bKGD", b"hIST", b"pHYs", b"sPLT", b"acTL", b"fcTL", b"fdAT", b"cICP", b"mDCV", b"cLLI"}
)


def _png_chunk(kind: bytes, body: bytes) -> bytes:
    crc = zlib.crc32(kind + body) & 0xFFFFFFFF
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)


def _strip_png(data: bytes) -> bytes:
    if data[:8] != _PNG_SIGNATURE:
        raise ValueError("not a PNG")  # not translated
    orientation = _orientation(data)
    out = [_PNG_SIGNATURE]
    pos, size, saw_end, exif_added = 8, len(data), False, orientation <= 1
    while pos + 8 <= size and not saw_end:
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        end = pos + 12 + length
        if end > size:
            raise ValueError("truncated PNG chunk")  # not translated
        if kind == b"IDAT" and not exif_added:
            out.append(_png_chunk(b"eXIf", _orientation_exif(orientation)))
            exif_added = True
        if kind in _PNG_KEEP:
            out.append(data[pos:end])
        saw_end = kind == b"IEND"
        pos = end
    if not saw_end:
        raise ValueError("PNG has no IEND")  # not translated
    return b"".join(out)


_WEBP_KEEP = frozenset({b"VP8X", b"VP8 ", b"VP8L", b"ALPH", b"ANIM", b"ANMF", b"ICCP"})


def _strip_webp(data: bytes) -> bytes:
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("not a WebP")  # not translated
    orientation = _orientation(data)
    riff_end = min(len(data), 8 + struct.unpack("<I", data[4:8])[0])
    chunks: list[tuple[bytes, bytes]] = []
    pos = 12
    while pos + 8 <= riff_end:
        kind, length = struct.unpack("<4sI", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + length]
        if len(body) != length:
            raise ValueError("truncated WebP chunk")  # not translated
        if kind in _WEBP_KEEP:
            chunks.append((kind, body))
        pos += 8 + length + (length & 1)
    if chunks and chunks[0][0] == b"VP8X" and len(chunks[0][1]) >= 10:
        flags = chunks[0][1][0] & ~0x0C  # clear the EXIF and XMP flags
        if orientation > 1:
            flags |= 0x08
            chunks.append((b"EXIF", _orientation_exif(orientation)))
        chunks[0] = (b"VP8X", bytes([flags]) + chunks[0][1][1:])
    body = b"WEBP" + b"".join(
        kind + struct.pack("<I", len(chunk)) + chunk + (b"\x00" if len(chunk) & 1 else b"")
        for kind, chunk in chunks
    )
    return b"RIFF" + struct.pack("<I", len(body)) + body


def strip_metadata(data: bytes) -> bytes:
    """``data`` without EXIF/GPS/XMP/IPTC/text metadata; the pixel data is not re-encoded.

    Keeps only the orientation (as a minimal EXIF block) and the colour profile.
    Idempotent: already-stripped bytes come back unchanged. Raises ``ValueError``
    for anything that is not a well-formed JPEG, PNG or WebP container.
    """
    try:
        if data[:2] == b"\xff\xd8":
            return _strip_jpeg(data)
        if data[:8] == _PNG_SIGNATURE:
            return _strip_png(data)
        if data[:4] == b"RIFF":
            return _strip_webp(data)
    except (struct.error, IndexError) as exc:
        raise ValueError("malformed image container") from exc  # not translated
    raise ValueError("unsupported image format")  # not translated
