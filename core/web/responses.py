"""Responses that several apps send alike."""

from django.http import HttpResponse
from django.utils.http import content_disposition_header


def attachment(content, content_type: str, filename: str) -> HttpResponse:
    """``content`` as a download. ``filename`` may hold names people typed: quotes, line breaks and
    non-ASCII letters in it cannot break the header."""
    return HttpResponse(
        content,
        content_type=content_type,
        headers={"Content-Disposition": content_disposition_header(True, filename)},
    )
