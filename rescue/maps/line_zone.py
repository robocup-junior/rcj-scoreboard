"""The evacuation zone of a Line map (spec D80, D89): its walls plus an entrance tile and an exit tile.

The entrance and the exit are **tile roles** (``zone_entrance`` and ``zone_exit`` of a tile design,
:mod:`rescue.maps.tile_library.connections`), placed like any tile. Each has exactly one connection
(a check of the design), and that connection says how it faces:

* The **entrance** tile is the first tile inside the zone; the line comes in by its connection, the
  **door** (the edge the connection meets once the placed tile is turned and mirrored). The zone is
  the **flood** from that tile over the map's grid (a zone tile needs no placed tile), stopped by the
  drawn walls, the holes, the door edge and every exit tile; it never crosses the door.
* The **exit** tile is where the line begins again, just outside the zone: like a start tile its line
  begins inside it and goes on by its one connection. It is no part of the zone (the flood stops at
  it), so a closed zone has exactly the entrance's door and the walls' opening to the exit tile.

A map with no entrance has no zone (an exit alone is a problem the path checks name). With two
entrances (or two exits) the first one, in tile order, is the zone's; the checks name the rest.
Pure functions of a map document; ``static/js/rescue_editor_route.js`` is the twin the live editor
runs, proven on ``rescue/tests/fixtures/line_zone.json``.
"""

from __future__ import annotations

from rescue.maps.tile_library import connections

ENTRANCE, EXIT = "zone_entrance", "zone_exit"
_STEP = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}


def canonical_edge(x: int, y: int, z: int, side: str) -> tuple[int, int, int, str]:
    """The one name of a tile edge: ``north`` or ``west`` of the tile that owns it (as
    :func:`rescue.maps.maze_placement.canonical_edge`, which this module may not import)."""
    if side == "east":
        return x + 1, y, z, "west"
    if side == "south":
        return x, y + 1, z, "north"
    return x, y, z, side


def marks(doc: dict, role: str, designs: dict | None = None) -> list[dict]:
    """The placed tiles whose design has ``role`` (``zone_entrance`` or ``zone_exit``) on a Line map,
    in tile order (floor, row, column): ``{"tile": [x, y, z], "wall": door}``, where ``door`` is the
    side the tile's one connection meets once placed (None when it has not exactly one)."""
    if doc.get("league") != "line":
        return []
    designs = doc["tile_set"]["designs"] if designs is None else designs
    found = []
    for t in doc["tiles"]:
        design = designs[t["design"]]
        if design.get("role") == role:
            points = connections.turned(
                connections.document_design(design), t["rotation"], t["mirror"]
            )
            found.append(
                {
                    "tile": [t["x"], t["y"], t["z"]],
                    "wall": points[0]["side"] if len(points) == 1 else None,
                }
            )
    return sorted(found, key=lambda e: (e["tile"][2], e["tile"][1], e["tile"][0]))


def has_zone(doc: dict, designs: dict | None = None) -> bool:
    """Whether the map has an evacuation zone: an entrance tile is placed."""
    return bool(marks(doc, ENTRANCE, designs))


def tiles(doc: dict, designs: dict | None = None) -> frozenset:
    """The tiles of the zone, ``(x, y, z)``: the flood from the entrance tile (empty: no zone)."""
    entrances = marks(doc, ENTRANCE, designs)
    if not entrances:
        return frozenset()
    first = tuple(entrances[0]["tile"])
    shut = {canonical_edge(*first, entrances[0]["wall"])} if entrances[0]["wall"] else set()
    blocked = {tuple(e["tile"]) for e in marks(doc, EXIT, designs)}
    walls = {(w["x"], w["y"], w["z"], w["side"]) for w in doc["walls"]}
    width, length = doc["size"]["width"], doc["size"]["length"]
    holes = {tuple(h) for h in doc["holes"]}
    seen, stack = {first}, [first]
    while stack:
        x, y, z = stack.pop()
        for side, (dx, dy) in _STEP.items():
            nx, ny = x + dx, y + dy
            if not (0 <= nx < width and 0 <= ny < length) or (nx, ny) in holes:
                continue
            if (
                (nx, ny, z) in seen
                or (nx, ny, z) in blocked
                or canonical_edge(x, y, z, side) in walls | shut
            ):
                continue
            seen.add((nx, ny, z))
            stack.append((nx, ny, z))
    return frozenset(seen)


def leaks(doc: dict, zone: frozenset, route_tiles=(), designs: dict | None = None) -> list[tuple]:
    """The tiles that must stay outside the zone but are inside it, so the zone is not closed: the
    start tile, a tile of the route and the tile of the entrance's door on the outside (where the
    line comes from). The exit tile is never in the zone (the flood stops at it)."""
    outside = set(map(tuple, route_tiles))
    if doc.get("start"):
        outside.add((doc["start"]["x"], doc["start"]["y"], doc["start"]["z"]))
    entrance = marks(doc, ENTRANCE, designs)[0]
    if entrance["wall"]:
        dx, dy = _STEP[entrance["wall"]]
        x, y, z = entrance["tile"]
        outside.add((x + dx, y + dy, z))
    return sorted(zone & outside, key=lambda s: s[::-1])


def loose_walls(doc: dict, zone: frozenset) -> list[dict]:
    """The walls that border no zone tile (all of them when the map has no zone): they enclose
    nothing."""
    loose = []
    for w in doc["walls"]:
        x, y, z = w["x"], w["y"], w["z"]
        beside = (x, y - 1, z) if w["side"] == "north" else (x - 1, y, z)
        if (x, y, z) not in zone and beside not in zone:
            loose.append(w)
    return loose
