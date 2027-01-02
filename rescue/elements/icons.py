"""The small built-in icon set of the type form (spec D61): the form offers these as a grid of
buttons, and the chosen one is stored in the type as ``{"kind": "svg", "value": <the markup>}`` (so a
map file needs nothing from this module). They draw in ``currentColor`` on a 24 x 24 box."""

from __future__ import annotations

from urllib.parse import quote

from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from rescue.elements.icons_upload import sanitize_svg

_HEAD = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="100%" height="100%" fill="currentColor">'

#: key -> (label, the shapes inside the svg).
_SHAPES = {
    "flag": (_("Flag"), '<path d="M6 3h2v18H6z"/><path d="M8 4h11l-3 4 3 4H8z"/>'),
    "triangle": (_("Triangle"), '<path d="M12 3l10 18H2z"/>'),
    "circle": (_("Circle"), '<circle cx="12" cy="12" r="9"/>'),
    "square": (_("Square"), '<rect x="4" y="4" width="16" height="16"/>'),
    "diamond": (_("Diamond"), '<path d="M12 2l10 10-10 10L2 12z"/>'),
    "star": (
        _("Star"),
        '<path d="M12 2l3 7 7 .6-5.3 4.7L18.5 22 12 18l-6.5 4 1.8-7.7L2 9.6 9 9z"/>',
    ),
    "cross": (_("Cross"), '<path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z"/>'),
    "arrow": (_("Arrow"), '<path d="M12 2l9 10h-6v10H9V12H3z"/>'),
    "ramp": (_("Ramp"), '<path d="M2 20V8l20 12z"/>'),
    "bump": (_("Bump"), '<path d="M2 20a10 10 0 0 1 20 0z"/>'),
    "stairs": (_("Stairs"), '<path d="M3 21v-5h5v-5h5V6h5v15z"/>'),
    "bolt": (_("Bolt"), '<path d="M13 2L4 14h6l-1 8 9-12h-6z"/>'),
}

#: key -> the full svg, in the order the form lists them.
#: Canonical (as :func:`rescue.elements.icons_upload.sanitize_svg` writes them), so a stored one
#: sanitises to itself and :func:`key_of` still finds it.
ICONS: dict[str, str] = {
    k: sanitize_svg(f"{_HEAD}{shape}</svg>") for k, (_label, shape) in _SHAPES.items()
}
LABELS: dict[str, str] = {k: label for k, (label, _shape) in _SHAPES.items()}


def key_of(svg: str) -> str | None:
    """The key of the built-in icon whose markup is ``svg`` (None: another svg or none)."""
    return next((k for k, v in ICONS.items() if v == svg), None)


def data_uri(icon: dict, colour: str = "#ffffff") -> str:
    """The icon as a ``src`` an ``<img>`` shows (an image never runs script or loads anything): a
    png as it is, an svg with its ``currentColor`` painted ``colour``."""
    if icon["kind"] == "png":
        return icon["value"]
    svg = icon["value"].replace("currentColor", colour)
    return "data:image/svg+xml;charset=utf-8," + quote(svg, safe="")


def img(icon: dict, colour: str = "#ffffff"):
    """The ``<img>`` of an svg or png icon, as safe markup."""
    return format_html('<img src="{}" alt="" width="100%" height="100%">', data_uri(icon, colour))
