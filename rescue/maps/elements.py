"""Placing elements on a Line map: where each kind of element type lives and the rules around it.

An element type (``rescue.rules.layout.element_types``) says where its placements are kept
(``store``): a count or a flag on a tile (a ramp is ``tile.items.rampPoints``, so the CMS import and
export keep working) or ``definition.elements`` for a type the organizer's rule set added (a marker
with an id ``<type>@x,y,z#<n>``, never reused for another type on one map).
``static/js/rescue_map_placement.js`` does the placing in the browser with the same rules;
``rescue/tests/fixtures/map_elements.json`` holds cases both must give the same answer on.

Everything here is a pure function of a normalized Line definition and edits it in place. Maze maps
are documents and are placed on through :mod:`rescue.maps.maze_placement`.
"""

from __future__ import annotations

import re

LINE, MAZE = "line", "maze"
ELEMENT_ID = re.compile(r"^([^@#]+)@(\d+,\d+,\d+)#(\d+)$")
#: What a Maze entry league's map has no use for: ramps, stairs and blue tiles (and any victim).
ENTRY_REFUSED = ("steps", "ramp", "blue")


class PlacementError(ValueError):
    """The placement is not allowed; the message says why in the words the builder shows."""


def _line_only(kind: str) -> None:
    if kind != LINE:
        raise ValueError("Maze maps are placed on through rescue.maps.maze_placement.")


def tile_key(x: int, y: int, z: int) -> str:
    return f"{x},{y},{z}"


def parse_tile(key) -> tuple[int, int, int]:
    try:
        x, y, z = (int(part) for part in str(key).split(","))
    except ValueError:
        raise PlacementError("That is not a tile.") from None
    return x, y, z


def is_tile_spot(definition: dict, kind: str, x: int, y: int, z: int) -> bool:
    """Whether (x, y, z) is a tile place inside the map."""
    _line_only(kind)
    width, length, height = (definition.get(k) or 1 for k in ("width", "length", "height"))
    return 0 <= z < height and 0 <= x < width and 0 <= y < length


def _tile(definition: dict, kind: str, key: str) -> dict | None:
    x, y, z = parse_tile(key)
    if not is_tile_spot(definition, kind, x, y, z):
        raise PlacementError("That is not a tile of this map.")
    return (definition.get("tiles") or {}).get(tile_key(x, y, z))


def _parent(tile: dict, path: str) -> tuple[dict, str]:
    *head, last = path.split(".")
    for part in head:
        tile = tile.setdefault(part, {})
    return tile, last


def _walk(tile: dict, path: str) -> tuple[dict, str]:
    *head, last = path.split(".")
    for part in head:
        tile = tile.get(part) if isinstance(tile.get(part), dict) else {}
    return tile, last


def next_element_id(definition: dict, type_id: str, key: str) -> str:
    """``<type>@x,y,z#<n>`` with the lowest n above every n the map has used for that type and tile."""
    used = [
        int(m.group(3))
        for e in definition.get("elements") or []
        if (m := ELEMENT_ID.match(e["id"])) and m.group(1) == type_id and m.group(2) == key
    ]
    return f"{type_id}@{key}#{max(used) + 1 if used else 0}"


def _elements_at(definition, type_id, key, edge):
    return [
        e
        for e in definition.get("elements") or []
        if e["type"] == type_id and e["tile"] == key and e.get("edge") == edge
    ]


def place(definition: dict, kind: str, element_type: dict, key: str, edge: str | None = None):
    """Add one placement of ``element_type`` on tile ``key``. Raises :class:`PlacementError` when
    it is not allowed or already there."""
    _line_only(kind)
    store, name = element_type["store"], element_type["name"]
    if store["kind"] == "graphics":
        raise PlacementError(f"{name} comes from the tile picture, not from a placement.")
    tile = _tile(definition, kind, key)
    if tile is None:
        raise PlacementError("Place a tile there first.")
    if store["kind"] == "element":
        if _elements_at(definition, element_type["id"], key, None):
            raise PlacementError(f"{name} is already placed there.")
        definition.setdefault("elements", []).append(
            {
                "id": next_element_id(definition, element_type["id"], key),
                "type": element_type["id"],
                "tile": key,
            }
        )
        return
    parent, last = _parent(tile, store["path"])
    if store["kind"] == "count":
        parent[last] = int(parent.get(last) or 0) + 1
        return
    if parent.get(last):
        raise PlacementError(f"{name} is already placed there.")
    parent[last] = True


def remove(definition: dict, kind: str, element_type: dict, key: str, edge: str | None = None):
    """Take one placement of ``element_type`` off tile ``key`` (a count goes down by one).
    Raises :class:`PlacementError` when there is none."""
    _line_only(kind)
    store, name = element_type["store"], element_type["name"]
    nothing = PlacementError(f"There is no {name} there.")
    if store["kind"] == "element":
        found = _elements_at(definition, element_type["id"], key, None)
        if not found:
            raise nothing
        definition["elements"].remove(found[-1])
        return
    tile = _tile(definition, kind, key)
    if tile is None:
        raise nothing
    if store["kind"] == "graphics":
        raise PlacementError(f"{name} comes from the tile picture, not from a placement.")
    parent, last = _walk(tile, store["path"])
    if not parent.get(last):
        raise nothing
    parent[last] = int(parent[last]) - 1 if store["kind"] == "count" else False


def placements(definition: dict, kind: str, element_type: dict) -> list[dict]:
    """Where ``element_type`` is placed: ``{"tile", "n"}`` in tile order (``n`` the count on the
    tile: a count type's number, 1 otherwise)."""
    _line_only(kind)
    store = element_type["store"]
    found: list[dict] = []
    if store["kind"] == "element":
        for e in definition.get("elements") or []:
            if e["type"] == element_type["id"]:
                found.append({"tile": e["tile"], "n": 1, "id": e["id"]})
        return found
    tiles = definition.get("tiles") or {}
    for key in sorted(tiles, key=lambda k: parse_tile(k)[::-1]):
        parent, last = _walk(tiles[key], store["path"])
        n = int(parent.get(last) or 0)
        if n:
            found.append({"tile": key, "n": n})
    return found


def count(definition: dict, kind: str, element_type: dict) -> int:
    """How many placements of ``element_type`` the map holds (the sum of a count type's numbers)."""
    return sum(p["n"] for p in placements(definition, kind, element_type))
