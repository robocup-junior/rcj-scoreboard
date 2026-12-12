"""Placing on a Line map document: tiles from the tile set, turning them, floor changes, elements,
the start and restart tiles, and the evacuation zone's walls.

Every function edits a document (:mod:`rescue.maps.format`) in place and raises
:class:`rescue.maps.elements.PlacementError` with the sentence the builder shows.
``static/js/rescue_line_model.js`` does the same in the browser;
``rescue/tests/fixtures/line_placement.json`` holds cases both must answer the same way.

A **palette design** is what the builder offers from the tile set: ``{id, image, paths, attrs, zone,
goal?, name?, drawing?}`` (``id`` the key the document's ``tile_set.designs`` keeps it under). Placing
a tile copies the design into the document, so a map file carries every design its tiles use. What a
type is (a count, a flag, a picture's own attribute) comes from the element types in force, never
from a type's name.
"""

from __future__ import annotations

from rescue.maps import format as map_format
from rescue.maps.elements import PlacementError
from rescue.maps.maze_placement import canonical_edge, default_attrs, is_border

SIDES = map_format.SIDES
_DELTA = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
#: What a design carries into a map's file.
DESIGN_KEYS = ("image", "paths", "attrs", "zone", "goal", "name", "drawing")
MAX_COUNT = 99


def _inside(doc: dict, x: int, y: int, z: int) -> bool:
    size = doc["size"]
    return 0 <= x < size["width"] and 0 <= y < size["length"] and 0 <= z < size["floors"]


def _spot(doc: dict, tile) -> tuple[int, int, int]:
    x, y, z = tile
    if not _inside(doc, x, y, z):
        raise PlacementError("That is not a tile of this map.")
    return x, y, z


def tile_at(doc: dict, tile) -> dict | None:
    x, y, z = tile
    return next((t for t in doc["tiles"] if (t["x"], t["y"], t["z"]) == (x, y, z)), None)


def _existing(doc: dict, tile) -> dict:
    found = tile_at(doc, _spot(doc, tile))
    if found is None:
        raise PlacementError("Place a tile there first.")
    return found


def is_zone(doc: dict, tile) -> bool:
    """Whether the tile at ``tile`` is an evacuation-zone tile."""
    found = tile_at(doc, tile)
    return bool(found and doc["tile_set"]["designs"].get(found["design"], {}).get("zone"))


# --- tiles ----------------------------------------------------------------------------------


def _embedded(design: dict) -> dict:
    out = {k: design[k] for k in DESIGN_KEYS if design.get(k) not in (None, "", {}, False)}
    out.setdefault("image", "")
    out.setdefault("paths", {})
    out.setdefault("attrs", {})
    out.setdefault("zone", False)
    return out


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


def _blank_tile(x: int, y: int, z: int, design: str, rotation: int = 0) -> dict:
    return {
        "x": x,
        "y": y,
        "z": z,
        "design": design,
        "rotation": rotation,
        "index": [],
        "next": [],
        "next_dir": [],
        "level_up": None,
        "level_down": None,
        "evac_entrance": None,
        "evac_exit": None,
    }


def place_tile(doc: dict, palette: dict, design_id: str, tile) -> dict:
    """Put the design ``design_id`` of ``palette`` on ``tile``. A tile already there is replaced and
    keeps its turn, its floor changes and what is placed on it; a new tile is not turned."""
    x, y, z = _spot(doc, tile)
    design = palette.get(design_id)
    if design is None:
        raise PlacementError("That tile is not in the tile set.")
    doc["tile_set"]["designs"][design_id] = _embedded(design)
    old = tile_at(doc, (x, y, z))
    if old is None:
        doc["tiles"].append(_blank_tile(x, y, z, design_id))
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


def remove_tile(doc: dict, tile) -> None:
    """Take the tile off the map with what is placed on it, its start marks and the zone walls it
    carried."""
    found = tile_at(doc, _spot(doc, tile))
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


def set_level(doc: dict, tile, which: str, side: str | None) -> None:
    """Make the tile lead up (``which`` ``up``) or down (``down``) a floor through ``side`` (None:
    it does not). A side leads one way: the other direction gives it up."""
    found = _existing(doc, tile)
    if which not in ("up", "down"):
        raise PlacementError("Choose up or down.")
    if side is not None and side not in SIDES:
        raise PlacementError("Choose a tile edge.")
    if side is not None:
        if which == "up" and found["z"] + 1 >= doc["size"]["floors"]:
            raise PlacementError("There is no floor above.")
        if which == "down" and found["z"] == 0:
            raise PlacementError("There is no floor below.")
        other = "level_down" if which == "up" else "level_up"
        if found[other] == side:
            found[other] = None
    found[f"level_{which}"] = side


# --- elements -------------------------------------------------------------------------------


def _count_attribute(element_type: dict) -> dict | None:
    return next(
        (
            a
            for a in element_type.get("attributes") or []
            if a.get("key") == "count" and a.get("source") in (None, "map")
        ),
        None,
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


def _here(doc: dict, type_id: str, spot) -> list[dict]:
    return [e for e in doc["elements"] if e["type"] == type_id and e["tile"] == list(spot)]


def place_element(doc: dict, types: dict, type_id: str, tile) -> dict:
    """Add one placement of ``type_id`` on the placed tile ``tile``. A type with a ``count`` attribute
    counts up (an obstacle, a speed bump); any other type is placed once."""
    element_type = types.get(type_id)
    if element_type is None:
        raise PlacementError("That element type is not known here.")
    name, kind = element_type["name"], (element_type.get("store") or {}).get("kind")
    if kind == "start":
        raise PlacementError("Set the start tile with the Tile tool.")
    if kind == "graphics":
        raise PlacementError(f"{name} comes from the tile picture, not from a placement.")
    spot = _spot(doc, tile)
    _existing(doc, spot)
    found = _here(doc, type_id, spot)
    counted = _count_attribute(element_type)
    if found and counted is None:
        raise PlacementError(f"{name} is already placed there.")
    if found:
        element = found[0]
        n = element["attrs"].get("count", 1)
        if n >= min(counted.get("max", MAX_COUNT), MAX_COUNT):
            raise PlacementError(f"{name} can't be placed more often on one tile.")
        element["attrs"]["count"] = n + 1
        return element
    element = {
        "id": _next_id(doc, type_id, spot),
        "type": type_id,
        "tile": list(spot),
        "attrs": default_attrs(element_type),
    }
    doc["elements"].append(element)
    return element


def remove_element(doc: dict, types: dict, type_id: str, tile) -> None:
    """Take one placement of ``type_id`` off ``tile`` (a count goes down by one)."""
    element_type = types.get(type_id) or {"name": type_id}
    found = _here(doc, type_id, tile)
    if not found:
        raise PlacementError(f"There is no {element_type['name']} there.")
    element = found[-1]
    n = element["attrs"].get("count", 1)
    if _count_attribute(element_type) and isinstance(n, int) and n > 1:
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
    x, y, z = _spot(doc, tile)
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
