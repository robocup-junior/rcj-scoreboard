"""HTML URLs for the soccer app.

Mounted from ``rcj_scoreboard/urls.py`` under ``/t/<slug:slug>/`` as a
sibling of ``core.tournament_urls`` — both includes share the same
prefix and their pattern sets union.
"""

from django.urls import path, register_converter

from soccer import views


class MatchCodeConverter:
    """URL converter for match codes.

    Match codes are generated as ``{abbrev}#{stage_order}:{seq:02d}``
    (e.g. ``IR#1:03``), optionally with a ``:BYE`` suffix.  The ``#``
    and ``:`` characters are safe *within a URL path segment* (RFC 3986
    sub-delimiter / generic delimiter) but Django's built-in ``str``
    converter percent-encodes them during ``reverse()``.  This converter
    declares the full legal character set and preserves the raw string
    so reversal produces the human-readable form.
    """

    # Letters, digits, and the punctuation that appears in auto-generated
    # codes.  No spaces or slashes — codes never contain them.
    regex = r"[A-Za-z0-9#:._-]+"

    def to_python(self, value: str) -> str:
        return value

    def to_url(self, value: str) -> str:
        return value


register_converter(MatchCodeConverter, "match_code")

app_name = "soccer"

urlpatterns = [
    path(
        "matches/<match_code:code>/edit/",
        views.MatchEditView.as_view(),
        name="match_edit",
    ),
]
