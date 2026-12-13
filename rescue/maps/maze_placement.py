"""Placing on a map document: walls, the start tile, floor changes, element types and elements.

Every function edits a document (:mod:`rescue.maps.format`) in place and raises
:class:`rescue.maps.elements.PlacementError` with the sentence the builder shows. What a type is (where
on a tile it sits, whether robots may enter a tile that holds it) comes from the types the document
embeds (``doc["types"]``), never from a type's name. The same functions serve Line maps where they
apply (the placement of an element, a floor change); the Maze builder adds walls and the start tile.

Victim placement rules of the Maze rules (a victim is not put on or next to a black, blue or red
tile, a stair, a ramp or a speed bump) are *checks*, not refusals: :mod:`rescue.maps.checks`.
"""

from __future__ import annotations

from rescue.elements import schema
from rescue.maps import format as map_format
from rescue.maps.elements import ENTRY_REFUSED, PlacementError

SIDES = map_format.SIDES
CORNERS = map_format.CORNERS
_DELTA = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}


def _inside(doc: dict, x: int, y: int, z: int) -> bool:
    size = doc["size"]
    return (
        0 <= x < size["width"]
        and 0 <= y < size["length"]
        and 0 <= z < size["floors"]
        and [x, y] not in doc["holes"]
    )


def spot_of(doc: dict, tile) -> tuple[int, int, int]:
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
    """Whether the edge ``side`` of tile (x, y, z) is the field's outer wall: the edge of the map, or
    the edge between the tile and a hole."""
    dx, dy = _DELTA[side]
    nx, ny = x + dx, y + dy
    size = doc["size"]
    return not (0 <= nx < size["width"] and 0 <= ny < size["length"]) or [nx, ny] in doc["holes"]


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
    x, y, z = spot_of(doc, tile)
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


# --- types ----------------------------------------------------------------------------------


def types_of(doc: dict) -> dict[str, dict]:
    return {t["id"]: t for t in doc["types"]}


def add_type(doc: dict, element_type: dict) -> dict:
    """Embed ``element_type`` (checked, canonical) in the document; a type with the id already there
    is replaced (not a built-in one). The embedded type."""
    try:
        clean = schema.validate_type(element_type)
    except schema.ElementTypeError as error:
        raise PlacementError(str(error)) from error
    if clean["id"] in schema.BUILTIN_TYPES:
        raise PlacementError(f"{clean['name']} is built in and can't be changed.")
    doc["types"] = [t for t in doc["types"] if t["id"] != clean["id"]] + [clean]
    return clean


def default_attrs(element_type: dict) -> dict:
    """What a new placement of the type starts with: the first option of a choice, a number's
    minimum, a tick off, empty text, rings that are all the colour worth nothing."""
    attrs: dict = {}
    for field in element_type["fields"]:
        kind, key = field["kind"], field["key"]
        if kind == "choice":
            attrs[key] = field["options"][0]
        elif kind == "number":
            attrs[key] = field.get("default", field.get("min", 0))
        elif kind == "tick":
            attrs[key] = False
        elif kind == "text":
            attrs[key] = ""
        elif kind == "rings":
            rule = field["rings"]
            zero = next(
                (c for c, v in rule["colours"].items() if v == 0), next(iter(rule["colours"]))
            )
            attrs[key] = [zero] * rule["count"]  # the state is the rings' (never stored)
    return attrs


# --- elements -------------------------------------------------------------------------------


def _elements_on(doc: dict, tile) -> list[dict]:
    return [e for e in doc["elements"] if e["tile"] == list(tile)]


def element_id(doc: dict, type_id: str, tile, where) -> str:
    """``<type>@x,y,z#<wall, corner or 0>``, with ``-2``, ``-3`` ... added when an imported map used it."""
    base = f"{type_id}@{tile[0]},{tile[1]},{tile[2]}#{where or 0}"
    used = {e["id"] for e in doc["elements"]}
    candidate, n = base, 1
    while candidate in used:
        n += 1
        candidate = f"{base}-{n}"
    return candidate


def _no_entry(element_type: dict | None) -> bool:
    return schema.effect(element_type, "no_entry")


def _where_key(element_type: dict) -> str | None:
    return {"wall": "wall", "corner": "corner"}.get(element_type["placement"])


def place(doc: dict, type_id: str, tile, where: str | None = None) -> dict:
    """Add one placement of ``type_id`` on ``tile`` (and its ``where``: the wall of a type placed on a
    wall, the corner of one placed in a corner); the new element."""
    types = types_of(doc)
    element_type = types.get(type_id)
    if element_type is None:
        raise PlacementError("That element type is not known here.")
    name = element_type["name"]
    if type_id == schema.START:
        raise PlacementError("Set the start tile with the Tile tool.")
    spot = spot_of(doc, tile)
    key = _where_key(element_type)
    allowed = {"wall": SIDES, "corner": CORNERS}.get(element_type["placement"], ())
    if key and where not in allowed:
        raise PlacementError(
            f"Choose a {'tile edge' if key == 'wall' else 'tile corner'} for {name}."
        )
    where = where if key else None
    if doc.get("league_type") == "entry":
        if type_id in ENTRY_REFUSED:
            raise PlacementError("Rescue Maze Entry has no ramps, stairs or blue tiles.")
        if element_type["placement"] == "wall":
            raise PlacementError("Rescue Maze Entry has no victims on the map.")
    here = _elements_on(doc, spot)
    if any(e["type"] == type_id and _where(e) == where for e in here):
        raise PlacementError(f"{name} is already placed there.")
    if key:
        if any(key in e and e[key] == where for e in here):
            raise PlacementError(
                f"There is already an element on the {where} {'edge' if key == 'wall' else key}."
            )
    else:
        blocking = [types[e["type"]] for e in here if not _where(e)]
        if _no_entry(element_type) and blocking:
            raise PlacementError(f"{name} can't share a tile with another tile type.")
        walled = next((t for t in blocking if _no_entry(t)), None)
        if walled:
            raise PlacementError(f"{name} can't go on a {walled['name']}.")
        if _no_entry(element_type) and _is_start(doc, spot):
            raise PlacementError(f"A {name} can't be the start tile.")
    attrs = default_attrs(element_type)
    if type_id == schema.FLOOR_CHANGE:
        others = [f for f in range(doc["size"]["floors"]) if f != spot[2]]
        if not others:
            raise PlacementError("This map has one floor only.")
        attrs["to"] = others[0]
    element = {
        "id": element_id(doc, type_id, spot, where),
        "type": type_id,
        "tile": list(spot),
        **({key: where} if key else {}),
        "attrs": attrs,
    }
    doc["elements"].append(element)
    return element


def _where(element: dict) -> str | None:
    return element.get("wall") or element.get("corner")


def _is_start(doc: dict, spot) -> bool:
    start = doc.get("start")
    return bool(start) and (start["x"], start["y"], start["z"]) == tuple(spot)


def remove(doc: dict, type_id: str, tile, where: str | None = None) -> None:
    """Take the placement of ``type_id`` off ``tile`` (and its wall or corner)."""
    element_type = types_of(doc).get(type_id) or {"name": type_id, "placement": "icon"}
    where = where if _where_key(element_type) else None
    found = [e for e in _elements_on(doc, tile) if e["type"] == type_id and _where(e) == where]
    if not found:
        raise PlacementError(f"There is no {element_type['name']} there.")
    doc["elements"].remove(found[-1])


def set_start(doc: dict, tile) -> None:
    """Make ``tile`` the start tile (the previous one stops being it)."""
    spot = spot_of(doc, tile)
    types = types_of(doc)
    for e in _elements_on(doc, spot):
        if _no_entry(types.get(e["type"])):
            raise PlacementError(f"The start tile can't be a {types[e['type']]['name']}.")
    doc["start"] = {"x": spot[0], "y": spot[1], "z": spot[2]}


def clear_start(doc: dict) -> None:
    doc["start"] = None


def set_floor_change(doc: dict, tile, floor: int | None) -> None:
    """Make ``tile`` lead to ``floor`` (None: no floor change). The same x, y on ``floor`` is the
    partner, derived: nothing is stored there."""
    x, y, z = spot_of(doc, tile)
    if floor is not None and not 0 <= floor < doc["size"]["floors"]:
        raise PlacementError("That floor is not on this map.")
    if floor == z:
        raise PlacementError("A floor change leads to another floor.")
    doc["elements"] = [
        e
        for e in doc["elements"]
        if not (e["type"] == schema.FLOOR_CHANGE and e["tile"] == [x, y, z])
    ]
    if floor is not None:
        doc["elements"].append(
            {
                "id": element_id(doc, schema.FLOOR_CHANGE, (x, y, z), None),
                "type": schema.FLOOR_CHANGE,
                "tile": [x, y, z],
                "attrs": {"to": floor},
            }
        )
