"""The evacuation zone of a Line map: its walls plus an entrance and an exit, never tiles.

The entrance and the exit are placements of element types with the ``zone_entrance`` and
``zone_exit`` effects (:mod:`rescue.elements.schema`; read by effect, never by name), both placed on a
tile **edge**: the edge is the gap in the zone's walls, as on the field.

* Both markers sit on the tile just **before** the zone, outside it, and their edge faces the gap. The
  **entrance** is where the line ends (the zone is entered across its edge); the **exit** is where the
  line begins again (the zone is left across its edge).
* The zone is the **flood** from the tile across the entrance's edge over the map's grid (a zone tile
  needs no placed tile), stopped by the drawn walls, the holes and the two gaps. A closed zone has
  exactly those two gaps (one, with no exit); any other way out lets the flood reach the marker tiles
  (:func:`leaks`).

A map with no entrance has no zone (an exit alone is a problem the path checks name). With two
entrances (or two exits) the first one, in tile order, is the zone's; the checks name the rest.
Pure functions of a map document; ``static/js/rescue_editor_route.js`` is the twin the live editor
runs, proven on ``rescue/tests/fixtures/line_zone.json``.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from rescue.elements.schema import effect
from rescue.maps import grid

ENTRANCE, EXIT = "zone_entrance", "zone_exit"


def marks(doc: dict, name: str) -> list[dict]:
    """The placements of types with the effect ``name`` (``zone_entrance`` or ``zone_exit``) on a
    Line map, in tile order (floor, row, column): the elements, ``tile`` and ``wall`` (the door)."""
    if doc.get("league") != "line":
        return []
    types = {t["id"]: t for t in doc["types"]}
    found = [e for e in doc["elements"] if effect(types.get(e["type"]), name)]
    return sorted(found, key=lambda e: (e["tile"][2], e["tile"][1], e["tile"][0], e["id"]))


def is_mark(element_type: dict) -> bool:
    """Whether a type is the entrance or the exit of a zone (by its effects, never its name)."""
    return effect(element_type, ENTRANCE) or effect(element_type, EXIT)


def door(element: dict) -> tuple:
    """The canonical edge an entrance or exit sits on."""
    return grid.edge(element["tile"], element["wall"])


def beyond(element: dict) -> tuple[int, int, int]:
    """The tile across the edge a marker sits on: the first tile of the zone for the entrance."""
    return grid.step(element["tile"], element["wall"])


def expects_exit(doc: dict) -> bool:
    """Whether the zone has an exit gap: the map's types hold a zone exit and it is not an Entry map
    (the Entry run ends at the zone, there is no exit)."""
    return doc.get("league_type") != "entry" and any(effect(t, EXIT) for t in doc["types"])


#: The zone of the documents :func:`remembered` is open for (``[document, tiles]`` pairs): the checks
#: of one request ask for it several times.
_memo: ContextVar[dict | None] = ContextVar("line_zone_memo", default=None)


@contextmanager
def remembered():
    """Within the block :func:`tiles` works each document's zone out once. For a request that checks one
    map several ways; the document must not change inside the block."""
    token = _memo.set({})
    try:
        yield
    finally:
        _memo.reset(token)


def tiles(doc: dict) -> frozenset:
    """The tiles of the zone, ``(x, y, z)``: the flood from the entrance (empty: no zone)."""
    memo = _memo.get()
    if memo is None:
        return _flood(doc)
    held = memo.get(id(doc))
    if held is None or held[0] is not doc:
        held = memo[id(doc)] = (doc, _flood(doc))
    return held[1]


def _flood(doc: dict) -> frozenset:
    """The flood from the tile across the first entrance, stopped by walls, holes and the two gaps."""
    entrances = marks(doc, ENTRANCE)
    if not entrances:
        return frozenset()
    exits = marks(doc, EXIT)
    shut = {door(e) for e in (entrances[0], *exits[:1])}
    first = beyond(entrances[0])
    if first not in grid.tiles(doc):
        return frozenset()
    blocked = grid.walls(doc).keys() | shut
    seen, stack = {first}, [first]
    while stack:
        here = stack.pop()
        for side in grid.SIDES:
            there = grid.step(here, side)
            if there not in seen and grid.edge(here, side) not in blocked:
                seen.add(there)
                stack.append(there)
    return frozenset(seen)


def leaks(doc: dict, zone: frozenset, route_tiles=()) -> list[tuple]:
    """The tiles that must stay outside the zone but are inside it, so the zone is not closed: the
    start tile, a tile of the route, and the tiles the entrance and the exit sit on: the zone reaches
    one of them only through a gap besides its two."""
    exits = marks(doc, EXIT)
    outside = set(map(tuple, route_tiles))
    if doc.get("start"):
        outside.add((doc["start"]["x"], doc["start"]["y"], doc["start"]["z"]))
    if exits:
        outside.add(tuple(exits[0]["tile"]))
    entrance = marks(doc, ENTRANCE)[0]
    outside.add(tuple(entrance["tile"]))
    return sorted(zone & outside, key=lambda s: s[::-1])


def loose_walls(doc: dict, zone: frozenset) -> list[dict]:
    """The walls that border no zone tile (all of them when the map has no zone): they enclose
    nothing."""
    loose = []
    for w in doc["walls"]:
        spot = (w["x"], w["y"], w["z"])
        if spot not in zone and grid.step(spot, w["side"]) not in zone:
            loose.append(w)
    return loose
