"""The drawing of a tile design: black strokes on a white square, stored as data, never a bitmap.

``{"size_mm": 300, "strokes": [{"kind": "line" | "arc" | "polyline", "width": mm, "points": [[x, y], ...]}]}``

A fourth kind, ``{"kind": "marker", "points": [[x, y]], "angle": 0 | 90 | 180 | 270}``, is a green
25 mm square (rules 3.6) centred on the point, before an intersection. Its ``angle`` is the way the
robot is heading when it passes it: 0 to the right, 90 down, 180 to the left, 270 up (the tile's
y grows downwards). On which side of the line it sits says turn left or right
(:mod:`rescue.maps.tile_library.connections` reads that).

Points are in millimetres from the top left corner of the tile. A ``line`` has two points, an
``arc`` three (its start, a point on it, its end: a circle arc through them) and a ``polyline`` two
or more. ``width`` is the pen: 10 to 20 mm, the rules' track is 15. :func:`canonicalize` checks
and normalizes a drawing (or says in one plain sentence what is wrong); :func:`to_svg` draws it,
for the library page's preview and the PNG export of a map.
"""

from __future__ import annotations

import math

SIZE_MM = 300
KINDS = ("line", "arc", "polyline")
MARKER = "marker"
MARKER_MM = 25
MARKER_ANGLES = (0, 90, 180, 270)
MARKER_GREEN = "#00a551"
MAX_MARKERS = 16
WIDTH_MM = (10, 20)
MAX_STROKES = 500
MAX_POINTS = 500
EMPTY = {"size_mm": SIZE_MM, "strokes": []}


class DrawingError(ValueError):
    """The drawing is not one this code can use; the message is a plain sentence."""


def _number(value, what: str):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise DrawingError(f"{what} must be a number.")
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def _point(raw, where: str) -> list:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise DrawingError(f"{where}: a point is a pair of numbers, x and y.")
    x, y = (_number(v, f"{where}: a coordinate") for v in raw)
    if not (0 <= x <= SIZE_MM and 0 <= y <= SIZE_MM):
        raise DrawingError(f"{where}: a point lies outside the {SIZE_MM} mm tile.")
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


def _marker(raw, where: str) -> dict:
    points = raw.get("points")
    if not isinstance(points, (list, tuple)) or len(points) != 1:
        raise DrawingError(f"{where}: a marker has one point.")
    angle = _number(raw.get("angle"), f"{where}: the angle")
    if angle not in MARKER_ANGLES:
        raise DrawingError(f"{where}: the angle of a marker is 0, 90, 180 or 270.")
    return {"kind": MARKER, "points": [_point(points[0], where)], "angle": int(angle)}


def _stroke(raw, n: int) -> dict:
    where = f"Stroke {n}"
    if not isinstance(raw, dict):
        raise DrawingError(f"{where} is not an object.")
    kind = raw.get("kind")
    if kind == MARKER:
        return _marker(raw, where)
    if kind not in KINDS:
        raise DrawingError(f"{where}: its kind must be line, arc, polyline or marker.")
    width = _number(raw.get("width"), f"{where}: the width")
    if not WIDTH_MM[0] <= width <= WIDTH_MM[1]:
        raise DrawingError(f"{where}: the width must be {WIDTH_MM[0]} to {WIDTH_MM[1]} mm.")
    points = raw.get("points")
    if not isinstance(points, (list, tuple)) or len(points) > MAX_POINTS:
        raise DrawingError(f"{where}: it needs a list of at most {MAX_POINTS} points.")
    points = [_point(p, where) for p in points]
    wanted = {"line": 2, "arc": 3}.get(kind)
    if wanted and len(points) != wanted:
        raise DrawingError(f"{where}: a {kind} has {wanted} points.")
    if kind == "polyline" and len(points) < 2:
        raise DrawingError(f"{where}: a polyline has at least 2 points.")
    if kind == "line" and points[0] == points[1]:
        raise DrawingError(f"{where}: a line needs two different points.")
    if kind == "arc" and _circle(*points) is None:
        raise DrawingError(f"{where}: an arc needs three points that are not in a straight line.")
    return {"kind": kind, "width": width, "points": points}


def canonicalize(data) -> dict:
    """``data`` as a drawing with numbers rounded to 0.01 mm, or :class:`DrawingError`."""
    if not isinstance(data, dict):
        raise DrawingError("A drawing is an object with a size and its strokes.")
    if data.get("size_mm") != SIZE_MM:
        raise DrawingError(f"A tile is {SIZE_MM} mm wide.")
    strokes = data.get("strokes")
    if not isinstance(strokes, (list, tuple)) or len(strokes) > MAX_STROKES:
        raise DrawingError(f"A drawing has a list of at most {MAX_STROKES} strokes.")
    out = [_stroke(s, i) for i, s in enumerate(strokes, 1)]
    if sum(s["kind"] == MARKER for s in out) > MAX_MARKERS:
        raise DrawingError(f"A drawing has at most {MAX_MARKERS} markers.")
    return {"size_mm": SIZE_MM, "strokes": out}


def _turn(a, b, c) -> bool:
    """True when the arc a -> b -> c turns the way an SVG sweep flag 1 does (y grows downwards)."""
    return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]) > 0


def flatten(stroke: dict, step: float = 3.0) -> list:
    """The points of a canonical line, arc or polyline stroke as a polyline: an arc is cut into
    chords of about ``step`` mm. Not for a marker."""
    pts = stroke["points"]
    if stroke["kind"] != "arc":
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


def _path(stroke: dict) -> str:
    pts = stroke["points"]
    start = f"M{_g(pts[0][0])} {_g(pts[0][1])}"
    if stroke["kind"] != "arc":
        return start + "".join(f"L{_g(x)} {_g(y)}" for x, y in pts[1:])
    a, b, c = pts
    cx, cy, r = _circle(a, b, c)
    # Turning the way a -> b -> c does is the SVG sweep direction (y grows downwards, as atan2 does).
    clockwise = _turn(a, b, c)
    turn = math.atan2(c[1] - cy, c[0] - cx) - math.atan2(a[1] - cy, a[0] - cx)
    large = (turn if clockwise else -turn) % (2 * math.pi) > math.pi
    return f"{start}A{_g(r)} {_g(r)} 0 {int(large)} {int(clockwise)} {_g(c[0])} {_g(c[1])}"


def to_svg(drawing: dict) -> str:
    """The SVG text of a canonical ``drawing``: black strokes on white, one ``viewBox`` unit a mm.
    Everything in it is a number the drawing was checked to hold, so it is safe to put in a page."""
    strokes = [s for s in drawing["strokes"] if s["kind"] != MARKER]
    paths = "".join(f'<path d="{_path(s)}" stroke-width="{_g(s["width"])}"/>' for s in strokes)
    half = MARKER_MM / 2
    markers = "".join(
        f'<rect x="{_g(s["points"][0][0] - half)}" y="{_g(s["points"][0][1] - half)}" '
        f'width="{MARKER_MM}" height="{MARKER_MM}" fill="{MARKER_GREEN}"/>'
        for s in drawing["strokes"]
        if s["kind"] == MARKER
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIZE_MM} {SIZE_MM}">'
        f'<rect width="{SIZE_MM}" height="{SIZE_MM}" fill="#fff"/>'
        f'<g fill="none" stroke="#000" stroke-linecap="round" stroke-linejoin="round">{paths}</g>{markers}'
        "</svg>"
    )
