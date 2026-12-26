"""Where the tile editor puts a green marker: beside the nearest line, facing along it (D77).

:func:`snap_marker` is the editor's ghost marker. Its JavaScript twin is ``snapMarker`` in
``static/js/rescue_tile_geom.js``; both are proven on ``rescue/tests/fixtures/marker_snap.json``.

A marker sits beside the line just before an intersection (rules 3.6), so the snapped marker

* lies on the side of the line the pointer is on, touching the line's edge;
* lies **along the line**: its sides are parallel to the line's tangent at that point (the circle's tangent
  for an arc), and its ``angle`` is that direction, the way the robot travels: towards the nearest junction
  of the drawing (a line that ends on the side of another, or crosses it), or towards the tile's middle
  when there is none (an axis line gives 0, 90, 180 or 270, a diagonal or curved one any angle);
* belongs to the line the pointer is nearest to, within :data:`SNAP_MM` of its edge, else there is no marker.

``side`` is the marker's hand as :func:`connections._marker_turn` reads it: the robot faces the
marker's ``angle``, and a marker on its left turns it left at the intersection.
"""

from __future__ import annotations

import math
from itertools import combinations, pairwise

from rescue.maps.tile_library import connections, drawing

#: A pointer this near the edge of a line (not its middle) snaps to it: a marker's middle ends up 12.5 mm out.
SNAP_MM = 15
CENTRE = (drawing.SIZE_MM / 2, drawing.SIZE_MM / 2)


def _clamp(value: float) -> float:
    return min(max(round(value, 2), 0), drawing.SIZE_MM)


def _crossing(a, b, c, d):
    """Where the segments a-b and c-d cross, or None."""
    if connections._cross(a, b, c) * connections._cross(a, b, d) < 0 and (
        connections._cross(c, d, a) * connections._cross(c, d, b) < 0
    ):
        t = connections._cross(c, d, a) / (
            connections._cross(c, d, a) - connections._cross(c, d, b)
        )
        return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
    return None


def _junctions(lines) -> list[tuple]:
    """Where one line crosses another or one ends on the side of another (an end that meets an end
    is a join, not a junction)."""
    out = []
    for (shape_a, geom_a), (shape_b, geom_b) in combinations(lines, 2):
        reach = (shape_a["width"] + shape_b["width"]) / 2 + connections.CONTACT_MM
        for (a, b), (c, d) in ((x, y) for x in pairwise(geom_a) for y in pairwise(geom_b)):
            if cross := _crossing(a, b, c, d):
                out.append(cross)
        for end, other, width in (
            *((e, geom_a, shape_a["width"]) for e in (geom_b[0], geom_b[-1])),
            *((e, geom_b, shape_b["width"]) for e in (geom_a[0], geom_a[-1])),
        ):
            distance, at = connections._nearest(end, other)
            along_ends = min(math.dist(at, other[0]), math.dist(at, other[-1]))
            if distance <= reach and along_ends > width:
                out.append(at)
    return out


def _tangent(shape: dict, near, a, b) -> tuple[float, float]:
    """The unit direction of ``shape``'s line at ``near`` (on the chord a-b of its polyline): the exact
    tangent of the circle for an arc, else the direction of the segment."""
    if shape["kind"] == "arc":
        cx, cy, _ = drawing._circle(*shape["points"])
        theta = math.atan2(near[1] - cy, near[0] - cx)
        sign = 1 if drawing._turn(*shape["points"]) else -1
        return -math.sin(theta) * sign, math.cos(theta) * sign
    length = math.dist(a, b)
    return (b[0] - a[0]) / length, (b[1] - a[1]) / length


def snap_marker(shapes: list[dict], point) -> dict | None:
    """``{"point": [x, y], "angle": degrees, "side": "left" | "right"}`` for a marker placed with the
    pointer at ``point`` on canonical ``shapes``, or None when no line is near. The marker's sides lie
    along the line (the tangent at the nearest point), and ``angle`` is that direction turned to
    face the nearest junction."""
    lines = [(s, drawing.flatten(s)) for s in shapes if drawing.is_track(s)]
    best = None
    for shape, geom in lines:
        for a, b in pairwise(geom):
            if a == b:
                continue
            near = connections._near(point, a, b)
            gap = math.dist(point, near) - shape["width"] / 2
            if best is None or gap < best[0]:
                best = (gap, near, a, b, shape)
    if best is None or best[0] > SNAP_MM:
        return None
    _, near, a, b, shape = best
    tangent = _tangent(shape, near, a, b)
    junctions = _junctions(lines)
    target = min(junctions, key=lambda j: math.dist(j, near)) if junctions else CENTRE
    toward = lambda h: h[0] * (target[0] - near[0]) + h[1] * (target[1] - near[1])  # noqa: E731
    back = (-tangent[0], -tangent[1])
    heading = back if toward(back) > toward(tangent) else tangent
    normal = (-tangent[1], tangent[0])
    if (point[0] - near[0]) * normal[0] + (point[1] - near[1]) * normal[1] < 0:
        normal = (-normal[0], -normal[1])
    hand = heading[0] * normal[1] - heading[1] * normal[0]
    out = shape["width"] / 2 + drawing.MARKER_MM / 2
    angle = round(math.degrees(math.atan2(heading[1], heading[0])) % 360, 1)
    return {
        "point": [_clamp(near[0] + normal[0] * out), _clamp(near[1] + normal[1] * out)],
        "angle": int(angle) if angle.is_integer() else angle,
        "side": "left" if hand < 0 else "right",
    }
