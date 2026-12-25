"""Serving an uploaded document file: as a download, or inline when the browser can show it
safely (a PDF, a video, a picture)."""

import mimetypes
import re

from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404
from django.utils.http import content_disposition_header
from django.views.generic import View

from core.mixins import TournamentScopedMixin
from documents.models import SubmissionImage

#: The only Content-Types shown in the browser: PDFs, videos and the pictures a browser draws
#: safely. Anything else (zips, HTML, SVG, ...) is only ever a download.
_INLINE_TYPES = frozenset(
    {
        "application/pdf",
        "video/mp4",
        "video/webm",
        "video/quicktime",
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
    }
)


def inline_type(stored_name):
    """The Content-Type to show the file ``stored_name`` with, guessed from its name; ``None``
    when it is not on the inline allowlist."""
    guessed, encoding = mimetypes.guess_type(stored_name)
    return guessed if guessed in _INLINE_TYPES and encoding is None else None


def file_kind(name):
    """How a page shows the file ``name``: ``"image"``, ``"video"``, ``"pdf"`` or ``""`` (a
    download link only)."""
    content_type = inline_type(name)
    if content_type is None:
        return ""
    return "pdf" if content_type == "application/pdf" else content_type.split("/")[0]


def open_or_404(stored):
    """The stored file (a model's file field) open for reading; a 404 when storage lost it."""
    try:
        return stored.open("rb")
    except FileNotFoundError as exc:
        raise Http404("The file is missing from storage.") from exc


def serve_file(request, file, name, original_name):
    """``file`` (open, stored as ``name``) as the response to ``request``: inline with
    ``?inline=1`` when its type is on the allowlist, else a download."""
    content_type = inline_type(name)
    if request.GET.get("inline") != "1" or content_type is None:
        response = FileResponse(file, filename=original_name, as_attachment=True)
    else:
        response = _ranged_inline(request, file, content_type, original_name)
        response["X-Frame-Options"] = "SAMEORIGIN"  # the review page embeds it
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _parse_range(header, size):
    """``(first, last)`` of a single ``bytes=`` range inside ``size``; ``None`` when the header is
    absent, malformed, multi-range or inverted (the whole file is sent, RFC 9110); ``False``
    when unsatisfiable."""
    match = re.fullmatch(r"bytes=(\d{0,15})-(\d{0,15})", header or "")
    if not match or match.groups() == ("", ""):
        return None
    start, end = match.groups()
    if not start:  # the last N bytes
        length = int(end)
        return (max(size - length, 0), size - 1) if length and size else False
    first = int(start)
    if end and int(end) < first:
        return None
    last = min(int(end), size - 1) if end else size - 1
    return (first, last) if first < size else False


def _ranged_inline(request, file, content_type, filename):
    """``file`` shown inline, honouring one HTTP Range (video players seek with it)."""
    size = file.size
    span = _parse_range(request.headers.get("Range"), size)
    if span is False:
        file.close()
        response = HttpResponse(status=416)
        response["Content-Range"] = f"bytes */{size}"
        return response
    if span is None:
        response = FileResponse(file, content_type=content_type)
    else:
        first, last = span
        file.seek(first)
        response = StreamingHttpResponse(
            _Slice(file, last - first + 1), status=206, content_type=content_type
        )
        response["Content-Length"] = last - first + 1
        response["Content-Range"] = f"bytes {first}-{last}/{size}"
    response["Content-Disposition"] = content_disposition_header(False, filename)
    response["Accept-Ranges"] = "bytes"
    return response


class _Slice:
    """``remaining`` bytes of ``file`` from its position, in chunks; ``close`` (called by the
    response, also for HEAD where nothing is iterated) closes the file."""

    def __init__(self, file, remaining, chunk=64 * 1024):
        self.file, self.remaining, self.chunk = file, remaining, chunk

    def __iter__(self):
        while self.remaining > 0 and (data := self.file.read(min(self.chunk, self.remaining))):
            self.remaining -= len(data)
            yield data

    def close(self):
        self.file.close()


class AnswerImageView(TournamentScopedMixin, View):
    """Serve one inline answer image by its unguessable ``access_key``.

    The same stored answer HTML is shown to the team, hosts and reviewers (reviewers may have no
    tournament membership), so the URL itself is the capability: no session/visibility gate. A
    direct MEDIA_URL link would not work in production (no media route outside DEBUG). The key
    must belong to an image in this URL's tournament; anything else 404s."""

    def get(self, request, *args, **kwargs):
        image = get_object_or_404(
            SubmissionImage,
            access_key=kwargs["key"],
            submission__team__league__tournament=self.tournament,
        )
        return FileResponse(open_or_404(image.file))
