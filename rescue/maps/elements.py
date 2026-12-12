"""Placing elements on a map: where each kind of element type lives and the rules around it.

An element type (``rescue.rules.layout.element_types``) says where its placements are kept
(``store``): a count or a flag on a tile (a ramp is ``tile.items.rampPoints``, so the CMS import and
export keep working), a victim marker on a Maze tile edge, or ``definition.elements`` for a type the
organizer's rule set added (a marker with an id ``<type>@x,y,z#<n>``, never reused for another type
on one map). ``static/js/rescue_map_elements.js`` does the placing in the browser with the same
rules; ``rescue/tests/fixtures/map_elements.json`` holds cases both must give the same answer on.

Everything here is a pure function of a normalized definition and edits it in place.
"""

from __future__ import annotations

import re

from rescue.constants import RESCUE_MAZE_TILE_FLAGS, RESCUE_MAZE_VICTIM_EDGES

LINE, MAZE = "line", "maze"
ELEMENT_ID = re.compile(r"^([^@#]+)@(\d+,\d+,\d+)#(\d+)$")
#: Victim marker values a Maze tile holds when nothing is placed on the edge.
NO_VICTIM = "None"
#: What a Maze entry league's map has no use for (the normalizer clears them silently).
ENTRY_REFUSED = ("steps", "ramp", "blue")


class PlacementError(ValueError):
    """The placement is not allowed; the message says why in the words the builder shows."""


def tile_key(x: int, y: int, z: int) -> str:
    return f"{x},{y},{z}"


def parse_tile(key) -> tuple[int, int, int]:
    try:
        x, y, z = (int(part) for part in str(key).split(","))
    except ValueError:
        raise PlacementError("That is not a tile.") from None
    return x, y, z


def is_tile_spot(definition: dict, kind: str, x: int, y: int, z: int) -> bool:
    """Whether (x, y, z) is a tile place inside the map (a Maze tile sits at odd x and y)."""
    width, length, height = (definition.get(k) or 1 for k in ("width", "length", "height"))
    if not 0 <= z < height:
        return False
    if kind == LINE:
        return 0 <= x < width and 0 <= y < length
    return x % 2 == 1 and y % 2 == 1 and 0 < x < 2 * width and 0 < y < 2 * length


def empty_maze_tile() -> dict:
    return {
        **dict.fromkeys(RESCUE_MAZE_TILE_FLAGS, False),
        "victims": dict.fromkeys(RESCUE_MAZE_VICTIM_EDGES, NO_VICTIM),
        "cognitiveTargets": dict.fromkeys(RESCUE_MAZE_VICTIM_EDGES),
        "changeFloorTo": None,
    }


def _tile(definition: dict, kind: str, key: str, *, create: bool) -> dict | None:
    x, y, z = parse_tile(key)
    if not is_tile_spot(definition, kind, x, y, z):
        raise PlacementError("That is not a tile of this map.")
    if kind == LINE:
        return (definition.get("tiles") or {}).get(tile_key(x, y, z))
    cells = definition.setdefault("cells", {}) if create else definition.get("cells") or {}
    cell = cells.get(tile_key(x, y, z))
    if cell and isinstance(cell.get("tile"), dict):
        return cell["tile"]
    if not create:
        return None
    tile = empty_maze_tile()
    cells[tile_key(x, y, z)] = {"isTile": True, "isWall": False, "tile": tile}
    return tile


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


def _special_active(tile: dict, z: int) -> bool:
    floor = tile.get("changeFloorTo")
    return any(tile.get(flag) for flag in RESCUE_MAZE_TILE_FLAGS) or (
        floor is not None and floor != z
    )


def _has_victim(tile: dict) -> bool:
    return any(
        tile["victims"].get(edge, NO_VICTIM) != NO_VICTIM for edge in RESCUE_MAZE_VICTIM_EDGES
    )


def _check_maze_flag(definition: dict, tile: dict, flag: str) -> None:
    if definition.get("leagueType") == "entry" and flag in ENTRY_REFUSED:
        raise PlacementError("Rescue Maze Entry has no ramps, stairs or blue tiles.")
    if _has_victim(tile):
        raise PlacementError(
            "A victim can't share a tile with a checkpoint, black, stairs, speed bump, ramp, "
            "blue or red tile or a floor transition."
        )
    if flag == "black" and (tile.get("checkpoint") or tile.get("steps")):
        raise PlacementError("A black tile can't be a checkpoint or stairs.")
    if flag in ("checkpoint", "steps") and tile.get("black"):
        raise PlacementError("A black tile can't be a checkpoint or stairs.")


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
    """Add one placement of ``element_type`` on tile ``key`` (and tile edge ``edge`` for a type
    that goes on an edge). Raises :class:`PlacementError` when it is not allowed or already there."""
    store, name = element_type["store"], element_type["name"]
    on_edge = element_type.get("place") in ("edge", "wall")
    if on_edge and edge not in RESCUE_MAZE_VICTIM_EDGES:
        raise PlacementError(f"Choose a tile edge for {name}.")
    if not on_edge:
        edge = None
    if store["kind"] == "graphics":
        raise PlacementError(f"{name} comes from the tile picture, not from a placement.")
    if store["kind"] == "element":
        tile = _tile(definition, kind, key, create=False)
        if kind == LINE and tile is None:
            raise PlacementError("Place a tile there first.")
        if _elements_at(definition, element_type["id"], key, edge):
            raise PlacementError(f"{name} is already placed there.")
        entry = {
            "id": next_element_id(definition, element_type["id"], key),
            "type": element_type["id"],
            "tile": key,
        }
        if edge:
            entry["edge"] = edge
        definition.setdefault("elements", []).append(entry)
        return
    tile = _tile(definition, kind, key, create=kind == MAZE)
    if tile is None:
        raise PlacementError("Place a tile there first.")
    z = parse_tile(key)[2]
    if store["kind"] == "victim":
        if definition.get("leagueType") == "entry":
            raise PlacementError("Rescue Maze Entry has no victims on the map.")
        if _special_active(tile, z):
            raise PlacementError(
                "A victim can't share a tile with a checkpoint, black, stairs, speed bump, ramp, "
                "blue or red tile or a floor transition."
            )
        if tile["victims"].get(edge, NO_VICTIM) != NO_VICTIM:
            raise PlacementError(f"There is already a victim on the {edge} edge.")
        tile["victims"][edge] = store["value"]
        if store["value"] == "Cognitive":
            tile["cognitiveTargets"][edge] = {
                "rings": dict.fromkeys(("ring1", "ring2", "ring3", "ring4", "ring5"), "Y")
            }
        return
    parent, last = _parent(tile, store["path"])
    if store["kind"] == "count":
        parent[last] = int(parent.get(last) or 0) + 1
        return
    if parent.get(last):
        raise PlacementError(f"{name} is already placed there.")
    if kind == MAZE:
        _check_maze_flag(definition, tile, store["path"])
    parent[last] = True


def remove(definition: dict, kind: str, element_type: dict, key: str, edge: str | None = None):
    """Take one placement of ``element_type`` off tile ``key`` (a count goes down by one).
    Raises :class:`PlacementError` when there is none."""
    store, name = element_type["store"], element_type["name"]
    on_edge = element_type.get("place") in ("edge", "wall")
    edge = edge if on_edge else None
    nothing = PlacementError(f"There is no {name} there.")
    if store["kind"] == "element":
        found = _elements_at(definition, element_type["id"], key, edge)
        if not found:
            raise nothing
        definition["elements"].remove(found[-1])
        return
    tile = _tile(definition, kind, key, create=False)
    if tile is None:
        raise nothing
    if store["kind"] == "victim":
        if tile["victims"].get(edge) != store["value"]:
            raise nothing
        tile["victims"][edge] = NO_VICTIM
        tile["cognitiveTargets"][edge] = None
        return
    if store["kind"] == "graphics":
        raise PlacementError(f"{name} comes from the tile picture, not from a placement.")
    parent, last = _walk(tile, store["path"])
    if not parent.get(last):
        raise nothing
    parent[last] = int(parent[last]) - 1 if store["kind"] == "count" else False


def placements(definition: dict, kind: str, element_type: dict) -> list[dict]:
    """Where ``element_type`` is placed: ``{"tile", "edge"?, "n"}`` in tile order (``n`` the count
    on the tile: a count type's number, 1 otherwise)."""
    store = element_type["store"]
    found: list[dict] = []
    if store["kind"] == "element":
        for e in definition.get("elements") or []:
            if e["type"] == element_type["id"]:
                found.append(
                    {
                        "tile": e["tile"],
                        **({"edge": e["edge"]} if e.get("edge") else {}),
                        "n": 1,
                        "id": e["id"],
                    }
                )
        return found
    tiles = (
        definition.get("tiles") or {}
        if kind == LINE
        else {
            k: c["tile"]
            for k, c in (definition.get("cells") or {}).items()
            if isinstance(c.get("tile"), dict)
        }
    )
    for key in sorted(tiles, key=lambda k: parse_tile(k)[::-1]):
        tile = tiles[key]
        if store["kind"] == "victim":
            found += [
                {"tile": key, "edge": edge, "n": 1}
                for edge in RESCUE_MAZE_VICTIM_EDGES
                if (tile.get("victims") or {}).get(edge) == store["value"]
            ]
            continue
        parent, last = _walk(tile, store["path"])
        n = int(parent.get(last) or 0)
        if n:
            found.append({"tile": key, "n": n})
    return found


def count(definition: dict, kind: str, element_type: dict) -> int:
    """How many placements of ``element_type`` the map holds (the sum of a count type's numbers)."""
    return sum(p["n"] for p in placements(definition, kind, element_type))


def normalize_elements(raw, definition: dict, kind: str) -> list[dict]:
    """The ``elements`` of a map as the client sent them, cleaned: a well-formed id
    ``<type>@x,y,z#<n>`` that agrees with the entry's type and tile, a tile inside the map (a Line tile that is still placed), an edge
    where one is named, and no id twice. The type is not checked against any rule set: the rule set
    can change, and the map check reports an unknown type."""
    if not isinstance(raw, list):
        return []
    seen, out = set(), []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        match = ELEMENT_ID.match(str(entry.get("id")))
        if not match or entry.get("type") != match.group(1) or entry.get("tile") != match.group(2):
            continue
        x, y, z = (int(part) for part in match.group(2).split(","))
        edge = entry.get("edge")
        if entry["id"] in seen or not is_tile_spot(definition, kind, x, y, z):
            continue
        if kind == LINE and entry["tile"] not in (definition.get("tiles") or {}):
            continue  # its tile was deleted: the marker goes with it
        if edge is not None and edge not in RESCUE_MAZE_VICTIM_EDGES:
            continue
        seen.add(entry["id"])
        out.append(
            {
                "id": entry["id"],
                "type": entry["type"],
                "tile": entry["tile"],
                **({"edge": edge} if edge else {}),
            }
        )
    return out
