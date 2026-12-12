"""How the line of a tile design joins the tile's four sides.

``design_paths(design)`` is the committee's ``paths`` shape: ``{entry side: exit side}`` with the
sides ``left``, ``top``, ``right`` and ``bottom`` (rotated with the tile). A picture design stores
it; for a drawing it is worked out here from the strokes (rules 3.6):

* A **track** is the strokes that touch one another (their pens overlap). It *touches* a side when
  one of its strokes passes within 6 mm of that side's midpoint.
* A track that touches two sides joins them. A gap is two tracks that touch one side each: when
  they sit on opposite sides, the line goes straight across.
* A track that touches three or four sides is an **intersection**. Entering it from a side the
  robot goes straight ahead, unless a green marker (a ``marker`` stroke, see :mod:`drawing`) lies on
  that branch, just before the intersection: a marker on its left turns it left, on its right
  right, and one on each side is a dead end, so it turns round (exit = entry). A way out that has
  no branch, or no way straight ahead on a T entered from its stem, has no path: the line ends.

Pure: no database, so the route walk and the editor's live read-out share it.
"""

from __future__ import annotations

import math
from itertools import pairwise

from rescue.maps.tile_library import drawing

SIDES = ("left", "top", "right", "bottom")
MID = {"left": (0, 150), "top": (150, 0), "right": (300, 150), "bottom": (150, 300)}
#: The way out of the tile through a side (y grows downwards).
OUT = {"left": (-1, 0), "top": (0, -1), "right": (1, 0), "bottom": (0, 1)}
#: The way a robot heads for a marker's ``angle``.
HEADING = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}
SIDE_OF_OUT = {v: k for k, v in OUT.items()}
TOUCH_MM = 6  # a track touches a side when it passes this near the side's midpoint
MARKER_REACH_MM = 40  # a marker belongs to the line this near it


def _get(design, name):
    return design.get(name) if isinstance(design, dict) else getattr(design, name)


def _near(p, a, b):
    """The point of the segment a-b nearest to p."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = 0 if length == 0 else max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length))
    return (a[0] + t * dx, a[1] + t * dy)


def _nearest(p, geom):
    """``(distance, point)`` of the polyline ``geom`` nearest to ``p``."""
    best = (math.inf, None)
    for a, b in pairwise(geom):
        q = _near(p, a, b)
        best = min(best, (math.hypot(p[0] - q[0], p[1] - q[1]), q), key=lambda r: r[0])
    return best


def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _gap(g1, g2):
    """The least distance between two polylines."""
    best = math.inf
    for a, b in pairwise(g1):
        for c, d in pairwise(g2):
            if _cross(a, b, c) * _cross(a, b, d) < 0 and _cross(c, d, a) * _cross(c, d, b) < 0:
                return 0.0
            best = min(
                best,
                _nearest(a, [c, d])[0],
                _nearest(b, [c, d])[0],
                _nearest(c, [a, b])[0],
                _nearest(d, [a, b])[0],
            )
    return best


def _box(geom, pad):
    xs, ys = [p[0] for p in geom], [p[1] for p in geom]
    return min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad


def _tracks(strokes):
    """The strokes of a drawing (not its markers) grouped into tracks that touch:
    ``[{"geoms": [polyline, ...], "sides": [side, ...]}]``."""
    lines = [s for s in strokes if s["kind"] != drawing.MARKER]
    geoms = [drawing.flatten(s) for s in lines]
    boxes = [_box(g, s["width"] / 2) for g, s in zip(geoms, lines, strict=True)]
    parent = list(range(len(lines)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(lines)):
        for j in range(i):
            a, b = boxes[i], boxes[j]
            if a[0] > b[2] or b[0] > a[2] or a[1] > b[3] or b[1] > a[3]:
                continue
            if _gap(geoms[i], geoms[j]) <= (lines[i]["width"] + lines[j]["width"]) / 2:
                parent[root(i)] = root(j)
    groups: dict[int, list] = {}
    for i, g in enumerate(geoms):
        groups.setdefault(root(i), []).append(g)
    return [
        {
            "geoms": gs,
            "sides": [s for s in SIDES if any(_nearest(MID[s], g)[0] <= TOUCH_MM for g in gs)],
        }
        for gs in groups.values()
    ]


def _marker_turn(marker, track):
    """``(entry side, "left" | "right")`` of a ``marker`` stroke on ``track``, or None when it
    does not sit beside the track's line."""
    p = marker["points"][0]
    heading = HEADING[marker["angle"]]
    entry = SIDE_OF_OUT[(-heading[0], -heading[1])]
    reach, near = min((_nearest(p, g) for g in track["geoms"]), key=lambda r: r[0])
    if entry not in track["sides"] or reach > MARKER_REACH_MM:
        return None
    # Which hand of the robot the marker lies on (screen coordinates: facing right, up is left).
    side = heading[0] * (p[1] - near[1]) - heading[1] * (p[0] - near[0])
    return None if abs(side) < 1e-6 else (entry, "left" if side < 0 else "right")


def _exit(entry, turns):
    """The side the robot leaves a junction by, entering from ``entry`` with the markers
    ``turns`` (a set of "left" and "right") on that branch; None when there is no way out."""
    if len(turns) == 2:
        return entry
    facing = (-OUT[entry][0], -OUT[entry][1])
    way = (
        {
            "left": (facing[1], -facing[0]),
            "right": (-facing[1], facing[0]),
        }[next(iter(turns))]
        if turns
        else facing
    )
    return SIDE_OF_OUT[way]


def _junction(track, markers):
    on = {s: set() for s in track["sides"]}
    seen = []
    for marker in markers:
        found = _marker_turn(marker, track)
        if found and found[0] in on:
            on[found[0]].add(found[1])
            seen.append({"entry": found[0], "turn": found[1], "point": marker["points"][0]})
    exits = {}
    for entry in track["sides"]:
        out = _exit(entry, on[entry])
        if out in on:
            exits[entry] = out
    return {"branches": list(track["sides"]), "markers": seen, "exits": exits}


def _nearest_track(marker, tracks):
    p = marker["points"][0]
    near = [(min(_nearest(p, g)[0] for g in t["geoms"]), i) for i, t in enumerate(tracks)]
    return min(near)[1] if near else None


def _analyse(drawing_data):
    """``(plain paths, junctions)`` of a canonical drawing."""
    strokes = drawing_data["strokes"]
    tracks = _tracks(strokes)
    markers = [s for s in strokes if s["kind"] == drawing.MARKER]
    owned: dict[int, list] = {}
    for m in markers:
        i = _nearest_track(m, tracks)
        if i is not None:
            owned.setdefault(i, []).append(m)
    paths: dict[str, str] = {}
    junctions = []
    stubs = []
    for i, t in enumerate(tracks):
        n = len(t["sides"])
        if n >= 3:
            junctions.append(_junction(t, owned.get(i, [])))
        elif n == 2:
            a, b = t["sides"]
            paths[a], paths[b] = b, a
        elif n == 1:
            stubs.append(t["sides"][0])
    for side in stubs:  # a gap: two ends on opposite sides, the line goes across
        across = SIDE_OF_OUT[(-OUT[side][0], -OUT[side][1])]
        if stubs.count(side) == 1 and stubs.count(across) == 1:
            paths[side] = across
    for j in junctions:
        paths.update(j["exits"])
    return {s: paths[s] for s in SIDES if s in paths}, junctions


def design_paths(design) -> dict:
    """``{entry side: exit side}`` of a tile design (a row or its dict): a picture design's stored
    ``paths``, a drawing's worked out from its strokes. An intersection's entry sides give the way
    the design is drawn, its markers included."""
    if _get(design, "kind") != "drawing":
        return dict(_get(design, "paths") or {})
    return _analyse(drawing.canonicalize(_get(design, "drawing")))[0]


def junction_info(design) -> list[dict]:
    """The intersections of a drawing design: ``[{"branches": [side, ...], "markers": [{"entry":
    side, "turn": "left" | "right", "point": [x, y]}], "exits": {entry: exit}}]``. A picture
    design that carries an ``intersection`` has its branches and exits from its ``paths`` and no
    marker data."""
    if _get(design, "kind") == "drawing":
        return _analyse(drawing.canonicalize(_get(design, "drawing")))[1]
    paths = dict(_get(design, "paths") or {})
    if (_get(design, "attrs") or {}).get("intersection"):
        return [{"branches": [s for s in SIDES if s in paths], "markers": [], "exits": paths}]
    return []


def describe(paths: dict) -> str:
    """The joins in a few words: ``left-right`` for a track both ways, ``left → top`` for a way
    one way only (an intersection with its marker), ``none`` for no line."""
    both = [
        (a, b) for a, b in paths.items() if SIDES.index(a) < SIDES.index(b) and paths.get(b) == a
    ]
    rest = [(a, b) for a, b in paths.items() if not (paths.get(b) == a and a != b)]
    words = [f"{a}-{b}" for a, b in sorted(both, key=lambda p: SIDES.index(p[0]))]
    words += [f"{a} → {b}" if a != b else f"{a} → back" for a, b in rest]
    return ", ".join(words) or "none"
