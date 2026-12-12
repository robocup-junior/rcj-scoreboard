"""Bridge between the map document (:mod:`rescue.maps.format`) and the CMS-shaped JSON the first
Line and Maze map editors, the old judge screens and the PNG export speak.

INTERNAL, TEMPORARY: delete when the new Maze and Line builders (B1, B2) and the new judge screens
(S12) land. Nothing else may learn this shape.

* :func:`to_editor` turns a document into the editor's JSON (a lattice of cells for Maze, tiles
  keyed ``"x,y,z"`` for Line). A victim is a tile edge whose marker is the **element type id**
  (``"None"``: no victim); the editor's palette is fed from the types in force, so no marker is
  named here. ``victimInfo`` (read only) gives the judge screen each victim's name and state.
* :func:`from_editor` turns what the editor posts back into a document, pruning what is out of the
  map (the old editors were tolerant) and keeping what the editor cannot show (the attributes of a
  placement and the walls of a Line map) from the map as it was stored.
"""

from __future__ import annotations

import re

from rescue.judge.rows import maze_victims
from rescue.maps import format as map_format
from rescue.maps import maze_linear
from rescue.maps import model as map_model
from rescue.rules.layout import element_types as et

#: Directions the editors write -> the document's sides, and back.
SIDE = {"top": "north", "right": "east", "bottom": "south", "left": "west"}
CMS_SIDE = {side: cms for cms, side in SIDE.items()}
EDGES = tuple(SIDE)
DEGREES = {"top": 0, "right": 90, "bottom": 180, "left": 270}
SIDE_OF_DEGREES = {deg: SIDE[cms] for cms, deg in DEGREES.items()}
#: The yes/no fields of a Maze tile cell: each is an element type of the same id.
TILE_FLAGS = ("checkpoint", "black", "speedbump", "blue", "red", "ramp", "steps")
#: Maze league types: Entry has no elevated terrain and no victims (the first normalizer cleared them).
ENTRY_REFUSED = ("steps", "ramp", "blue")
RING_KEYS = ("ring1", "ring2", "ring3", "ring4", "ring5")
#: The Line tile designs that are the evacuation zone.
EVAC_DESIGNS = frozenset(
    {"58cfd6549792e9313b1610e1", "58cfd6549792e9313b1610e2", "58cfd6549792e9313b1610e3"}
)
DEFAULT_TILE_SET = "5c19d2439590f2d68b15b302"
NO_VICTIM = "None"
_RING_COLOURS = et.COGNITIVE_RINGS["colours"]
#: What a ring the editor left empty or wrong becomes: the colour worth nothing.
_RING_ZERO = next(c for c, v in _RING_COLOURS.items() if v == 0)
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,59}$")
_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def _line_store() -> dict[str, tuple[str, str]]:
    """Built-in Line type id -> (kind, last path segment) of where the editor keeps it on a tile."""
    return {
        t["id"]: (t["store"]["kind"], t["store"]["path"].rsplit(".", 1)[-1])
        for t in et.BUILTIN["line"]().values()
        if t["store"]["kind"] in ("count", "flag", et.GRAPHICS)
    }


def _int(value, default=0) -> int:
    try:
        return int(value)
    except TypeError, ValueError, OverflowError:
        return default


def _coords(key) -> tuple[int, int, int] | None:
    try:
        x, y, z = (int(part) for part in str(key).split(","))
    except ValueError:
        return None
    return x, y, z


def lattice_key(tile_key: str) -> str:
    """The editor's cell key (``"2x+1,2y+1,z"``) of a document tile key (``"x,y,z"``)."""
    x, y, z = (int(part) for part in tile_key.split(","))
    return f"{2 * x + 1},{2 * y + 1},{z}"


def editor_definition(map_row, types: dict | None = None) -> dict:
    """The editor JSON of a ``RescueMap`` row (an empty map of its size when it holds no document)."""
    return to_editor(map_model.load(map_row), types)


# --- document -> editor ---------------------------------------------------------------------


def to_editor(doc: dict, types: dict | None = None) -> dict:
    """The CMS-shaped JSON of ``doc``. ``types``: the element types in force (default the standard
    set), which decide the walled tiles of the linear / floating cells and the victims' names."""
    league = doc["league"]
    types = et.types_in_force(league, types)
    return _line_editor(doc) if league == "line" else _maze_editor(doc, types)


def _head(doc: dict) -> dict:
    size = doc["size"]
    return {
        "name": doc["name"],
        "width": size["width"],
        "length": size["length"],
        "height": size["floors"],
        "duration": doc["duration"],
        "finished": doc["finished"],
    }


def _spot(value) -> dict:
    return (
        {"x": value["x"], "y": value["y"], "z": value["z"]}
        if value
        else {"x": -1, "y": -1, "z": -1}
    )


def _line_editor(doc: dict) -> dict:
    designs, store = doc["tile_set"]["designs"], _line_store()
    on_tile: dict[str, dict] = {}
    extra = []
    for e in doc["elements"]:
        where = map_model.tile_key(e["tile"])
        found = store.get(e["type"])
        if found and found[0] != et.GRAPHICS:
            items = on_tile.setdefault(where, {})
            items[found[1]] = items.get(found[1], 0) + map_model.count_of(e)
        else:
            extra.append({"id": e["id"], "type": e["type"], "tile": where})
    graphics = {t: path for t, (kind, path) in store.items() if kind == et.GRAPHICS}
    tiles = {}
    for t in doc["tiles"]:
        design = designs[t["design"]]
        items = on_tile.get(map_model.tile_key(t), {})
        tiles[map_model.tile_key(t)] = {
            "x": t["x"],
            "y": t["y"],
            "z": t["z"],
            "rot": t["rotation"],
            "tileType": {
                "_id": t["design"],
                "image": design["image"] or "tile-0.png",
                **{path: design["attrs"].get(type_id, 0) for type_id, path in graphics.items()},
                "paths": {CMS_SIDE[a]: CMS_SIDE[b] for a, b in design["paths"].items()},
            },
            "items": {
                "obstacles": items.get("obstacles", 0),
                "speedbumps": items.get("speedbumps", 0),
                "rampPoints": bool(items.get("rampPoints")),
            },
            "checkPoint": bool(items.get("checkPoint")),
            "index": list(t["index"]),
            "next": [map_model.tile_key(s) for s in t["next"]],
            "next_dir": [CMS_SIDE[d] for d in t["next_dir"]],
            "levelUp": CMS_SIDE.get(t["level_up"]),
            "levelDown": CMS_SIDE.get(t["level_down"]),
            "evacEntrance": DEGREES.get(CMS_SIDE.get(t["evac_entrance"]), -1),
            "evacExit": DEGREES.get(CMS_SIDE.get(t["evac_exit"]), -1),
        }
    return {
        **_head(doc),
        "tileSet": doc["tile_set"]["id"] or DEFAULT_TILE_SET,
        "startTile": _spot(doc["start"]),
        "startTile2": _spot(doc["start2"]),
        "tiles": tiles,
        "victims": dict(doc["victims"]),
        "indexCount": doc["path"]["count"],
        "EvacuationAreaLoPIndex": doc["path"]["evacuation_lop_index"],
        "elements": extra,
    }


def _empty_tile(floor) -> dict:
    return {
        **dict.fromkeys(TILE_FLAGS, False),
        "victims": dict.fromkeys(EDGES, NO_VICTIM),
        "cognitiveTargets": dict.fromkeys(EDGES),
        "changeFloorTo": floor,
    }


def _maze_editor(doc: dict, types: dict) -> dict:
    width, length, floors = map_model.size(doc)
    stairs = {(t["x"], t["y"], t["z"]): t["stairs_to"] for t in doc["tiles"]}
    cells, tiles = {}, {}
    for z in range(floors):
        for y in range(length):
            for x in range(width):
                tile = _empty_tile(stairs.get((x, y, z)))
                tiles[x, y, z] = tile
                cells[f"{2 * x + 1},{2 * y + 1},{z}"] = {
                    "isTile": True,
                    "isWall": False,
                    "tile": tile,
                }
        wall = {"isTile": False, "isWall": True, "halfWall": 0}
        for x in range(width):
            cells[f"{2 * x + 1},0,{z}"] = dict(wall)
            cells[f"{2 * x + 1},{2 * length},{z}"] = dict(wall)
        for y in range(length):
            cells[f"0,{2 * y + 1},{z}"] = dict(wall)
            cells[f"{2 * width},{2 * y + 1},{z}"] = dict(wall)
    for w in doc["walls"]:
        x, y, z = w["x"], w["y"], w["z"]
        key = f"{2 * x + 1},{2 * y},{z}" if w["side"] == "north" else f"{2 * x},{2 * y + 1},{z}"
        cells[key] = {"isTile": False, "isWall": True, "halfWall": 0}
    extra = []
    for e in doc["elements"]:
        tile = tiles.get(tuple(e["tile"]))
        edge = CMS_SIDE.get(e.get("edge"))
        if edge:
            tile["victims"][edge] = e["type"]
            rings = e["attrs"].get("rings")
            if isinstance(rings, list) and len(rings) == len(RING_KEYS):
                tile["cognitiveTargets"][edge] = {"rings": dict(zip(RING_KEYS, rings, strict=True))}
        elif e["type"] in TILE_FLAGS:
            tile[e["type"]] = True
        else:
            extra.append(
                {
                    "id": e["id"],
                    "type": e["type"],
                    "tile": lattice_key(map_model.tile_key(e["tile"])),
                }
            )
    start = doc["start"]
    lattice = {
        **_head(doc),
        "leagueType": doc["league_type"],
        "startTile": {"x": 2 * start["x"] + 1, "y": 2 * start["y"] + 1, "z": start["z"]}
        if start
        else {"x": 0, "y": 0, "z": 0},
        "cells": cells,
        "elements": extra,
    }
    maze_linear.recalculate(lattice, types)
    _victim_info(doc, types, tiles)
    return lattice


def _victim_info(doc, types, tiles) -> None:
    """``victimInfo[edge] = {name, state}`` on each tile that has a victim (read only: the old
    judge screen shows them; the editors ignore it and :func:`from_editor` never reads it)."""
    for row in maze_victims(doc, types):
        tile = tiles[tuple(int(p) for p in row["tile"].split(","))]
        name = (types.get(row["type"]) or {}).get("name", row["type"])
        tile.setdefault("victimInfo", {})[CMS_SIDE[row["edge"]]] = {
            "name": name,
            "state": row["state"],
        }


def tile_problem(tile: dict, z: int) -> str | None:
    """Why the editor's Maze ``tile`` (on floor ``z``) cannot be saved, or None."""
    floor = tile["changeFloorTo"]
    special = (floor is not None and floor != z) or any(tile[f] for f in TILE_FLAGS)
    if special and any(tile["victims"][e] != NO_VICTIM for e in EDGES):
        return (
            "a victim marker can't share a cell with "
            "checkpoint/black/steps/speedbump/ramp/blue/red/an active floor transition."
        )
    if tile["black"] and tile["checkpoint"]:
        return "a tile can't be both black and a checkpoint."
    if tile["black"] and tile["steps"]:
        return "a tile can't be both black and steps."
    return None


# --- editor -> document ---------------------------------------------------------------------


def from_editor(payload, instance=None) -> dict:
    """The map document of what an old editor posted. ``instance``: the ``RescueMap`` row, for the
    league, the size and name when the payload has none, and the stored document, whose attributes
    and Line walls are kept. Raises :class:`rescue.maps.format.MapFormatError`."""
    if not isinstance(payload, dict):
        raise map_format.MapFormatError("Map data must be a JSON object.")
    league = (
        instance.stage.stage_type
        if instance is not None and getattr(instance, "stage", None) is not None
        else ("maze" if "cells" in payload else "line")
    )
    base = None
    if instance is not None and map_format.is_map(instance.definition):
        try:
            base = map_format.read(instance.definition)
        except map_format.MapFormatError:
            base = None
    size = tuple(
        max(_int(payload.get(key) or getattr(instance, attr, 1) or 1, 1), 1)
        for key, attr in (("width", "width"), ("length", "length"), ("height", "height"))
    )
    doc = {
        "format": map_format.FORMAT,
        "version": map_format.VERSION,
        "league": league,
        "name": str(payload.get("name") or getattr(instance, "name", "") or "")[:200],
        "duration": max(
            _int(
                payload.get("duration")
                or payload.get("duration_seconds")
                or getattr(instance, "duration_seconds", 480)
                or 480
            ),
            0,
        ),
        "finished": bool(payload.get("finished") or payload.get("is_finished")),
        "size": {"width": size[0], "length": size[1], "floors": size[2]},
    }
    if league == "maze":
        _maze_document(doc, payload, size)
    else:
        _line_document(doc, payload, size, base)
    _keep_attrs(doc, base)
    return map_format.read(doc)


def _keep_attrs(doc: dict, base: dict | None) -> None:
    """What the editor cannot show survives its save: the attributes of a placement stay."""
    if base is None:
        return
    stored = {e["id"]: e for e in base["elements"]}
    for e in doc["elements"]:
        old = stored.get(e["id"])
        if old and old["type"] == e["type"]:
            e["attrs"] = {**old["attrs"], **e["attrs"]}


def _in(size, x, y, z) -> bool:
    return 0 <= x < size[0] and 0 <= y < size[1] and 0 <= z < size[2]


def _start(raw, size, *, lattice=False):
    raw = raw if isinstance(raw, dict) else {}
    x, y, z = _int(raw.get("x"), -1), _int(raw.get("y"), -1), _int(raw.get("z"), -1)
    if lattice:
        if x % 2 != 1 or y % 2 != 1:
            return None
        x, y = (x - 1) // 2, (y - 1) // 2
    return {"x": x, "y": y, "z": z} if _in(size, x, y, z) else None


def _marker_elements(raw_elements, size, tiles=None, *, lattice=False) -> list[dict]:
    """The generic elements the editors keep in ``elements`` (``{id, type, tile: "x,y,z"}``): those
    that fit the map, once per id; ``tiles``: the placed tiles of a Line map, whose elements go with
    them; ``lattice``: Maze, the tile is a cell key of the lattice."""
    out, seen = [], set()
    for raw in raw_elements if isinstance(raw_elements, list) else []:
        spot = _coords(raw.get("tile")) if isinstance(raw, dict) else None
        if spot is not None and lattice:
            spot = (
                ((spot[0] - 1) // 2, (spot[1] - 1) // 2, spot[2])
                if spot[0] % 2 and spot[1] % 2
                else None
            )
        if spot is None or not _in(size, *spot) or (tiles is not None and spot not in tiles):
            continue
        if not isinstance(raw.get("id"), str) or raw["id"] in seen:
            continue
        if not isinstance(raw.get("type"), str) or not _NAME.match(raw["type"]):
            continue
        edge = SIDE.get(raw.get("edge"), raw.get("edge"))
        if edge is not None and edge not in map_format.SIDES:
            continue
        seen.add(raw["id"])
        out.append(
            {
                "id": raw["id"],
                "type": raw["type"],
                "tile": list(spot),
                **({"edge": edge} if edge else {}),
                "attrs": {},
            }
        )
    return out


def _element(type_id, spot, n=0, **attrs) -> dict:
    x, y, z = spot
    return {"id": f"{type_id}@{x},{y},{z}#{n}", "type": type_id, "tile": [x, y, z], "attrs": attrs}


def _maze_document(doc: dict, payload: dict, size) -> None:
    width, length, floors = size
    entry = payload.get("leagueType") == "entry"
    doc["league_type"] = "entry" if entry else "standard"
    doc["start"] = _start(payload.get("startTile"), size, lattice=True)
    tiles, walls, elements = [], [], []
    cells = payload.get("cells")
    for key, cell in sorted((cells if isinstance(cells, dict) else {}).items()):
        spot = _coords(key)
        if spot is None or not isinstance(cell, dict):
            continue
        x, y, z = spot
        if x < 0 or y < 0 or not 0 <= z < floors or x > 2 * width or y > 2 * length:
            continue
        if x % 2 == 1 and y % 2 == 1:
            tile = cell.get("tile") if isinstance(cell.get("tile"), dict) else cell
            _maze_tile(tile, ((x - 1) // 2, (y - 1) // 2, z), entry, tiles, elements)
        elif (x % 2) != (y % 2) and cell.get("isWall"):
            if y % 2 == 0 and 0 < y < 2 * length:
                walls.append({"x": (x - 1) // 2, "y": y // 2, "z": z, "side": "north"})
            elif x % 2 == 0 and 0 < x < 2 * width:
                walls.append({"x": x // 2, "y": (y - 1) // 2, "z": z, "side": "west"})
    doc["tiles"], doc["walls"] = tiles, walls
    doc["elements"] = elements + _marker_elements(payload.get("elements"), size, lattice=True)


def _maze_tile(raw: dict, spot, entry: bool, tiles: list, elements: list) -> None:
    x, y, z = spot
    floor = _int(raw.get("changeFloorTo"), -1)
    if floor >= 0 and floor != z:
        tiles.append({"x": x, "y": y, "z": z, "stairs_to": floor})
    for flag in TILE_FLAGS:
        if raw.get(flag) in (True, 1) and not (entry and flag in ENTRY_REFUSED):
            elements.append(_element(flag, spot))
    victims = raw.get("victims") if isinstance(raw.get("victims"), dict) else {}
    targets = raw.get("cognitiveTargets") if isinstance(raw.get("cognitiveTargets"), dict) else {}
    for edge in EDGES:
        marker = victims.get(edge)
        if entry or not isinstance(marker, str) or marker == NO_VICTIM or not _NAME.match(marker):
            continue
        attrs = {}
        rings = (
            (targets.get(edge) or {}).get("rings") if isinstance(targets.get(edge), dict) else None
        )
        if isinstance(rings, dict):
            attrs["rings"] = [
                rings.get(k) if rings.get(k) in _RING_COLOURS else _RING_ZERO for k in RING_KEYS
            ]
        element = _element(marker, spot, SIDE[edge], **attrs)
        element["edge"] = SIDE[edge]
        elements.append(element)


def _line_document(doc: dict, payload: dict, size, base: dict | None) -> None:
    store = _line_store()
    graphics = {path: type_id for type_id, (kind, path) in store.items() if kind == et.GRAPHICS}
    items_of = {path: type_id for type_id, (kind, path) in store.items() if kind != et.GRAPHICS}
    designs, tiles, elements = {}, [], []
    raw_tiles = payload.get("tiles")
    for key, raw in sorted((raw_tiles if isinstance(raw_tiles, dict) else {}).items()):
        spot = _coords(key)
        tile_type = raw.get("tileType") if isinstance(raw, dict) else None
        if spot is None or not _in(size, *spot) or not isinstance(tile_type, dict):
            continue
        design_id = str(tile_type.get("_id") or "")
        if not _NAME.match(design_id):
            continue
        image = tile_type.get("image")
        design = {
            "image": image if isinstance(image, str) and _IMAGE.match(image) else "tile-0.png",
            "paths": {
                SIDE[a]: SIDE[b]
                for a, b in (
                    tile_type["paths"] if isinstance(tile_type.get("paths"), dict) else {}
                ).items()
                if a in SIDE and b in SIDE
            },
            "attrs": {
                type_id: n
                for path, type_id in graphics.items()
                if (n := min(max(_int(tile_type.get(path)), 0), 99))
            },
            "zone": design_id in EVAC_DESIGNS,
        }
        design_id = _design_id(designs, design_id, design)
        items = raw.get("items") if isinstance(raw.get("items"), dict) else {}
        for path, type_id in items_of.items():
            value = items.get(path) if path != "checkPoint" else raw.get("checkPoint")
            count = 1 if value is True else (0 if value is False else max(_int(value), 0))
            if count:
                attrs = {"count": min(count, 99)} if store[type_id][0] == "count" else {}
                elements.append(_element(type_id, spot, 0, **attrs))
        tiles.append(
            {
                "x": spot[0],
                "y": spot[1],
                "z": spot[2],
                "design": design_id,
                "rotation": _int(raw.get("rot")) % 360 // 90 * 90,
                "index": [_int(i) for i in _list(raw.get("index")) if _int(i, -1) >= 0],
                "next": [s for n in _list(raw.get("next")) if (s := _coords(n)) and _in(size, *s)],
                "next_dir": [SIDE[d] for d in _list(raw.get("next_dir")) if d in SIDE],
                "level_up": SIDE.get(raw.get("levelUp")),
                "level_down": SIDE.get(raw.get("levelDown")),
                "evac_entrance": _side_of(raw.get("evacEntrance")),
                "evac_exit": _side_of(raw.get("evacExit")),
            }
        )
    doc["start"] = _start(payload.get("startTile"), size)
    doc["start2"] = _start(payload.get("startTile2"), size)
    victims = payload.get("victims") if isinstance(payload.get("victims"), dict) else {}
    doc["victims"] = {k: max(_int(victims.get(k)), 0) for k in ("live", "dead")}
    doc["path"] = {
        "count": max(_int(payload.get("indexCount")), 0),
        "evacuation_lop_index": max(_int(payload.get("EvacuationAreaLoPIndex")), 0),
    }
    tile_set = payload.get("tileSet")
    doc["tile_set"] = {
        "id": tile_set if isinstance(tile_set, str) and len(tile_set) <= 200 else "",
        "designs": designs,
    }
    doc["tiles"] = tiles
    placed = {(t["x"], t["y"], t["z"]) for t in tiles}
    doc["elements"] = elements + _marker_elements(payload.get("elements"), size, placed)
    doc["walls"] = _kept_walls(base, size, designs, tiles)


def _side_of(degrees) -> str | None:
    """The side the editor's 0 / 90 / 180 / 270 (-1: none) stands for."""
    return None if isinstance(degrees, bool) else SIDE_OF_DEGREES.get(degrees)


def _design_id(designs: dict, wanted: str, design: dict) -> str:
    """``wanted``, or ``wanted-1``, ``wanted-2`` ... when another tile has used that id for a
    different design (the editor's tiles carry their own counts); the design is recorded."""
    candidate, n = wanted, 0
    while candidate in designs and designs[candidate] != design:
        n += 1
        candidate = f"{wanted}-{n}"
    designs[candidate] = design
    return candidate


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _kept_walls(base, size, designs, tiles) -> list[dict]:
    """The Line walls of the stored map that still touch an evacuation-zone tile (the editor has no
    wall tool, so it never sends any)."""
    if base is None:
        return []
    zone = {(t["x"], t["y"], t["z"]) for t in tiles if designs[t["design"]]["zone"]}
    kept = []
    for w in base["walls"]:
        x, y, z = w["x"], w["y"], w["z"]
        beside = (x, y - 1, z) if w["side"] == "north" else (x - 1, y, z)
        if _in(size, x, y, z) and ((x, y, z) in zone or beside in zone):
            kept.append(w)
    return kept
