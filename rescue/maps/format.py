"""The map document ``rcj-rescue-map`` version 1: one format for Rescue Line and Rescue Maze maps.

It is what ``RescueMap.definition`` stores, what the builders write and read, and what exports and
imports. Plain JSON, never executable, size-limited. :func:`read` validates and canonicalizes (the
same map always gives the same text, so a file exports, imports and exports unchanged);
:func:`export` writes it. A document that breaks the shape is refused with
:class:`MapFormatError`, whose message is a plain sentence naming the first problem.

Coordinates are tile indexes: ``x`` and ``y`` count from 0 at the north-west corner, ``z`` is the
floor. Sides are ``north``, ``east``, ``south``, ``west``.

.. code-block:: text

    format, version, league ("line" | "maze"), name, duration (seconds, the schedule's fallback),
    finished
    size        {width, length, floors}
    start       {x, y, z} | null      the start tile (Line: also ``start2``, the restart tile)
    league_type (Maze) "standard" | "entry"
    tiles       Maze: only tiles with a floor change {x, y, z, stairs_to}
                Line: every placed tile {x, y, z, design, rotation, index, next, next_dir,
                      level_up, level_down, evac_entrance, evac_exit}
                      ``index``: the path positions the tile has (a tile may be visited twice),
                      ``next`` / ``next_dir``: where the path goes on, ``level_*``: the side a
                      tile leads to another floor, ``evac_*``: the side the evacuation zone is
                      entered or left through.
    walls       [{x, y, z, side: "north" | "west"}]  ``north`` is the edge above tile (x, y),
                ``west`` the edge left of it, so every edge has one name. The border is implicit
                and never stored. Line: only edges that touch an evacuation-zone tile (a design
                with ``zone``).
    elements    [{id, type, tile: [x, y, z], edge?, attrs}]  what the organizer set on a placement,
                never what is computed (the linear / floating kind of a tile is not stored).
                Ids are stable (``<type>@x,y,z#<edge or n>``) and never reused for another type.
    -- Line only --
    path        {count, evacuation_lop_index}
    victims     {live, dead}
    tile_set    {id, designs: {<design id>: {image, paths, attrs: {<type id>: n}, zone, goal?, name?,
                drawing?}}}. ``id`` is the tile set the builder chose (``all``, ``tagged``);
                ``goal``: the finish tile (the route ends on it; the picture ``exit.png`` is one
                too); ``drawing``: the strokes of a drawn design (:mod:`rescue.maps.tile_library.
                drawing`), which has no ``image``. ``paths`` use the document's sides.
    route       {end, passages}  worked out on every read from the start tile and the designs'
                paths (:mod:`rescue.maps.line_route`), never taken from the file.

A Line tile's elements are ``checkpoint``, ``ramp``, ``obstacle`` (``attrs.count``) and
``speedbump`` (``attrs.count``) and the like, placed on the tile; ``gap``, ``intersection`` and
``seesaw`` are the counts of the tile's design (``attrs``). Unknown element types and attributes
are kept as they are (the rule set may not know them yet); with the element types of a rule set
(``types``) the attributes of the known ones are checked too.
"""

from __future__ import annotations

import json
import re

from rescue.maps import line_route
from rescue.maps.tile_library import drawing as tile_drawing

FORMAT = "rcj-rescue-map"
VERSION = 1
LEAGUES = ("line", "maze")
SIDES = ("north", "east", "south", "west")
WALL_SIDES = ("north", "west")
MAZE_LEAGUE_TYPES = ("standard", "entry")

MAX_SIDE, MAX_FLOORS = 100, 10
MAX_DURATION, MAX_VICTIMS = 86_400, 1_000
MAX_TILES, MAX_WALLS, MAX_ELEMENTS, MAX_DESIGNS = 20_000, 60_000, 20_000, 200
MAX_TEXT, MAX_LIST = 200, 64
#: The largest file an upload is read from (``json.loads`` of more is never tried).
MAX_BYTES = 4_000_000

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,59}$")
_IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


class MapFormatError(ValueError):
    """The document is not a map this code can read; the message is a plain sentence."""


def is_map(data) -> bool:
    return isinstance(data, dict) and data.get("format") == FORMAT


# --- small checks ---------------------------------------------------------------------------


def _int(value, what, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise MapFormatError(f"{what} must be a whole number from {low} to {high}.")
    return value


def _text(value, what, *, empty=False):
    if not isinstance(value, str) or len(value) > MAX_TEXT or (not value and not empty):
        raise MapFormatError(f"{what} must be text of at most {MAX_TEXT} characters.")
    return value


def _list(data, key, limit, what):
    value = data.get(key, [])
    if not isinstance(value, list) or len(value) > limit:
        raise MapFormatError(f"The map's {what} must be a list of at most {limit}.")
    return value


def _short(value, what) -> list:
    """``value`` (None: nothing) as a list of at most :data:`MAX_LIST` entries."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_LIST:
        raise MapFormatError(f"{what} must be a list of at most {MAX_LIST}.")
    return value


def _dict(value, what):
    if not isinstance(value, dict):
        raise MapFormatError(f"{what} must be an object.")
    return value


def _spot(value, size, what):
    """``[x, y, z]`` or ``{x, y, z}`` inside ``size`` as a tuple."""
    if isinstance(value, dict):
        value = [value.get("x"), value.get("y"), value.get("z")]
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise MapFormatError(f"{what} must be a tile: x, y and z.")
    width, length, floors = size
    x = _int(value[0], f"{what}: x", 0, width - 1)
    y = _int(value[1], f"{what}: y", 0, length - 1)
    z = _int(value[2], f"{what}: z", 0, floors - 1)
    return x, y, z


def _name(spot, size=None):
    x, y, z = spot
    return f"({x}, {y})" + (f" on floor {z}" if z else "")


def _scalar(value) -> bool:
    return value is None or (
        isinstance(value, (bool, int, float, str))
        and (not isinstance(value, str) or len(value) <= MAX_TEXT)
        and (not isinstance(value, float) or value == value)
    )


def _attrs(value, what):
    attrs = _dict(value if value is not None else {}, f"{what}: attrs")
    out = {}
    for key, item in attrs.items():
        if not isinstance(key, str) or not _NAME.match(key):
            raise MapFormatError(f"{what}: an attribute has a name that is not a plain word.")
        if isinstance(item, list):
            if len(item) > MAX_LIST or not all(_scalar(i) for i in item):
                raise MapFormatError(f"{what}: attribute {key} must be a short list of values.")
            item = list(item)
        elif not _scalar(item):
            raise MapFormatError(f"{what}: attribute {key} must be a plain value.")
        out[key] = item
    return out


# --- the parts ------------------------------------------------------------------------------


def _side(value, what, *, allowed=SIDES, none=True):
    if value is None and none:
        return None
    if value not in allowed:
        raise MapFormatError(f"{what} must be one of {', '.join(allowed)}.")
    return value


def _maze_tiles(data, size):
    out = {}
    for i, raw in enumerate(_list(data, "tiles", MAX_TILES, "tiles"), 1):
        _dict(raw, f"Tile {i}")
        spot = _spot(raw, size, f"Tile {i}")
        floor = raw.get("stairs_to")
        if floor is not None:
            floor = _int(floor, f"Tile {_name(spot)}: stairs_to", 0, size[2] - 1)
        if floor is not None and floor != spot[2]:
            out[spot] = {"x": spot[0], "y": spot[1], "z": spot[2], "stairs_to": floor}
    return out


def _drawing(design, key) -> dict:
    """``{"drawing": ...}`` for a drawn design (the strokes, checked), else nothing."""
    if not design.get("drawing"):
        return {}
    try:
        return {"drawing": tile_drawing.canonicalize(design["drawing"])}
    except tile_drawing.DrawingError as error:
        raise MapFormatError(f"Design {key}: {error}") from error


def _tile_set(data):
    raw = _dict(data.get("tile_set") or {}, "The tile set")
    designs_raw = _dict(raw.get("designs") or {}, "The tile set's designs")
    if len(designs_raw) > MAX_DESIGNS:
        raise MapFormatError(f"The tile set has more than {MAX_DESIGNS} designs.")
    designs = {}
    for key, design in designs_raw.items():
        if not isinstance(key, str) or not _NAME.match(key):
            raise MapFormatError("A tile design has an id that is not a plain word.")
        _dict(design, f"Design {key}")
        image = design.get("image", "")
        if image and (not isinstance(image, str) or not _IMAGE.match(image)):
            raise MapFormatError(f"Design {key}: the picture must be a plain file name.")
        paths = _dict(design.get("paths") or {}, f"Design {key}: paths")
        clean_paths = {}
        for entry, leave in paths.items():
            clean_paths[_side(entry, f"Design {key}: a path side", none=False)] = _side(
                leave, f"Design {key}: a path side", none=False
            )
        attrs = _dict(design.get("attrs") or {}, f"Design {key}: attrs")
        clean_attrs = {}
        for type_id, count in attrs.items():
            if not isinstance(type_id, str) or not _NAME.match(type_id):
                raise MapFormatError(f"Design {key}: an attribute has a name that is not a word.")
            if _int(count, f"Design {key}: {type_id}", 0, 99):
                clean_attrs[type_id] = count
        designs[key] = {
            "image": image,
            "paths": dict(sorted(clean_paths.items())),
            "attrs": dict(sorted(clean_attrs.items())),
            "zone": bool(design.get("zone")),
            **({"goal": True} if design.get("goal") else {}),
            **(
                {"name": _text(design["name"], f"Design {key}: the name")}
                if design.get("name")
                else {}
            ),
            **_drawing(design, key),
        }
    tile_id = raw.get("id", "")
    return {"id": _text(tile_id, "The tile set's id", empty=True), "designs": designs}


def _line_tiles(data, size, designs):
    out = {}
    for i, raw in enumerate(_list(data, "tiles", MAX_TILES, "tiles"), 1):
        _dict(raw, f"Tile {i}")
        spot = _spot(raw, size, f"Tile {i}")
        where = f"Tile {_name(spot)}"
        design = raw.get("design")
        if design not in designs:
            raise MapFormatError(
                f"{where} uses design {design!r}, which the tile set does not have."
            )
        if spot in out:
            raise MapFormatError(f"{where} is placed twice.")
        rotation = _int(raw.get("rotation", 0), f"{where}: rotation", 0, 359)
        if rotation % 90:
            raise MapFormatError(f"{where}: rotation must be 0, 90, 180 or 270.")
        index = [
            _int(n, f"{where}: a path position", 0, MAX_TILES)
            for n in _short(raw.get("index"), f"{where}: index")
        ]
        follow = [
            list(_spot(step, size, f"{where}: next"))
            for step in _short(raw.get("next"), f"{where}: next")
        ]
        out[spot] = {
            "x": spot[0],
            "y": spot[1],
            "z": spot[2],
            "design": design,
            "rotation": rotation,
            "index": index,
            "next": follow,
            "next_dir": [
                _side(d, f"{where}: next_dir", none=False)
                for d in _short(raw.get("next_dir"), f"{where}: next_dir")
            ],
            "level_up": _side(raw.get("level_up"), f"{where}: level_up"),
            "level_down": _side(raw.get("level_down"), f"{where}: level_down"),
            "evac_entrance": _side(raw.get("evac_entrance"), f"{where}: evac_entrance"),
            "evac_exit": _side(raw.get("evac_exit"), f"{where}: evac_exit"),
        }
    return out


def _walls(data, size, league, tiles, designs):
    seen = {}
    for i, raw in enumerate(_list(data, "walls", MAX_WALLS, "walls"), 1):
        _dict(raw, f"Wall {i}")
        spot = _spot(raw, size, f"Wall {i}")
        side = _side(raw.get("side"), f"Wall {i}: side", allowed=WALL_SIDES, none=False)
        if (spot[1] == 0 and side == "north") or (spot[0] == 0 and side == "west"):
            continue  # the border is implicit
        if league == "line":
            x, y, z = spot
            beside = (x, y - 1, z) if side == "north" else (x - 1, y, z)
            if not any(_zone(tiles.get(t), designs) for t in (spot, beside)):
                raise MapFormatError(
                    f"The wall {side} of {_name(spot)} does not touch the evacuation zone."
                )
        seen[(spot[2], spot[1], spot[0], side)] = {
            "x": spot[0],
            "y": spot[1],
            "z": spot[2],
            "side": side,
        }
    return [seen[k] for k in sorted(seen, key=lambda k: (k[0], k[1], k[2], k[3] != "north"))]


def _zone(tile, designs) -> bool:
    return bool(tile and designs.get(tile["design"], {}).get("zone"))


def _check_attrs(element, types, where):
    """The attributes of a placement of a type the rule set knows, against what the type declares."""
    declared = {a.get("key"): a for a in (types.get(element["type"]) or {}).get("attributes") or []}
    for key, value in element["attrs"].items():
        attr = declared.get(key)
        if attr is None or attr.get("source") not in (None, "map", "rings"):
            continue  # unknown or not the organizer's: kept as it is
        kind = attr.get("kind")
        if kind == "choice" and value not in (attr.get("options") or []):
            raise MapFormatError(
                f"{where}: {key} must be one of {', '.join(map(str, attr.get('options') or []))}."
            )
        if kind == "number" and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not attr.get("min", float("-inf")) <= value <= attr.get("max", float("inf"))
        ):
            raise MapFormatError(f"{where}: {key} must be a number in range.")
        if kind == "tick" and not isinstance(value, bool):
            raise MapFormatError(f"{where}: {key} must be yes or no.")
        if kind == "rings":
            rule = attr.get("rings") or {}
            colours, count = rule.get("colours") or {}, int(rule.get("count", 5))
            if (
                not isinstance(value, list)
                or len(value) != count
                or any(r not in colours for r in value)
            ):
                raise MapFormatError(
                    f"{where}: {key} must be {count} rings, each one of {', '.join(colours)}."
                )


def _elements(data, size, types):
    out, ids = [], set()
    for i, raw in enumerate(_list(data, "elements", MAX_ELEMENTS, "elements"), 1):
        _dict(raw, f"Element {i}")
        id_ = _text(raw.get("id"), f"Element {i}: id")
        if id_ in ids:
            raise MapFormatError(f"Element id {id_} is used twice.")
        ids.add(id_)
        type_ = raw.get("type")
        if not isinstance(type_, str) or not _NAME.match(type_):
            raise MapFormatError(f"Element {id_}: the type must be a plain word.")
        spot = _spot(raw.get("tile"), size, f"Element {id_}")
        element = {
            "id": id_,
            "type": type_,
            "tile": list(spot),
            **(
                {"edge": _side(raw["edge"], f"Element {id_}: edge", none=False)}
                if raw.get("edge") is not None
                else {}
            ),
            "attrs": _attrs(raw.get("attrs"), f"Element {id_}"),
        }
        if types and type_ in types:
            _check_attrs(element, types, f"Element {id_}")
        out.append(element)
    return out


def read(data, types: dict | None = None) -> dict:
    """``data`` (decoded JSON) as a canonical map document, or :class:`MapFormatError`. ``types``:
    the element types in force by id; given, the attributes of the known ones are checked too."""
    if not is_map(data):
        raise MapFormatError("This is not a map file of this site (format rcj-rescue-map).")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != VERSION:
        raise MapFormatError(
            f"This map file is version {version}; this site reads version {VERSION}."
        )
    league = data.get("league")
    if league not in LEAGUES:
        raise MapFormatError("The map's league must be line or maze.")
    raw_size = _dict(data.get("size"), "The map's size")
    size = (
        _int(raw_size.get("width"), "The map's width", 1, MAX_SIDE),
        _int(raw_size.get("length"), "The map's length", 1, MAX_SIDE),
        _int(raw_size.get("floors", 1), "The map's floors", 1, MAX_FLOORS),
    )
    doc = {
        "format": FORMAT,
        "version": VERSION,
        "league": league,
        "name": _text(data.get("name", ""), "The map's name", empty=True),
        "duration": _int(data.get("duration", 480), "The map's duration", 0, MAX_DURATION),
        "finished": bool(data.get("finished")),
        "size": {"width": size[0], "length": size[1], "floors": size[2]},
        "start": _start(data.get("start"), size, "The start tile"),
    }
    designs = {}
    if league == "maze":
        league_type = data.get("league_type", "standard")
        if league_type not in MAZE_LEAGUE_TYPES:
            raise MapFormatError("The maze's league type must be standard or entry.")
        doc["league_type"] = league_type
        tiles = _maze_tiles(data, size)
    else:
        doc["start2"] = _start(data.get("start2"), size, "The restart tile")
        tile_set = _tile_set(data)
        designs = tile_set["designs"]
        tiles = _line_tiles(data, size, designs)
        victims = _dict(data.get("victims") or {}, "The map's victims")
        raw_path = _dict(data.get("path") or {}, "The map's path")
        doc["path"] = {
            "count": _int(raw_path.get("count", 0), "The path's count", 0, MAX_TILES),
            "evacuation_lop_index": _int(
                raw_path.get("evacuation_lop_index", 0), "The evacuation index", 0, MAX_TILES
            ),
        }
        doc["victims"] = {
            "live": _int(victims.get("live", 0), "The live victims", 0, MAX_VICTIMS),
            "dead": _int(victims.get("dead", 0), "The dead victims", 0, MAX_VICTIMS),
        }
        doc["tile_set"] = tile_set
    doc["tiles"] = [tiles[k] for k in sorted(tiles, key=lambda k: (k[2], k[1], k[0]))]
    doc["walls"] = _walls(data, size, league, tiles, designs)
    doc["elements"] = _elements(data, size, types or {})
    if league == "line":
        doc["route"] = line_route.route(doc)
    return doc


def _start(value, size, what):
    if value is None:
        return None
    x, y, z = _spot(value, size, what)
    return {"x": x, "y": y, "z": z}


def empty(
    league: str, *, name: str = "", width: int = 4, length: int = 4, floors: int = 1, duration=480
) -> dict:
    """A blank map of ``league`` (what a stored definition that is not a map document stands for)."""
    data = {
        "format": FORMAT,
        "version": VERSION,
        "league": league,
        "name": name,
        "duration": duration,
        "size": {"width": width, "length": length, "floors": floors},
    }
    if league == "line":
        data["tile_set"] = {"id": "", "designs": {}}
    return read(data)


def export(doc: dict) -> str:
    """The text of a map file: ``doc`` (any map document, read again so it is canonical)."""
    return json.dumps(read(doc), indent=2, ensure_ascii=False) + "\n"


def load_text(text: str, types: dict | None = None) -> dict:
    """The map document in ``text`` (an uploaded file), or :class:`MapFormatError`."""
    if len(text) > MAX_BYTES:
        raise MapFormatError("This map file is too large to read.")
    try:
        data = json.loads(text)
    except ValueError, RecursionError:
        raise MapFormatError("This file is not a map file: it is not valid JSON.") from None
    return read(data, types)
