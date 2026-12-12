"""One small accessor layer over a map document (:mod:`rescue.maps.format`) for the judge code.

The judge's rows (:mod:`rescue.judge.rows`) and the old judge adapters read a map only through
these functions, so the document's shape lives in one place.
"""

from __future__ import annotations

from rescue.maps import format as map_format

#: A Line tile's checkpoint element cuts the path into stretches; a ramp is counted once per run of
#: ramp tiles in Line Entry. Both are the rules' structure, not a setting of a rule set.
CHECKPOINT = "checkpoint"
RAMP = "ramp"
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


def line_path(doc: dict, *, entry: bool = False) -> list[dict]:
    """One entry per path position of a Line map, ``{"index", "key", "items": [{"item", "count"}]}``.

    A tile the path crosses several times (its ``index`` holds every visit) has one position per
    visit; every item of the tile is listed at each, checkpoints the robot never reaches included, so
    stretches advance as the rules say. Items are the tile's placed elements (``count`` summed) and
    the counts of its design. ``entry``: Line Entry, consecutive ramp positions collapse into one
    ramp."""
    designs = doc["tile_set"]["designs"]
    placed: dict[str, dict[str, int]] = {}
    for e in doc["elements"]:
        items = placed.setdefault(tile_key(e["tile"]), {})
        items[e["type"]] = items.get(e["type"], 0) + count_of(e)
    length = 0
    for tile in doc["tiles"]:
        for index in tile["index"]:
            length = max(length, index + 1)
    path = [{"index": i, "key": None, "items": []} for i in range(length)]
    for tile in doc["tiles"]:
        tile_at = tile_key(tile)
        items = dict(placed.get(tile_at, {}))
        for type_id, count in designs[tile["design"]]["attrs"].items():
            items[type_id] = items.get(type_id, 0) + count
        listed = [{"item": type_id, "count": n} for type_id, n in items.items() if n > 0]
        for index in tile["index"]:
            path[index]["key"] = tile_at
            path[index]["items"].extend(dict(item) for item in listed)
    if entry:
        continues = False
        for position in reversed(path):
            ramp = next((i for i in position["items"] if i["item"] == RAMP), None)
            if ramp is None:
                continues = False
            elif continues:
                position["items"].remove(ramp)
            else:
                continues = True
    return path


def maze_tiles(doc: dict) -> list[tuple[int, int, int]]:
    """Every tile place of a Maze map, x first, then y, then floor."""
    width, length, floors = size(doc)
    return [(x, y, z) for x in range(width) for y in range(length) for z in range(floors)]
