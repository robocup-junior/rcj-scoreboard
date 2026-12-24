"""One small accessor layer over a map document (:mod:`rescue.maps.format`) for the judge code.

The judge's rows (:mod:`rescue.judge.rows`) and the old judge adapters read a map only through
these functions, so the document's shape lives in one place.
"""

from __future__ import annotations

import copy

from rescue.maps import floors, line_placement, line_route, line_zone
from rescue.maps import format as map_format
from rescue.maps.tile_library import connections

#: The item a passage over a tile with a stretch-ending element (the effect) has in a path.
CHECKPOINT = line_route.CHECKPOINT
PLACE_ORDER = {side: n for n, side in enumerate(map_format.SIDES)} | {
    c: 4 + n for n, c in enumerate(map_format.CORNERS)
}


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
        )


def for_stage(doc: dict, stage) -> dict:
    """``doc`` (a read map document) as an unlocked map of ``stage`` holds it: the league type of the
    stage's league and, on a Line map, the start on its first start tile. A locked map is left as it
    was judged."""
    config = getattr(stage.league, "rescue_config", None)
    entry = bool(config) and config.subleague.endswith("_entry")
    doc = {**doc, "league_type": "entry" if entry else "standard"}
    if doc["league"] == "line":
        line_placement.sync_start(doc)
    return map_format.read(doc)


def outdated(doc: dict, stage) -> bool:
    """Whether an unlocked map has another start or league type stored than :func:`for_stage` gives:
    it has not been saved since these came from the start tiles and the league."""
    current = for_stage(doc, stage)
    return any(doc.get(k) != current.get(k) for k in ("start", "league_type"))


def with_routes(doc: dict) -> dict:
    """The document for the page: a Line design also carries the ``routes`` the browser walks (the
    ways through the tile, worked out from its shapes); the server derives them again on every read."""
    if doc["league"] != "line":
        return doc
    out = copy.deepcopy(doc)
    for design in out["tile_set"]["designs"].values():
        design["routes"] = connections.design_routes(connections.document_design(design))
    return out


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


def has_zone(doc: dict) -> bool:
    """Whether a Line map has an evacuation zone: an entrance is placed (D80)."""
    return line_zone.has_zone(doc)


def victim_counts(doc: dict) -> dict[str, int]:
    """The live and dead victims a Line map holds: 0 and 0 for any other map, and for a Line map with
    no evacuation zone (the counts it may list are ignored: there is nobody to rescue)."""
    victims = doc.get("victims") or {}
    if not has_zone(doc):
        return {"live": 0, "dead": 0}
    return {k: int(victims.get(k) or 0) for k in ("live", "dead")}


def evacuation_lop_index(doc: dict) -> int:
    """The stretch of the route that contains the zone's entrance, whose lack of progress counts for
    the evacuation zone: the number of checkpoints the route has passed when it enters the zone
    (worked out from the route when the document is read; meaningful only when :func:`has_zone`)."""
    return int((doc.get("path") or {}).get("evacuation_lop_index") or 0)


def types(doc: dict) -> dict[str, dict]:
    """The element types a map document embeds, by id (the only source of truth for what a placement is)."""
    return {t["id"]: t for t in doc["types"]}


def floor_links(doc: dict) -> dict[tuple[int, int, int], int]:
    """Every tile that changes floor and the floor it leads to, partners included."""
    return floors.floor_links(doc)


def holes(doc: dict) -> set[tuple[int, int]]:
    return {(x, y) for x, y in doc["holes"]}


def elements_of(doc: dict, type_id: str) -> list[dict]:
    return [e for e in doc["elements"] if e["type"] == type_id]


def elements_for(doc: dict, input_id: str) -> list[dict]:
    """The placements of every type that links to the rule set input ``input_id``."""
    linked = {i for i, t in types(doc).items() if (t["link"] or {}).get("input") == input_id}
    return [e for e in doc["elements"] if e["type"] in linked]


def place_of(element: dict) -> str | None:
    """The wall or corner an element sits on (None: icon or fill)."""
    return element.get("wall") or element.get("corner")


def ordered(elements: list[dict]) -> list[dict]:
    """``elements`` in the order the judge's rows use: by tile (x, then y, then floor), then wall or
    corner (north, east, south, west, ne, se, sw, nw), then id."""
    return sorted(
        elements,
        key=lambda e: (*e["tile"], PLACE_ORDER.get(place_of(e), -1), e["id"]),
    )


def count_of(element: dict) -> int:
    """How many of its kind one placement stands for (its ``count`` attribute, default 1)."""
    value = element["attrs"].get("count", 1)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 1


def line_path(doc: dict, *, entry: bool = False) -> list[dict]:
    """One entry per passage of a Line map's route (:mod:`rescue.maps.line_route`), repeats
    included: ``{"index", "key", "items": [{"item", "type", "input", "count", "direction"}]}``. A
    passage lists only what it newly scores: a hazard scores once per intended direction through the
    course (a repeat in the same direction lists nothing), and a checkpoint is reached once.
    ``direction`` numbers the directions of the tile (row ids end ``#<direction>``); ``item`` is the
    older name of the thing (its type id, or its input's id without ``in_``) for the old judge
    adapters. ``entry``: Line Entry, one ramp per run of ramp tiles."""
    path = []
    for p in line_route.scoring(doc["route"]["passages"], entry=entry):
        items = [
            {
                "item": e["type"] or e["input"].removeprefix("in_"),
                "type": e["type"],
                "input": e["input"],
                "count": e["count"],
                "direction": p["direction"],
            }
            for e in p["elements"]
        ]
        if p["checkpoint"]:
            items.append(
                {
                    "item": CHECKPOINT,
                    "type": None,
                    "input": None,
                    "count": 1,
                    "direction": p["direction"],
                }
            )
        path.append({"index": p["n"], "key": key(*p["tile"]), "items": items})
    return path


def maze_tiles(doc: dict) -> list[tuple[int, int, int]]:
    """Every tile place of a Maze map (the holes left out), x first, then y, then floor."""
    width, length, floor_count = size(doc)
    gone = holes(doc)
    return [
        (x, y, z)
        for x in range(width)
        for y in range(length)
        for z in range(floor_count)
        if (x, y) not in gone
    ]
