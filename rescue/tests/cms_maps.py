"""Test fixtures: the old editors' CMS-shaped JSON as a map document.

The tests build their maps from the CMS-shaped dicts of ``views_helpers`` (``_cms_map_definition``,
``_cms_maze_map_definition``); :func:`from_editor` turns one into the ``rcj-rescue-map`` document the
code under test reads. Production code has no such door: the Line builder writes documents, and the
Maze judge screen's CMS shape is :mod:`rescue.maps.legacy_editor`'s, a Maze document going out only.
"""

from __future__ import annotations

import re

from rescue.elements.seeds import COGNITIVE_RINGS, seed_types
from rescue.maps import format as map_format
from rescue.maps.legacy_editor import EDGES, NO_VICTIM, RING_KEYS, SIDE, TILE_FLAGS

DEGREES = {"top": 0, "right": 90, "bottom": 180, "left": 270}
SIDE_OF_DEGREES = {deg: SIDE[cms] for cms, deg in DEGREES.items()}
#: Maze league types: Entry has no elevated terrain and no victims.
ENTRY_REFUSED = ("steps", "ramp", "blue")  # the old editor's flag names
#: The old editor's evacuation flags of a Line tile become the tile roles of the zone's entrance and
#: exit (D89): the entrance's tile is closed by walls on its other three edges (the door is its north
#: one), the exit tile's line goes on south.
ZONE_DESIGNS = {
    "zone_entrance": {"image": "tile-0.png", "paths": {"north": "north"}, "links": []},
    "zone_exit": {"image": "tile-0.png", "paths": {"south": "south"}, "links": []},
}
_RING_COLOURS = COGNITIVE_RINGS["colours"]
#: What a ring the editor left empty or wrong becomes: the colour worth nothing.
_RING_ZERO = next(c for c, v in _RING_COLOURS.items() if v == 0)
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,59}$")
_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


#: Where the old editor keeps each Line element of a tile: ``tile["items"][name]`` (a count), a flag
#: of the tile, or a count its picture carries (``tileType``): name -> (type id or input id).
LINE_COUNTS = {"speedbumps": "speedbump", "obstacles": "obstacle"}
LINE_FLAGS = {"rampPoints": "ramp", "checkPoint": "checkpoint"}
LINE_PICTURE = {"gaps": "in_gap", "intersections": "in_intersection", "seesaw": "in_seesaw"}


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
        "finished": bool(payload.get("finished") or payload.get("is_finished")),
        "size": {"width": size[0], "length": size[1], "floors": size[2]},
        "types": list(seed_types(league).values()),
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


def _marker_elements(raw_elements, size, known, tiles=None, *, lattice=False) -> list[dict]:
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
        if raw["type"] not in known:  # a type this fixture set does not embed
            continue
        seen.add(raw["id"])
        out.append({"id": raw["id"], "type": raw["type"], "tile": list(spot), "attrs": {}})
    return out


def _element(type_id, spot, n=0, **attrs) -> dict:
    x, y, z = spot
    return {"id": f"{type_id}@{x},{y},{z}#{n}", "type": type_id, "tile": [x, y, z], "attrs": attrs}


def _maze_document(doc: dict, payload: dict, size) -> None:
    width, length, floors = size
    entry = payload.get("leagueType") == "entry"
    doc["league_type"] = "entry" if entry else "standard"
    start = _start(payload.get("startTile"), size, lattice=True)  # the CMS's own field
    walls, elements = [], []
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
            _maze_tile(tile, ((x - 1) // 2, (y - 1) // 2, z), entry, elements)
        elif (x % 2) != (y % 2) and cell.get("isWall"):
            if y % 2 == 0 and 0 < y < 2 * length:
                walls.append({"x": (x - 1) // 2, "y": y // 2, "z": z, "side": "north"})
            elif x % 2 == 0 and 0 < x < 2 * width:
                walls.append({"x": x // 2, "y": (y - 1) // 2, "z": z, "side": "west"})
    if start and not any(e["type"] == "start" for e in elements):  # an editor flag came first
        elements.append(_element("start", (start["x"], start["y"], start["z"])))
    doc["walls"] = walls
    known = {i for i, t in seed_types("maze").items() if t["placement"] in ("icon", "fill")}
    doc["elements"] = elements + _marker_elements(
        payload.get("elements"), size, known, lattice=True
    )


def _maze_tile(raw: dict, spot, entry: bool, elements: list) -> None:
    floor = _int(raw.get("changeFloorTo"), -1)
    if floor >= 0 and floor != spot[2]:
        elements.append(_element("floor_change", spot, to=floor))
    for flag in TILE_FLAGS:
        if raw.get(flag) in (True, 1) and not (entry and flag in ENTRY_REFUSED):
            elements.append(_element("stair" if flag == "steps" else flag, spot))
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
        element["wall"] = SIDE[edge]
        elements.append(element)


def _line_document(doc: dict, payload: dict, size, base: dict | None) -> None:
    designs, tiles, elements = {}, [], []
    zone_cells = [spot for spot in (_coords_of(payload.get("zoneCell")),) if spot]
    raw_tiles = payload.get("tiles")
    for key, raw in sorted((raw_tiles if isinstance(raw_tiles, dict) else {}).items()):
        spot = _coords(key)
        tile_type = raw.get("tileType") if isinstance(raw, dict) else None
        if spot is None or not _in(size, *spot) or not isinstance(tile_type, dict):
            continue
        design_id = str(tile_type.get("_id") or "")
        if not _NAME.match(design_id):
            continue
        role = (
            "zone_entrance"
            if raw.get("evacEntrance") or spot in zone_cells
            else "zone_exit"
            if raw.get("evacExit")
            else None
        )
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
            "links": [
                {"input": input_id, "count": n}
                for path, input_id in LINE_PICTURE.items()
                if (n := min(max(_int(tile_type.get(path)), 0), 99))
            ],
        }
        if role:  # the tile keeps its picture; its one connection is what the role asks for
            design = {**design, **ZONE_DESIGNS[role], "image": design["image"], "role": role}
        design_id = _design_id(designs, design_id, design)
        items = raw.get("items") if isinstance(raw.get("items"), dict) else {}
        for path, type_id in {**LINE_COUNTS, **LINE_FLAGS}.items():
            value = items.get(path) if path != "checkPoint" else raw.get("checkPoint")
            count = 1 if value is True else (0 if value is False else max(_int(value), 0))
            if count:
                attrs = {"count": min(count, 99)} if path in LINE_COUNTS else {}
                elements.append(_element(type_id, spot, 0, **attrs))
        if raw.get("evacEntrance"):
            zone_cells.append(spot)
        tiles.append(
            {
                "x": spot[0],
                "y": spot[1],
                "z": spot[2],
                "design": design_id,
                "rotation": _int(raw.get("rot")) % 360 // 90 * 90,
                "mirror": False,
            }
        )
        for side, to in (("levelUp", 1), ("levelDown", -1)):
            if raw.get(side) in SIDE and 0 <= spot[2] + to < size[2]:
                elements.append(_element("floor_change", spot, to=spot[2] + to))
    doc["start"] = _start(payload.get("startTile"), size)
    victims = payload.get("victims") if isinstance(payload.get("victims"), dict) else {}
    doc["victims"] = {k: max(_int(victims.get(k)), 0) for k in ("live", "dead")}
    tile_set = payload.get("tileSet")
    doc["tile_set"] = {
        "id": tile_set if isinstance(tile_set, str) and len(tile_set) <= 200 else "",
        "designs": designs,
    }
    doc["tiles"] = tiles
    placed = {(t["x"], t["y"], t["z"]) for t in tiles}
    known = {i for i, t in seed_types("line").items() if t["placement"] in ("icon", "fill")}
    doc["elements"] = elements + _marker_elements(payload.get("elements"), size, known, placed)
    doc["walls"] = _kept_walls(base, size) + _zone_walls(zone_cells, size)
    for spot in zone_cells:  # the entrance is a tile: one the zone cell lacks is placed
        if spot not in placed and _in(size, *spot):
            designs["zone_entrance"] = {**ZONE_DESIGNS["zone_entrance"], "role": "zone_entrance"}
            doc["tiles"].append(
                {
                    "x": spot[0],
                    "y": spot[1],
                    "z": spot[2],
                    "design": "zone_entrance",
                    "rotation": 0,
                    "mirror": False,
                }
            )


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


def _coords_of(raw) -> tuple[int, int, int] | None:
    if not isinstance(raw, dict):
        return None
    return _int(raw.get("x")), _int(raw.get("y")), _int(raw.get("z"))


def _zone_walls(cells, size) -> list[dict]:
    """The walls that close each cell of ``cells`` but for its door (the north edge)."""
    walls = []
    for x, y, z in cells:
        for wx, wy, side in ((x, y, "west"), (x + 1, y, "west"), (x, y + 1, "north")):
            if _in(size, wx, wy, z):
                walls.append({"x": wx, "y": wy, "z": z, "side": side})
    return walls


def _kept_walls(base, size) -> list[dict]:
    """The Line walls of the stored map that are still on the map (the editor has no wall tool, so it
    never sends any)."""
    if base is None:
        return []
    return [w for w in base["walls"] if _in(size, w["x"], w["y"], w["z"])]
