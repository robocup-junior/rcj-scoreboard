"""Placing on a Line map document: tiles from the tile set, turning and mirroring them, elements,
floor changes, the start and restart tiles, and the evacuation zone's walls.

Every function edits a document (:mod:`rescue.maps.format`) in place and raises
:class:`rescue.maps.elements.PlacementError` with the sentence the builder shows. Elements and floor
changes are placed with :mod:`rescue.maps.maze_placement` (``place``, ``set_floor_change``) like on a
Maze map; this module adds what only a Line map has.

A **palette design** is what the builder offers from the tile set: a design as
:func:`rescue.maps.format.canonical_design` reads it, ``id`` the key the document's
``tile_set.designs`` keeps it under. Placing a tile copies the design into the document, so a map
file carries every design its tiles use.
"""

from __future__ import annotations

from rescue.maps import format as map_format
from rescue.maps.elements import PlacementError
from rescue.maps.maze_placement import canonical_edge, is_border, spot_of

SIDES = map_format.SIDES
_DELTA = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
MAX_COUNT = 99


def tile_at(doc: dict, tile) -> dict | None:
    x, y, z = tile
    return next((t for t in doc["tiles"] if (t["x"], t["y"], t["z"]) == (x, y, z)), None)


def _existing(doc: dict, tile) -> dict:
    found = tile_at(doc, spot_of(doc, tile))
    if found is None:
        raise PlacementError("Place a tile there first.")
    return found


def is_zone(doc: dict, tile) -> bool:
    """Whether the tile at ``tile`` is an evacuation-zone tile."""
    found = tile_at(doc, tile)
    return bool(found and doc["tile_set"]["designs"].get(found["design"], {}).get("zone"))


# --- tiles ----------------------------------------------------------------------------------


def _drop_orphan_walls(doc: dict) -> None:
    """A wall of the zone belongs to a zone tile: take away those that touch none any more."""

    def touches(w) -> bool:
        x, y, z = w["x"], w["y"], w["z"]
        beside = (x, y - 1, z) if w["side"] == "north" else (x - 1, y, z)
        return is_zone(doc, (x, y, z)) or is_zone(doc, beside)

    doc["walls"] = [w for w in doc["walls"] if touches(w)]


def _prune_designs(doc: dict) -> None:
    used = {t["design"] for t in doc["tiles"]}
    designs = doc["tile_set"]["designs"]
    for key in [k for k in designs if k not in used]:
        del designs[key]


def place_tile(doc: dict, palette: dict, design_id: str, tile) -> dict:
    """Put the design ``design_id`` of ``palette`` on ``tile``. A tile already there is replaced and
    keeps its turn, its mirror and what is placed on it; a new tile is neither turned nor mirrored."""
    x, y, z = spot_of(doc, tile)
    design = palette.get(design_id)
    if design is None:
        raise PlacementError("That tile is not in the tile set.")
    try:
        doc["tile_set"]["designs"][design_id] = map_format.canonical_design(design_id, design)
    except map_format.MapFormatError as error:
        raise PlacementError(str(error)) from error
    old = tile_at(doc, (x, y, z))
    if old is None:
        doc["tiles"].append(
            {"x": x, "y": y, "z": z, "design": design_id, "rotation": 0, "mirror": False}
        )
        doc["tiles"].sort(key=lambda t: (t["z"], t["y"], t["x"]))
    else:
        old["design"] = design_id
    _drop_orphan_walls(doc)
    _prune_designs(doc)
    return tile_at(doc, (x, y, z))


def rotate_tile(doc: dict, tile, quarters: int = 1) -> int:
    """Turn the tile by ``quarters`` quarter turns clockwise; its new rotation (0, 90, 180, 270)."""
    found = _existing(doc, tile)
    found["rotation"] = (found["rotation"] + 90 * quarters) % 360
    return found["rotation"]


def mirror_tile(doc: dict, tile) -> bool:
    """Flip the tile left to right (before it is turned); whether it is mirrored now."""
    found = _existing(doc, tile)
    found["mirror"] = not found["mirror"]
    return found["mirror"]


def remove_tile(doc: dict, tile) -> None:
    """Take the tile off the map with what is placed on it, its start marks and the zone walls it
    carried."""
    found = tile_at(doc, spot_of(doc, tile))
    if found is None:
        raise PlacementError("There is no tile there.")
    spot = [found["x"], found["y"], found["z"]]
    doc["tiles"].remove(found)
    doc["elements"] = [e for e in doc["elements"] if e["tile"] != spot]
    for key in ("start", "start2"):
        mark = doc.get(key)
        if mark and [mark["x"], mark["y"], mark["z"]] == spot:
            doc[key] = None
    _drop_orphan_walls(doc)
    _prune_designs(doc)


def set_start(doc: dict, tile, which: str = "start") -> None:
    """Make ``tile`` the start tile (``which`` ``start``) or the restart tile after the evacuation
    zone (``start2``); the tile must be placed."""
    found = _existing(doc, tile)
    doc[which] = {"x": found["x"], "y": found["y"], "z": found["z"]}


def clear_start(doc: dict, which: str = "start") -> None:
    doc[which] = None


# --- elements -------------------------------------------------------------------------------


def _count_field(element_type: dict) -> dict | None:
    return next(
        (f for f in element_type["fields"] if f["key"] == "count" and f["kind"] == "number"), None
    )


def _next_id(doc: dict, type_id: str, spot) -> str:
    """``<type>@x,y,z#<n>`` with the lowest n above every n the map has used for it."""
    base = f"{type_id}@{spot[0]},{spot[1]},{spot[2]}#"
    used = [
        int(e["id"][len(base) :])
        for e in doc["elements"]
        if e["id"].startswith(base) and e["id"][len(base) :].isdigit()
    ]
    return f"{base}{max(used) + 1 if used else 0}"


def place_element(doc: dict, type_id: str, tile) -> dict:
    """Add one placement of ``type_id`` on the placed tile ``tile``. A type with a ``count`` field
    counts up (an obstacle, a speed bump); any other type is placed once. A floor change goes
    through :func:`rescue.maps.maze_placement.set_floor_change`."""
    from rescue.maps import maze_placement as placing

    element_type = placing.types_of(doc).get(type_id)
    if element_type is None:
        raise PlacementError("That element type is not known here.")
    if type_id == "start":
        raise PlacementError("Set the start tile with the Tile tool.")
    name = element_type["name"]
    spot = spot_of(doc, tile)
    _existing(doc, spot)
    found = [e for e in doc["elements"] if e["type"] == type_id and e["tile"] == list(spot)]
    counted = _count_field(element_type)
    if found and counted is None:
        raise PlacementError(f"{name} is already placed there.")
    if found:
        element = found[0]
        n = element["attrs"].get("count", 1)
        if n >= min(counted.get("max", MAX_COUNT), MAX_COUNT):
            raise PlacementError(f"{name} can't be placed more often on one tile.")
        element["attrs"]["count"] = n + 1
        return element
    new_id = _next_id(doc, type_id, spot)
    element = placing.place(doc, type_id, spot, _free_place(doc, element_type, spot))
    element["id"] = new_id
    return element


def _free_place(doc: dict, element_type: dict, spot) -> str | None:
    """The first wall or corner of the tile not taken by an element, for a type placed on one."""
    key = {"wall": SIDES, "corner": map_format.CORNERS}.get(element_type["placement"])
    if key is None:
        return None
    taken = {e.get("wall") or e.get("corner") for e in doc["elements"] if e["tile"] == list(spot)}
    return next((p for p in key if p not in taken), key[0])


def remove_element(doc: dict, type_id: str, tile) -> None:
    """Take one placement of ``type_id`` off ``tile`` (a count goes down by one)."""
    from rescue.maps import maze_placement as placing

    element_type = placing.types_of(doc).get(type_id) or {"name": type_id, "fields": []}
    found = [e for e in doc["elements"] if e["type"] == type_id and e["tile"] == list(tile)]
    if not found:
        raise PlacementError(f"There is no {element_type['name']} there.")
    element = found[-1]
    n = element["attrs"].get("count", 1)
    if _count_field(element_type) and isinstance(n, int) and n > 1:
        element["attrs"]["count"] = n - 1
    else:
        doc["elements"].remove(element)


# --- the evacuation zone's walls ------------------------------------------------------------


def has_wall(doc: dict, x: int, y: int, z: int, side: str) -> bool:
    """Whether a wall is drawn on the edge (the field's border is no wall of a Line map)."""
    if is_border(doc, x, y, z, side):
        return False
    wx, wy, wz, wside = canonical_edge(x, y, z, side)
    return any(
        w["x"] == wx and w["y"] == wy and w["z"] == wz and w["side"] == wside for w in doc["walls"]
    )


def set_wall(doc: dict, tile, side: str, on: bool) -> bool:
    """Set or clear the wall on the edge ``side`` of ``tile``; whether anything changed. A wall goes
    only on an edge that touches an evacuation-zone tile."""
    x, y, z = spot_of(doc, tile)
    if side not in SIDES:
        raise PlacementError("Choose a tile edge.")
    if is_border(doc, x, y, z, side):
        raise PlacementError("The outer edge of the map can't have a wall.")
    if has_wall(doc, x, y, z, side) == on:
        return False
    wx, wy, wz, wside = canonical_edge(x, y, z, side)
    if on:
        dx, dy = _DELTA[side]
        if not (is_zone(doc, (x, y, z)) or is_zone(doc, (x + dx, y + dy, z))):
            raise PlacementError("A wall can only go on an edge that touches the evacuation zone.")
        doc["walls"].append({"x": wx, "y": wy, "z": wz, "side": wside})
        doc["walls"].sort(key=lambda w: (w["z"], w["y"], w["x"], w["side"] != "north"))
    else:
        doc["walls"] = [
            w for w in doc["walls"] if (w["x"], w["y"], w["z"], w["side"]) != (wx, wy, wz, wside)
        ]
    return True
