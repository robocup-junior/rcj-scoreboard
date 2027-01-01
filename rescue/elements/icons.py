"""The small built-in icon set of the type form (spec D61): the form offers these as a grid of
buttons, and the chosen one is stored in the type as ``{"kind": "svg", "value": <the markup>}`` (so a
map file needs nothing from this module). They draw in ``currentColor`` on a 24 x 24 box."""

from __future__ import annotations

from urllib.parse import quote

from django.utils.html import format_html

from rescue.elements.icons_upload import sanitize_svg

_HEAD = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="100%" height="100%" fill="currentColor">'

#: key -> (label, the shapes inside the svg).
_SHAPES = {
    "flag": ("Flag", '<path d="M6 3h2v18H6z"/><path d="M8 4h11l-3 4 3 4H8z"/>'),
    "triangle": ("Triangle", '<path d="M12 3l10 18H2z"/>'),
    "circle": ("Circle", '<circle cx="12" cy="12" r="9"/>'),
    "square": ("Square", '<rect x="4" y="4" width="16" height="16"/>'),
    "diamond": ("Diamond", '<path d="M12 2l10 10-10 10L2 12z"/>'),
    "star": ("Star", '<path d="M12 2l3 7 7 .6-5.3 4.7L18.5 22 12 18l-6.5 4 1.8-7.7L2 9.6 9 9z"/>'),
    "cross": ("Cross", '<path d="M9 3h6v6h6v6h-6v6H9v-6H3V9h6z"/>'),
    "arrow": ("Arrow", '<path d="M12 2l9 10h-6v10H9V12H3z"/>'),
    "ramp": ("Ramp", '<path d="M2 20V8l20 12z"/>'),
    "bump": ("Bump", '<path d="M2 20a10 10 0 0 1 20 0z"/>'),
    "stairs": ("Stairs", '<path d="M3 21v-5h5v-5h5V6h5v15z"/>'),
    "bolt": ("Bolt", '<path d="M13 2L4 14h6l-1 8 9-12h-6z"/>'),
}

#: key -> the full svg, in the order the form lists them.
#: Canonical (as :func:`rescue.elements.icons_upload.sanitize_svg` writes them), so a stored one
#: sanitises to itself and :func:`key_of` still finds it.
#: key -> (label, face colour, mouth): the victims' faces paint themselves (no ``currentColor``), so
#: an option that has one is drawn as it is, without a disc round it.
_FACES = {
    "face_sad": ("Sad face", "#fca5a5", "M-6 7Q0 0 6 7"),
    "face_neutral": ("Neutral face", "#fde68a", "M-6 5H6"),
    "face_happy": ("Happy face", "#bbf7d0", "M-6 3Q0 10 6 3"),
}


def _face(colour: str, mouth: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-15 -15 30 30">'
        f'<circle r="14" fill="{colour}" stroke="#1f2937" stroke-width="1.4"/>'
        '<circle cx="-4.5" cy="-4" r="1.7" fill="#1f2937"/>'
        '<circle cx="4.5" cy="-4" r="1.7" fill="#1f2937"/>'
        f'<path d="{mouth}" fill="none" stroke="#1f2937" stroke-width="1.6" '
        'stroke-linecap="round"/></svg>'
    )


ICONS: dict[str, str] = {
    **{k: sanitize_svg(f"{_HEAD}{shape}</svg>") for k, (_label, shape) in _SHAPES.items()},
    **{k: sanitize_svg(_face(colour, mouth)) for k, (_label, colour, mouth) in _FACES.items()},
}
LABELS: dict[str, str] = {k: v[0] for k, v in {**_SHAPES, **_FACES}.items()}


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
