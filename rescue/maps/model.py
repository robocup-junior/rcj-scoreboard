"""One small accessor layer over a map document (:mod:`rescue.maps.format`) for the judge code.

The judge's rows (:mod:`rescue.judge.rows`) and the old judge adapters read a map only through
these functions, so the document's shape lives in one place.
"""

from __future__ import annotations

from rescue.maps import format as map_format
from rescue.maps import line_route

#: A Line tile's checkpoint element cuts the path into stretches (the rules' structure, not a
#: setting of a rule set).
CHECKPOINT = line_route.CHECKPOINT
EDGE_ORDER = {side: n for n, side in enumerate(map_format.SIDES)}


def load(map_row) -> dict:
    """The document of a ``RescueMap`` row. A stored definition that is not a map document of this
    site (an old CMS export, a half-written one) stands for an empty map of the row's league and
    size, so nothing that reads maps crashes on it."""
    try:
        return map_format.read(map_row.definition)
    except map_format.MapFormatError:
        return map_format.empty(
            map_row.stage.stage_type,
            name=map_row.name,
            width=map_row.width,
            length=map_row.length,
            floors=map_row.height,
            duration=map_row.duration_seconds,
        )


def key(x: int, y: int, z: int) -> str:
    return f"{x},{y},{z}"


def tile_key(spot) -> str:
    """``"x,y,z"`` of a spot (a ``[x, y, z]`` list or a dict with x, y and z)."""
    if isinstance(spot, dict):
        return key(spot["x"], spot["y"], spot["z"])
    return key(*spot)


def size(doc: dict) -> tuple[int, int, int]:
    s = doc["size"]
    return s["width"], s["length"], s["floors"]


def victim_counts(doc: dict) -> dict[str, int]:
    """The live and dead victims a Line map holds (0 and 0 for any other map)."""
    victims = doc.get("victims") or {}
    return {k: int(victims.get(k) or 0) for k in ("live", "dead")}


def evacuation_lop_index(doc: dict) -> int:
    """The stretch whose lack of progress counts for the evacuation zone (0 when the map has none)."""
    return int((doc.get("path") or {}).get("evacuation_lop_index") or 0)


def elements_of(doc: dict, type_id: str) -> list[dict]:
    return [e for e in doc["elements"] if e["type"] == type_id]


def ordered(elements: list[dict]) -> list[dict]:
    """``elements`` in the order the judge's rows use: by tile (x, then y, then floor), then edge
    (north, east, south, west), then id."""
    return sorted(
        elements,
        key=lambda e: (*e["tile"], EDGE_ORDER.get(e.get("edge"), -1), e["id"]),
    )


def count_of(element: dict) -> int:
    """How many of its kind one placement stands for (its ``count`` attribute, default 1)."""
    value = element["attrs"].get("count", 1)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 1


def line_count(doc: dict, type_id: str) -> int:
    """How many of ``type_id`` a Line map holds: its placements (a count stands for that many) and the
    tile designs' own attributes (a gap, an intersection) on every placed tile."""
    placed = sum(count_of(e) for e in elements_of(doc, type_id))
    designs = doc["tile_set"]["designs"]
    return placed + sum(designs[t["design"]]["attrs"].get(type_id, 0) for t in doc["tiles"])


def line_path(doc: dict, *, entry: bool = False) -> list[dict]:
    """One entry per passage of a Line map's route (:mod:`rescue.maps.line_route`), repeats
    included: ``{"index", "key", "items": [{"item", "count", "direction"}]}``. A passage lists only
    what it newly scores: a hazard scores once per intended direction through the course (a repeat
    in the same direction lists nothing), and a checkpoint is reached once. ``direction`` numbers
    the directions of the tile (row ids end ``#<direction>``). ``entry``: Line Entry, one ramp per
    run of ramp tiles."""
    path = []
    for p in line_route.scoring(doc["route"]["passages"], entry=entry):
        items = [
            {"item": e["type"], "count": e["count"], "direction": p["direction"]}
            for e in p["elements"]
        ]
        if p["checkpoint"]:
            items.append({"item": CHECKPOINT, "count": 1, "direction": p["direction"]})
        path.append({"index": p["n"], "key": key(*p["tile"]), "items": items})
    return path


def maze_tiles(doc: dict) -> list[tuple[int, int, int]]:
    """Every tile place of a Maze map, x first, then y, then floor."""
    width, length, floors = size(doc)
    return [(x, y, z) for x in range(width) for y in range(length) for z in range(floors)]
