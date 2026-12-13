"""Edge points: where a tile design's line meets the tile's edges, and what joins inside the tile.

A **design** is the dict (or the :class:`~rescue.models.RescueTileDesign` row) of Round 8 (D67, D68):
``kind`` ``"drawing"`` with ``shapes`` (see :mod:`rescue.maps.tile_library.drawing`) or ``"picture"``
with the committee's ``paths``, plus ``role`` (normal, start, end, zone_entrance, zone_exit; D89).

An **edge point** is ``{"side": "north" | "east" | "south" | "west", "at": mm}``: ``at`` runs along
the side from the left (north, south) or the top (east, west), 0 to 300. A drawing's are the points
where a track (a pen, polyline, line or arc that is not white) has a point on the tile's border; a
picture's are the middles (150 mm) of the sides its ``paths`` use. All the lists are sorted: side in
the order north, east, south, west, then ``at``.

What is joined inside the tile (rules 3.6):

* A **track** is the shapes that touch one another. The edge points of one track are joined; three
  or four of them make an **intersection**.
* A **gap** is two line ends inside the tile that face each other, at most :data:`GAP_MAX_MM` apart: the
  line goes across. A chain of tracks (a dash between two gaps) is one gap run: when it holds two
  tracks that each reach one edge, their two edge points are joined. Two ends of one track that face
  each other (a loop with a gap in it) are a gap too, and join nothing new.
* A line end that stops inside the tile and is neither in a gap nor touches another line is a
  problem, except on a start or end tile (where the line begins or ends in the tile).
* At an intersection the robot goes straight on unless a green marker (a ``marker`` shape) lies on
  that branch, just before the intersection: a marker on its left turns it left, on its right right,
  one on each side is a dead end, so it turns round.

Tiles are placed turned clockwise in 90 degree steps and optionally mirrored (**left to right
first**, then turned): :func:`turned` and :func:`turned_connections` give the points after that, and
:func:`neighbours_match` tells whether two placed tiles meet at the same points.

Pure: no database, so the route walk, the map checks and the editor's live read-out share it.
"""

from __future__ import annotations

import math
from itertools import combinations, pairwise

from rescue.maps.tile_library import drawing

SIZE = drawing.SIZE_MM
NORTH, EAST, SOUTH, WEST = SIDES = ("north", "east", "south", "west")
OPPOSITE = {NORTH: SOUTH, EAST: WEST, SOUTH: NORTH, WEST: EAST}
#: The way out of the tile through a side (y grows downwards).
OUT = {NORTH: (0, -1), EAST: (1, 0), SOUTH: (0, 1), WEST: (-1, 0)}
SIDE_OF_OUT = {v: k for k, v in OUT.items()}
#: The words of the editor, and the sides of the older ``paths`` shape.
WORD = {NORTH: "top", EAST: "right", SOUTH: "bottom", WEST: "left"}
LEGACY = {NORTH: "top", EAST: "right", SOUTH: "bottom", WEST: "left"}
FROM_LEGACY = {v: k for k, v in LEGACY.items()}
READING = (WEST, NORTH, EAST, SOUTH)  # the order the editor names sides in
ROTATIONS = (0, 90, 180, 270)
ROLES = ("normal", "start", "end", "zone_entrance", "zone_exit")
#: What the sentences call a role.
ROLE_NAMES = {
    "start": "start",
    "end": "end",
    "zone_entrance": "evacuation zone entrance",
    "zone_exit": "evacuation zone exit",
}
#: The way a robot heads for a marker's ``angle``.
HEADING = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}
EDGE_MM = 1.0  # a line point this near the border is on it
CONTACT_MM = 0.5  # shapes this near each other (beyond their pens) touch
MATCH_MM = 1.0  # neighbours meet when their points are this close
GAP_MAX_MM = 250  # the two ends of a gap are at most this far apart (the rules say 20 cm; the committee's own tiles show 22)
GAP_FACING = math.cos(math.radians(35))  # a gap's ends face each other within this angle
MARKER_REACH_MM = 40  # a marker belongs to the line this near it
MIDDLE = SIZE / 2


def _get(design, name, default=None):
    value = design.get(name) if isinstance(design, dict) else getattr(design, name, None)
    return default if value is None else value


def _num(value):
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def point(side: str, at) -> dict:
    return {"side": side, "at": _num(at)}


def _key(p: dict) -> tuple:
    return (SIDES.index(p["side"]), p["at"])


def _xy(p: dict) -> tuple[float, float]:
    at = p["at"]
    return {NORTH: (at, 0), EAST: (SIZE, at), SOUTH: (at, SIZE), WEST: (0, at)}[p["side"]]


def _sorted(points) -> list[dict]:
    return sorted({_key(p): p for p in points}.values(), key=_key)


def _on_edges(xy) -> list[dict]:
    """The edge points a point lies on (a corner is on two sides)."""
    x, y = xy
    found = []
    if y <= EDGE_MM:
        found.append(point(NORTH, x))
    if x >= SIZE - EDGE_MM:
        found.append(point(EAST, y))
    if y >= SIZE - EDGE_MM:
        found.append(point(SOUTH, x))
    if x <= EDGE_MM:
        found.append(point(WEST, y))
    return found


# --- geometry -----------------------------------------------------------------------------------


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


# --- a drawing's tracks -------------------------------------------------------------------------


class _Track:
    def __init__(self):
        self.geoms: list = []
        self.points: list[dict] = []
        self.ends: list[tuple] = []  # line ends inside the tile that touch nothing
        self.facing: list[tuple] = []  # the way each of those ends points, out of its line

    @property
    def sides(self):
        return {p["side"] for p in self.points}


def _outward(geom, at_start: bool):
    """The unit vector at the start (or end) of ``geom``, pointing away from the line."""
    tip, rest = (geom[0], geom[1:]) if at_start else (geom[-1], geom[-2::-1])
    behind = next((p for p in rest if math.dist(p, tip) >= 1), rest[0])
    length = math.dist(tip, behind) or 1
    return ((tip[0] - behind[0]) / length, (tip[1] - behind[1]) / length)


def _tracks(shapes: list[dict]) -> list[_Track]:
    lines = [s for s in shapes if drawing.is_track(s)]
    geoms = [drawing.flatten(s) for s in lines]
    pad = [s["width"] / 2 + CONTACT_MM for s in lines]
    boxes = [_box(g, p) for g, p in zip(geoms, pad, strict=True)]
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
            if _gap(geoms[i], geoms[j]) <= pad[i] + pad[j] - CONTACT_MM:
                parent[root(i)] = root(j)
    tracks: dict[int, _Track] = {}
    for i, geom in enumerate(geoms):
        track = tracks.setdefault(root(i), _Track())
        track.geoms.append(geom)
        # a line meets an edge where it ends or turns (a polyline's corner), not along an arc or a pen's path
        corners = geom if lines[i]["kind"] == "polyline" else (geom[0], geom[-1])
        for vertex in corners:
            track.points += _on_edges(vertex)
        for end in {tuple(geom[0]), tuple(geom[-1])} if geom[0] != geom[-1] else ():
            touched = any(
                j != i and _nearest(end, geoms[j])[0] <= pad[j] for j in range(len(lines))
            )
            if not touched and not _on_edges(end):
                track.ends.append(end)
                track.facing.append(_outward(geom, end == tuple(geom[0])))
    for track in tracks.values():
        track.points = _sorted(track.points)
    return list(tracks.values())


def _gap_runs(tracks: list[_Track]):
    """``(runs, paired)``: the gap runs (lists of tracks chained by gaps, with their anchored ends) and the
    ``(track, end)`` pairs that face each other across a gap. Line ends are paired nearest first, each
    end once, when each points at the other within :data:`GAP_FACING` and they are at most
    :data:`GAP_MAX_MM` apart."""
    ends = [(i, k) for i, t in enumerate(tracks) for k in range(len(t.ends))]
    candidates = []
    for (i, a), (j, b) in combinations(ends, 2):
        p, q = tracks[i].ends[a], tracks[j].ends[b]
        distance = math.dist(p, q)
        if not 0 < distance <= GAP_MAX_MM:
            continue
        towards = ((q[0] - p[0]) / distance, (q[1] - p[1]) / distance)
        dp, dq = tracks[i].facing[a], tracks[j].facing[b]
        if dp[0] * towards[0] + dp[1] * towards[1] >= GAP_FACING and (
            -dq[0] * towards[0] - dq[1] * towards[1] >= GAP_FACING
        ):
            candidates.append((distance, (i, a), (j, b)))
    used: set = set()
    paired = []
    for _, one, other in sorted(candidates):
        if one not in used and other not in used:
            used |= {one, other}
            paired.append((one, other))
    parent = list(range(len(tracks)))

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i

    for (i, _), (j, _) in paired:
        parent[root(i)] = root(j)
    runs: dict[int, list[int]] = {}
    for i in {i for pair in paired for i, _ in pair}:
        runs.setdefault(root(i), []).append(i)
    return list(runs.values()), used


def _marker_turn(marker, track):
    """``(entry side, "left" | "right")`` of a ``marker`` shape on ``track``, or None when it does
    not sit beside the track's line."""
    p = marker["points"][0]
    heading = HEADING[marker["angle"]]
    entry = SIDE_OF_OUT[(-heading[0], -heading[1])]
    reach, near = min((_nearest(p, g) for g in track.geoms), key=lambda r: r[0])
    if entry not in track.sides or reach > MARKER_REACH_MM:
        return None
    # Which hand of the robot the marker lies on (screen coordinates: facing right, up is left).
    side = heading[0] * (p[1] - near[1]) - heading[1] * (p[0] - near[0])
    return None if abs(side) < 1e-6 else (entry, "left" if side < 0 else "right")


def _exit_side(entry: str, turns: set) -> str:
    """The side the robot leaves a junction by, entering from ``entry`` with the markers ``turns``
    (a set of "left" and "right") on that branch."""
    if len(turns) == 2:
        return entry
    facing = (-OUT[entry][0], -OUT[entry][1])
    way = (
        {"left": (facing[1], -facing[0]), "right": (-facing[1], facing[0])}[next(iter(turns))]
        if turns
        else facing
    )
    return SIDE_OF_OUT[way]


def _junction_routes(track: _Track, markers: list[dict]) -> list[dict]:
    on: dict[str, set] = {s: set() for s in track.sides}
    for marker in markers:
        found = _marker_turn(marker, track)
        if found:
            on[found[0]].add(found[1])
    routes = []
    for p in track.points:
        side = _exit_side(p["side"], on[p["side"]])
        if len(on[p["side"]]) == 2:
            routes.append({"enter": p, "exit": p})
        elif side in on:
            here = _xy(p)
            out = min(
                (q for q in track.points if q["side"] == side),
                key=lambda q: (math.dist(here, _xy(q)), q["at"]),
            )
            routes.append({"enter": p, "exit": out})
    return routes


def _both_ways(a: dict, b: dict) -> list[dict]:
    return [{"enter": a, "exit": b}, {"enter": b, "exit": a}]


def _analyse(shapes: list[dict]):
    """``(groups, routes, ends)``: the edge points joined together, the way the robot goes in at
    each point, and the line ends that stop inside the tile and belong to no gap."""
    tracks = _tracks(shapes)
    runs, paired = _gap_runs(tracks)
    markers = [s for s in shapes if s["kind"] == drawing.MARKER]
    owner: dict[int, list] = {}
    for m in markers:
        near = [
            (min(_nearest(m["points"][0], g)[0] for g in t.geoms), i) for i, t in enumerate(tracks)
        ]
        if near:
            owner.setdefault(min(near)[1], []).append(m)
    groups, routes = [], []
    for i, t in enumerate(tracks):
        if len(t.points) >= 3:
            routes += _junction_routes(t, owner.get(i, []))
        elif len(t.points) == 2:
            routes += _both_ways(*t.points)
        if len(t.points) >= 2:
            groups.append(t.points)
    for run in runs:
        anchored = [tracks[i].points[0] for i in sorted(run) if len(tracks[i].points) == 1]
        if len(anchored) == 2:
            groups.append(anchored)
            routes += _both_ways(*anchored)
    ends = [e for i, t in enumerate(tracks) for k, e in enumerate(t.ends) if (i, k) not in paired]
    return groups, routes, ends


def _picture_groups(paths: dict) -> tuple[list[list[dict]], list[dict]]:
    sides = sorted(
        {FROM_LEGACY[s] for pair in paths.items() for s in pair if s in FROM_LEGACY},
        key=SIDES.index,
    )
    routes = [
        {"enter": point(FROM_LEGACY[a], MIDDLE), "exit": point(FROM_LEGACY[b], MIDDLE)}
        for a, b in paths.items()
        if a in FROM_LEGACY and b in FROM_LEGACY
    ]
    group = [point(s, MIDDLE) for s in sides]
    return ([group] if len(group) >= 2 else []), routes


def _shapes(design) -> list[dict]:
    return drawing.canonical_shapes(_get(design, "shapes", []))


def _is_picture(design) -> bool:
    return _get(design, "kind") == "picture"


def _read(design):
    """``(groups, routes, ends)`` of a design."""
    if _is_picture(design):
        groups, routes = _picture_groups(_get(design, "paths", {}))
        return groups, routes, []
    return _analyse(_shapes(design))


# --- the public reads ---------------------------------------------------------------------------


def document_design(design: dict) -> dict:
    """``design`` (a map document's, whose ``paths`` use the document's sides) as the reads below
    take it (picture paths in the editor's words)."""
    return {
        "kind": design.get("kind") or ("drawing" if design.get("shapes") else "picture"),
        "role": design.get("role", "normal"),
        "shapes": design.get("shapes") or [],
        "paths": {LEGACY[a]: LEGACY[b] for a, b in (design.get("paths") or {}).items()},
    }


def design_edges(design) -> list[dict]:
    """The edge points of a design (see the module docstring), sorted."""
    if _is_picture(design):
        paths = _get(design, "paths", {})
        return _sorted(
            point(FROM_LEGACY[s], MIDDLE) for p in paths.items() for s in p if s in FROM_LEGACY
        )
    return _sorted(p for t in _tracks(_shapes(design)) for p in t.points)


def design_connections(design) -> list[list[dict]]:
    """Which edge points are joined inside the tile: a list of pairs ``[a, b]`` (an intersection
    gives every pair of its 3 or 4 points), sorted."""
    groups = _read(design)[0]
    pairs = {(_key(a), _key(b)): [a, b] for g in groups for a, b in combinations(_sorted(g), 2)}
    return [pairs[k] for k in sorted(pairs)]


def design_routes(design) -> list[dict]:
    """The way a robot goes through the tile: ``[{"enter": point, "exit": point}]``, one per edge
    point it can come in by (an intersection's exit is decided by its markers; a dead end leaves by
    the point it came in by; an edge point that leads nowhere has no entry), sorted by ``enter``."""
    return sorted(_read(design)[1], key=lambda r: (_key(r["enter"]), _key(r["exit"])))


def design_paths(design) -> dict:
    """The older ``{entry side: exit side}`` (sides ``left``, ``top``, ``right``, ``bottom``) read
    off :func:`design_routes`: a picture's are its stored ``paths``."""
    if _is_picture(design):
        return dict(_get(design, "paths", {}))
    paths = {}
    for r in design_routes(design):
        paths.setdefault(LEGACY[r["enter"]["side"]], LEGACY[r["exit"]["side"]])
    return {s: paths[s] for s in ("left", "top", "right", "bottom") if s in paths}


def describe(design) -> str:
    """What joins, in a few words: ``Connects left and right``; ``Joins no edges`` for none."""
    groups = [
        sorted(g, key=lambda p: (READING.index(p["side"]), p["at"])) for g in _read(design)[0]
    ]
    words = []
    for group in groups:
        names = [
            WORD[p["side"]]
            + (f" {p['at']:g} mm" if sum(q["side"] == p["side"] for q in group) > 1 else "")
            for p in group
        ]
        words.append(", ".join(names[:-1]) + " and " + names[-1])
    return "Connects " + "; ".join(words) if words else "Joins no edges"


# --- rotation and mirror ------------------------------------------------------------------------


def turn_point(p: dict, rotation: int = 0, mirror: bool = False) -> dict:
    """The point after mirroring left to right (if ``mirror``) and turning clockwise by
    ``rotation`` (0, 90, 180 or 270) degrees."""
    if rotation not in ROTATIONS:
        raise ValueError("A tile turns in steps of 90 degrees.")
    side, at = p["side"], p["at"]
    if mirror:
        side, at = (
            {EAST: WEST, WEST: EAST}.get(side, side),
            (SIZE - at if side in (NORTH, SOUTH) else at),
        )
    for _ in range(rotation // 90):
        side, at = (
            {NORTH: EAST, EAST: SOUTH, SOUTH: WEST, WEST: NORTH}[side],
            (at if side in (NORTH, SOUTH) else SIZE - at),
        )
    return point(side, at)


def turned(design, rotation: int = 0, mirror: bool = False) -> list[dict]:
    """The edge points of ``design`` placed with ``rotation`` and ``mirror``, sorted."""
    return _sorted(turn_point(p, rotation, mirror) for p in design_edges(design))


def turned_connections(design, rotation: int = 0, mirror: bool = False) -> list[list[dict]]:
    """:func:`design_connections` after rotation and mirror."""
    return [
        sorted((turn_point(p, rotation, mirror) for p in pair), key=_key)
        for pair in design_connections(design)
    ]


def turned_routes(design, rotation: int = 0, mirror: bool = False) -> list[dict]:
    """:func:`design_routes` after rotation and mirror."""
    return [
        {
            "enter": turn_point(r["enter"], rotation, mirror),
            "exit": turn_point(r["exit"], rotation, mirror),
        }
        for r in design_routes(design)
    ]


def neighbours_match(
    design_a, rotation_a, mirror_a, design_b, rotation_b, mirror_b, direction: str
) -> bool:
    """Whether tile B, which lies on the ``direction`` side of tile A (north, east, south, west),
    has its edge points on the touching side where A has its own, within :data:`MATCH_MM`; two
    sides with no point match. Both tiles are placed with their rotation and mirror."""
    mine = [p["at"] for p in turned(design_a, rotation_a, mirror_a) if p["side"] == direction]
    theirs = [
        p["at"] for p in turned(design_b, rotation_b, mirror_b) if p["side"] == OPPOSITE[direction]
    ]
    return len(mine) == len(theirs) and all(
        abs(a - b) <= MATCH_MM for a, b in zip(mine, theirs, strict=True)
    )


# --- checks -------------------------------------------------------------------------------------


def _looks_different(shapes) -> bool:
    return any(
        s["kind"] != drawing.MARKER and s["colour"] not in (drawing.BLACK, drawing.WHITE)
        for s in shapes
    )


def check_design(design) -> list[str]:
    """The problems of a design, as plain sentences (none: fine). A picture is the committee's and
    is not checked. A start, end, entrance or exit tile has exactly one connection (its line begins
    or ends inside the tile and meets one edge: for an entrance the edge the line comes in by, for
    an exit the one it goes on by) and looks different from a normal one (a coloured shape); every
    other tile's line ends reach an edge or sit in a gap."""
    if _is_picture(design):
        return []
    shapes = _shapes(design)
    role = _get(design, "role", "normal")
    if role not in ROLES:
        return ["The role is normal, start, end, zone entrance or zone exit."]
    ends = _analyse(shapes)[2]
    edges = design_edges(design)
    problems = []
    if role != "normal":
        if len(edges) != 1:
            problems.append(
                f"The {ROLE_NAMES[role]} tile has exactly one connection: its line begins or ends "
                f"inside the tile and leaves by one edge. This one meets {len(edges)} edge points."
            )
        if not _looks_different(shapes):
            problems.append(
                f"The {ROLE_NAMES[role]} tile must look different from a normal tile: add a coloured shape, "
                "for example a filled area."
            )
        return problems
    for x, y in sorted(ends):
        problems.append(
            f"A line ends inside the tile, {x:g} mm from the left and {y:g} mm from the top, "
            "without reaching an edge. Extend it to an edge, or remove it."
        )
    return problems
