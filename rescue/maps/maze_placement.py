"""Placing on a Maze map document: walls, the start tile, floor changes and elements.

Every function edits a document (:mod:`rescue.maps.format`) in place and raises
:class:`rescue.maps.elements.PlacementError` with the sentence the builder shows. What a type is
(which side of a tile it sits on, whether robots may enter a tile that holds it) comes from the
element types in force (:func:`rescue.rules.layout.element_types.types_in_force`), never from a
type's name. ``static/js/rescue_map_model.js`` does the same in the browser;
``rescue/tests/fixtures/maze_placement.json`` holds cases both must answer the same way.

Victim placement rules of the Maze rules (a victim is not put on or next to a black, blue or red
tile, a stair, a ramp or a speed bump) are *checks*, not refusals: :mod:`rescue.maps.checks`.
"""

from __future__ import annotations

from rescue.maps import format as map_format
from rescue.maps.elements import ENTRY_REFUSED, PlacementError
from rescue.maps.rings import rings_state

SIDES = map_format.SIDES
_DELTA = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}


def _inside(doc: dict, x: int, y: int, z: int) -> bool:
    size = doc["size"]
    return 0 <= x < size["width"] and 0 <= y < size["length"] and 0 <= z < size["floors"]


def _spot(doc: dict, tile) -> tuple[int, int, int]:
    x, y, z = tile
    if not _inside(doc, x, y, z):
        raise PlacementError("That is not a tile of this map.")
    return x, y, z


def canonical_edge(x: int, y: int, z: int, side: str) -> tuple[int, int, int, str]:
    """The one name of a tile edge: ``north`` or ``west`` of the tile that owns it."""
    if side == "east":
        return x + 1, y, z, "west"
    if side == "south":
        return x, y + 1, z, "north"
    return x, y, z, side


def is_border(doc: dict, x: int, y: int, z: int, side: str) -> bool:
    """Whether the edge ``side`` of tile (x, y, z) is the field's outer wall."""
    dx, dy = _DELTA[side]
    return not (0 <= x + dx < doc["size"]["width"] and 0 <= y + dy < doc["size"]["length"])


def has_wall(doc: dict, x: int, y: int, z: int, side: str) -> bool:
    if is_border(doc, x, y, z, side):
        return True
    wx, wy, wz, wside = canonical_edge(x, y, z, side)
    return any(
        w["x"] == wx and w["y"] == wy and w["z"] == wz and w["side"] == wside for w in doc["walls"]
    )


def set_wall(doc: dict, tile, side: str, on: bool) -> bool:
    """Set or clear the wall on the edge ``side`` of ``tile``; whether anything changed. The outer
    wall cannot be changed."""
    x, y, z = _spot(doc, tile)
    if side not in SIDES:
        raise PlacementError("Choose a tile edge.")
    if is_border(doc, x, y, z, side):
        raise PlacementError("The outer wall can't be changed.")
    if has_wall(doc, x, y, z, side) == on:
        return False
    wx, wy, wz, wside = canonical_edge(x, y, z, side)
    if on:
        doc["walls"].append({"x": wx, "y": wy, "z": wz, "side": wside})
        doc["walls"].sort(key=lambda w: (w["z"], w["y"], w["x"], w["side"] != "north"))
    else:
        doc["walls"] = [
            w for w in doc["walls"] if (w["x"], w["y"], w["z"], w["side"]) != (wx, wy, wz, wside)
        ]
    return True


def _on_edge(element_type: dict) -> bool:
    return element_type.get("place") in ("edge", "wall")


def _flag(element_type: dict | None, flag: str) -> bool:
    return bool(((element_type or {}).get("flags") or {}).get(flag))


def default_attrs(element_type: dict) -> dict:
    """What a new placement of the type starts with: the first option of a choice, a number's
    minimum, a tick off, rings that are all the colour worth nothing; an attribute the rings decide
    (its ``source`` is ``rings``) follows them."""
    attrs: dict = {}
    for attr in element_type.get("attributes") or []:
        if attr.get("source") not in (None, "map", "rings"):
            continue
        kind, key = attr.get("kind"), attr["key"]
        if kind == "choice" and attr.get("source") != "rings":
            options = attr.get("options") or []
            if options:
                attrs[key] = options[0]
        elif kind == "number":
            attrs[key] = attr.get("default", attr.get("min", 0))
        elif kind == "tick":
            attrs[key] = False
        elif kind == "rings":
            rule = attr["rings"]
            zero = next(c for c, v in rule["colours"].items() if v == 0)
            attrs[key] = [zero] * int(rule.get("count", 5))
            if attr.get("decides"):
                attrs[attr["decides"]] = rings_state(attrs[key], rule)
    return attrs


def _elements_on(doc: dict, tile) -> list[dict]:
    return [e for e in doc["elements"] if e["tile"] == list(tile)]


def element_id(doc: dict, type_id: str, tile, edge: str | None) -> str:
    """``<type>@x,y,z#<edge or 0>``, with ``-2``, ``-3`` ... added when an imported map used it."""
    base = f"{type_id}@{tile[0]},{tile[1]},{tile[2]}#{edge or 0}"
    used = {e["id"] for e in doc["elements"]}
    candidate, n = base, 1
    while candidate in used:
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def place(doc: dict, types: dict, type_id: str, tile, edge: str | None = None) -> dict:
    """Add one placement of ``type_id`` on ``tile`` (and its ``edge`` for a type that sits on an
    edge); the new element."""
    element_type = types.get(type_id)
    if element_type is None:
        raise PlacementError("That element type is not known here.")
    name = element_type["name"]
    if (element_type.get("store") or {}).get("kind") == "start":
        raise PlacementError("Set the start tile with the Tile tool.")
    spot = _spot(doc, tile)
    on_edge = _on_edge(element_type)
    if on_edge and edge not in SIDES:
        raise PlacementError(f"Choose a tile edge for {name}.")
    edge = edge if on_edge else None
    if doc.get("league_type") == "entry":
        if type_id in ENTRY_REFUSED:
            raise PlacementError("Rescue Maze Entry has no ramps, stairs or blue tiles.")
        if on_edge:
            raise PlacementError("Rescue Maze Entry has no victims on the map.")
    here = _elements_on(doc, spot)
    if any(e["type"] == type_id and e.get("edge") == edge for e in here):
        raise PlacementError(f"{name} is already placed there.")
    if on_edge:
        if any(e.get("edge") == edge for e in here):
            raise PlacementError(f"There is already an element on the {edge} edge.")
    else:
        blocking = [
            types.get(e["type"]) for e in here if not e.get("edge") and types.get(e["type"])
        ]
        if _flag(element_type, "no_entry") and blocking:
            raise PlacementError(f"{name} can't share a tile with another tile type.")
        walled = next((t for t in blocking if _flag(t, "no_entry")), None)
        if walled:
            raise PlacementError(f"{name} can't go on a {walled['name']}.")
        if _flag(element_type, "no_entry") and doc.get("start") and _is_start(doc, spot):
            raise PlacementError(f"A {name} can't be the start tile.")
    element = {
        "id": element_id(doc, type_id, spot, edge),
        "type": type_id,
        "tile": list(spot),
        **({"edge": edge} if edge else {}),
        "attrs": default_attrs(element_type),
    }
    doc["elements"].append(element)
    return element


def _is_start(doc: dict, spot) -> bool:
    start = doc.get("start")
    return bool(start) and (start["x"], start["y"], start["z"]) == tuple(spot)


def remove(doc: dict, types: dict, type_id: str, tile, edge: str | None = None) -> None:
    """Take the placement of ``type_id`` off ``tile`` (and ``edge``)."""
    element_type = types.get(type_id) or {"name": type_id}
    edge = edge if _on_edge(element_type) else None
    found = [e for e in _elements_on(doc, tile) if e["type"] == type_id and e.get("edge") == edge]
    if not found:
        raise PlacementError(f"There is no {element_type['name']} there.")
    doc["elements"].remove(found[-1])


def set_start(doc: dict, types: dict, tile) -> None:
    """Make ``tile`` the start tile (the previous one stops being it)."""
    spot = _spot(doc, tile)
    for e in _elements_on(doc, spot):
        if _flag(types.get(e["type"]), "no_entry"):
            raise PlacementError(f"The start tile can't be a {types[e['type']]['name']}.")
    doc["start"] = {"x": spot[0], "y": spot[1], "z": spot[2]}


def clear_start(doc: dict) -> None:
    doc["start"] = None


def set_stairs(doc: dict, tile, floor: int | None) -> None:
    """Make ``tile`` lead to ``floor`` (None, or the tile's own floor: no floor change)."""
    x, y, z = _spot(doc, tile)
    if floor is not None and not 0 <= floor < doc["size"]["floors"]:
        raise PlacementError("That floor is not on this map.")
    doc["tiles"] = [t for t in doc["tiles"] if (t["x"], t["y"], t["z"]) != (x, y, z)]
    if floor is None or floor == z:
        return
    doc["tiles"].append({"x": x, "y": y, "z": z, "stairs_to": floor})
    doc["tiles"].sort(key=lambda t: (t["z"], t["y"], t["x"]))
