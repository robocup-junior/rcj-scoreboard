"""The shapes of a tile design: coloured lines and filled areas on a 300 mm square, stored as data,
never a bitmap (Round 8, D67).

A design's ``shapes`` is a list of

``{"kind": "pen" | "polyline" | "line" | "arc" | "area", "colour": "#hex", "width": mm, "points": [[x, y], ...]}``

and the green marker ``{"kind": "marker", "colour": "#00a551", "points": [[x, y]], "angle": 0 <= degrees < 360}``
(a 25 mm square centred on the point, rules 3.6, turned by ``angle`` so its sides lie along the line it sits
beside; ``angle`` is also the way the robot heads when it passes it: 0 right, 90 down, 180 left, 270 up, y
grows downwards). Points are millimetres from the top left
corner. A ``line`` has two points, an ``arc`` three (its start, a point on it, its end: a circle arc
through them), a ``polyline`` or ``pen`` two or more (a pen is a freehand polyline), an ``area`` three
or more (a filled polygon; ``width`` is its outline, 0 for none). ``colour`` is any ``#rrggbb`` (the
editor offers the named :data:`COLOURS` and a custom picker; it is stored in lowercase). Colours are only
the picture, with two exceptions: a marker is always green, and a white line is paint, not a track. Every
other line (black, a coloured one, any custom colour) is a track the robot follows (:func:`is_track`). :func:`canonical_shapes` checks
and normalizes a list (or says in one plain sentence what is wrong); :func:`to_svg` draws it for the
library page and the editor's preview.
"""

from __future__ import annotations

import math
import re

from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

SIZE_MM = 300
LINE_KINDS = ("pen", "polyline", "line", "arc")
KINDS = (*LINE_KINDS, "area")
MARKER = "marker"
MARKER_MM = 25
MARKER_GREEN = "#00a551"
BLACK, WHITE = "#000000", "#ffffff"
#: The named colours the editor offers as swatches; a custom colour is any other ``#rrggbb``.
COLOURS = {
    "black": BLACK,
    "green": MARKER_GREEN,
    "silver": "#9ca3af",
    "red": "#d62828",
    "white": WHITE,
    "blue": "#1d4ed8",
    "yellow": "#facc15",
}
HEX_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
MAX_MARKERS = 16
WIDTH_MM = (1, 60)
MAX_SHAPES = 500
MAX_POINTS = 500
EMPTY: list = []


class DrawingError(ValueError):
    """The drawing is not one this code can use; the message is a plain sentence."""


def _number(value, message: str):
    """``value`` rounded; ``message``: what to say of one that is no number (marked, translated here)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise DrawingError(_(message))
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def _point(raw) -> list:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise DrawingError(_("a point is a pair of numbers, x and y."))
    x, y = (_number(v, gettext_noop("a coordinate must be a number.")) for v in raw)
    if not (0 <= x <= SIZE_MM and 0 <= y <= SIZE_MM):
        raise DrawingError(_("a point lies outside the %(size)s mm tile.") % {"size": SIZE_MM})
    return [x, y]


def _circle(a, b, c):
    """Centre and radius of the circle through three points, or None when they are in a line."""
    d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
    if abs(d) < 1e-9:
        return None
    sa, sb, sc = (p[0] ** 2 + p[1] ** 2 for p in (a, b, c))
    ux = (sa * (b[1] - c[1]) + sb * (c[1] - a[1]) + sc * (a[1] - b[1])) / d
    uy = (sa * (c[0] - b[0]) + sb * (a[0] - c[0]) + sc * (b[0] - a[0])) / d
    return ux, uy, math.hypot(a[0] - ux, a[1] - uy)


def _colour(raw, default: str) -> str:
    colour = default if raw is None else raw
    if not isinstance(colour, str) or not HEX_COLOUR.fullmatch(colour):
        raise DrawingError(_("the colour must be a hex colour such as #d62828."))
    return colour.lower()


def marker_corners(shape: dict) -> list[tuple[float, float]]:
    """The four corners of a marker, the square turned by its ``angle`` about its centre."""
    half = MARKER_MM / 2
    x, y = shape["points"][0]
    cos, sin = (math.cos(math.radians(shape["angle"])), math.sin(math.radians(shape["angle"])))
    return [
        (x + u * cos - v * sin, y + u * sin + v * cos)
        for u, v in ((-half, -half), (half, -half), (half, half), (-half, half))
    ]


def _marker(raw) -> dict:
    points = raw.get("points")
    if not isinstance(points, (list, tuple)) or len(points) != 1:
        raise DrawingError(_("a marker has one point."))
    angle = _number(raw.get("angle"), gettext_noop("the angle must be a number."))
    if not 0 <= angle < 360:
        raise DrawingError(_("the angle of a marker is from 0 up to 360 degrees."))
    if _colour(raw.get("colour"), MARKER_GREEN) != MARKER_GREEN:
        raise DrawingError(_("a marker is green."))
    return {
        "kind": MARKER,
        "colour": MARKER_GREEN,
        "points": [_point(points[0])],
        "angle": angle,
    }


def _shape(raw: dict) -> dict:
    """One shape; an error does not say which (:func:`canonical_shapes` does)."""
    kind = raw.get("kind")
    if kind == MARKER:
        return _marker(raw)
    if kind not in KINDS:
        raise DrawingError(_("its kind must be pen, polyline, line, arc, area or marker."))
    colour = _colour(raw.get("colour"), BLACK)
    low = 0 if kind == "area" else WIDTH_MM[0]
    width = _number(
        0 if raw.get("width") is None and kind == "area" else raw.get("width"),
        gettext_noop("the width must be a number."),
    )
    if not low <= width <= WIDTH_MM[1]:
        raise DrawingError(
            _("the width must be %(low)s to %(high)s mm.") % {"low": low, "high": WIDTH_MM[1]}
        )
    points = raw.get("points")
    if not isinstance(points, (list, tuple)) or len(points) > MAX_POINTS:
        raise DrawingError(
            _("it needs a list of at most %(limit)s points.") % {"limit": MAX_POINTS}
        )
    points = [_point(p) for p in points]
    if kind == "line" and len(points) != 2:
        raise DrawingError(_("a line has 2 points."))
    if kind == "arc" and len(points) != 3:
        raise DrawingError(_("a arc has 3 points."))
    if kind == "polyline" and len(points) < 2:
        raise DrawingError(_("a polyline has at least 2 points."))
    if kind == "pen" and len(points) < 2:
        raise DrawingError(_("a pen has at least 2 points."))
    if kind == "area" and len(points) < 3:
        raise DrawingError(_("an area has at least 3 points."))
    if kind == "line" and points[0] == points[1]:
        raise DrawingError(_("a line needs two different points."))
    if kind == "arc" and _circle(*points) is None:
        raise DrawingError(_("an arc needs three points that are not in a straight line."))
    return {"kind": kind, "colour": colour, "width": width, "points": points}


def canonical_shapes(data) -> list[dict]:
    """``data`` as a list of shapes with numbers rounded to 0.01 mm, or :class:`DrawingError`."""
    if not isinstance(data, (list, tuple)) or len(data) > MAX_SHAPES:
        raise DrawingError(
            _("A design has a list of at most %(limit)s shapes.") % {"limit": MAX_SHAPES}
        )
    out = []
    for i, raw in enumerate(data, 1):
        if not isinstance(raw, dict):
            raise DrawingError(_("Shape %(number)s is not an object.") % {"number": i})
        try:
            out.append(_shape(raw))
        except DrawingError as error:
            raise DrawingError(
                _("Shape %(number)s: %(problem)s") % {"number": i, "problem": error}
            ) from None
    if sum(s["kind"] == MARKER for s in out) > MAX_MARKERS:
        raise DrawingError(_("A design has at most %(limit)s markers.") % {"limit": MAX_MARKERS})
    return out


def is_track(shape: dict) -> bool:
    """Whether ``shape`` is a line the robot follows: a line kind that is not white."""
    return shape["kind"] in LINE_KINDS and shape.get("colour", BLACK) != WHITE


def _turn(a, b, c) -> bool:
    """True when the arc a -> b -> c turns the way an SVG sweep flag 1 does (y grows downwards)."""
    return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) > 0


def flatten(shape: dict, step: float = 3.0) -> list:
    """The points of a canonical line or area shape as a polyline: an arc is cut into chords of
    about ``step`` mm. Not for a marker."""
    pts = shape["points"]
    if shape["kind"] != "arc":
        return pts
    a, b, c = pts
    cx, cy, r = _circle(a, b, c)
    clockwise = _turn(a, b, c)
    start = math.atan2(a[1] - cy, a[0] - cx)
    turn = math.atan2(c[1] - cy, c[0] - cx) - start
    sweep = (turn if clockwise else -turn) % (2 * math.pi) * (1 if clockwise else -1)
    n = max(2, math.ceil(r * abs(sweep) / step))
    inner = [
        [cx + r * math.cos(start + sweep * i / n), cy + r * math.sin(start + sweep * i / n)]
        for i in range(1, n)
    ]
    return [a, *inner, c]


def _g(value) -> str:
    return f"{value:g}"


def _path(shape: dict) -> str:
    pts = shape["points"]
    start = f"M{_g(pts[0][0])} {_g(pts[0][1])}"
    if shape["kind"] == "area":
        return start + "".join(f"L{_g(x)} {_g(y)}" for x, y in pts[1:]) + "Z"
    if shape["kind"] != "arc":
        return start + "".join(f"L{_g(x)} {_g(y)}" for x, y in pts[1:])
    a, b, c = pts
    cx, cy, r = _circle(a, b, c)
    # Turning the way a -> b -> c does is the SVG sweep direction (y grows downwards, as atan2 does).
    clockwise = _turn(a, b, c)
    turn = math.atan2(c[1] - cy, c[0] - cx) - math.atan2(a[1] - cy, a[0] - cx)
    large = (turn if clockwise else -turn) % (2 * math.pi) > math.pi
    return f"{start}A{_g(r)} {_g(r)} 0 {int(large)} {int(clockwise)} {_g(c[0])} {_g(c[1])}"


def _svg_shape(shape: dict) -> str:
    colour = shape["colour"]
    if shape["kind"] == MARKER:
        half = MARKER_MM / 2
        x, y = shape["points"][0]
        turned = (
            f' transform="rotate({_g(shape["angle"])} {_g(x)} {_g(y)})"'
            if shape["angle"] % 90
            else ""
        )
        return (
            f'<rect x="{_g(x - half)}" y="{_g(y - half)}" width="{MARKER_MM}" '
            f'height="{MARKER_MM}" fill="{colour}"{turned}/>'
        )
    if shape["kind"] == "area":
        outline = (
            f' stroke="{colour}" stroke-width="{_g(shape["width"])}"' if shape["width"] else ""
        )
        return f'<path d="{_path(shape)}" fill="{colour}"{outline}/>'
    return f'<path d="{_path(shape)}" fill="none" stroke="{colour}" stroke-width="{_g(shape["width"])}"/>'


def to_svg(shapes: list) -> str:
    """The SVG text of canonical ``shapes``: drawn in order on white, one ``viewBox`` unit a mm.
    Everything in it is a number or a palette colour the shapes were checked to hold, so it is safe
    to put in a page."""
    body = "".join(_svg_shape(s) for s in shapes)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIZE_MM} {SIZE_MM}">'
        f'<rect width="{SIZE_MM}" height="{SIZE_MM}" fill="#fff"/>'
        f'<g stroke-linecap="round" stroke-linejoin="round">{body}</g></svg>'
    )
