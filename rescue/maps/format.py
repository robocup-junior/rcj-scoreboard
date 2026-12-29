"""The map document ``rcj-rescue-map`` version 2: one format for Rescue Line and Rescue Maze maps.

It is what ``RescueMap.definition`` stores, what the builders write and read, and what exports and
imports. Plain JSON, never executable, size-limited. :func:`read` validates and canonicalizes (the
same map always gives the same text, so a file exports, imports and exports unchanged);
:func:`export` writes it. A document that breaks the shape is refused with
:class:`MapFormatError`, whose message is a plain sentence naming the first problem. Version 1 is
not read any more (nothing is deployed): a v1 file says to redraw the map.

Coordinates are tile indexes: ``x`` and ``y`` count from 0 at the north-west corner, ``z`` is the
floor. Sides are ``north``, ``east``, ``south``, ``west``; corners ``ne``, ``se``, ``sw``, ``nw``.

.. code-block:: text

    format, version (2), league ("line" | "maze"), name, finished
    size        {width, length, floors}
    holes       [[x, y]]   tiles taken out of the map (on every floor); no start, tile, element
                or wall may use one; the border runs round them
    start       (Line only) {x, y, z} | null      the start tile. A Maze map has no such field: its
                start is an element of a type with the role ``start`` (D86), which the Maze
                algorithms read (:func:`rescue.elements.schema.role_tiles`)
    league_type "standard" | "entry" (Line Entry: the route ends in the evacuation zone, D104)
    types       [element type]  every type the map uses (:mod:`rescue.elements.schema`): what a
                placement is, what it links to, its effects and role. The built-in ``floor_change``
                is always present. The map's types are the only source of truth for scoring,
                effects and roles.
    walls       [{x, y, z, side: "north" | "west"}]  ``north`` is the edge above tile (x, y),
                ``west`` the edge left of it, so every edge has one name. The border (and the edges
                round a hole) is implicit and never stored. Line: walls may be drawn on any edge
                (the evacuation zone is just walls, D80).
    elements    [{id, type, tile: [x, y, z], wall?, corner?, attrs, reset?}]  what the organizer set on a
                placement, never what is computed (the linear / floating kind of a tile is not
                stored). ``wall`` (north, east, south, west) for a type placed on a wall,
                ``corner`` (ne, se, sw, nw) for a type placed in a corner; icon and fill placements
                have neither. A floor change is an element of the built-in type ``floor_change``:
                ``attrs.to`` is the target floor, the same x, y there is its partner (derived).
                Ids are stable (``<type>@x,y,z#<wall, corner or n>``), never reused for another type.
                ``reset`` ({field: value}) marks the values a type update put there because the old
                ones no longer fit (:func:`rescue.elements.embed.update_embedded`); an entry is
                dropped on read once ``attrs`` holds something else. With a reset option,
                ``option_was`` is the name of the removed one.
    -- Line only --
    tiles       [{x, y, z, design, rotation: 0 | 90 | 180 | 270, mirror}]  every placed tile
    tile_set    {id, designs: {<design id>: {name?, kind, role, shapes, edges, links, paths,
                source?}}}. ``id`` is the tile set the builder chose (``all``,
                ``tagged``). Every design is a ``drawing`` (``shapes``: :mod:`rescue.maps.tile_library.
                drawing`); a file that holds a ``picture`` design (an older one) reads it as a drawing
                with no shapes: that tile is blank and can be redrawn. ``edges`` (where the line meets
                the tile's edges, in mm) and ``paths`` (the sides the line joins) are derived on read; ``links`` is ``[{input, count}]``, what the tile gives the rule set
                (a gap, an intersection); ``role`` normal, start or end (the route ends at an end tile).
                The evacuation zone's entrance and exit are not tile roles but elements of types with
                the ``zone_entrance`` and ``zone_exit`` effects, placed on the tile edge that is their
                door (D101, :mod:`rescue.maps.line_zone`).
    path        {count, evacuation_lop_index}   worked out from the route on every read
    victims     {live, dead}
    route       {end, passages}  worked out on every read from the start tile and the designs
                (:mod:`rescue.maps.line_route`), never taken from the file.

Unknown element attributes and unknown field kinds and effects of a type are kept as they are. An
element whose type is not in ``types`` is refused.
"""

from __future__ import annotations

import json
import math
import re

from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from rescue.elements import schema
from rescue.maps import line_route
from rescue.maps.tile_library import connections, drawing, sets

FORMAT = "rcj-rescue-map"
VERSION = 2
LEAGUES = ("line", "maze")
SIDES = ("north", "east", "south", "west")
WALL_SIDES = ("north", "west")
CORNERS = ("ne", "se", "sw", "nw")
LEAGUE_TYPES = ("standard", "entry")
OLDER = gettext_noop("This map is in an older format; redraw it.")

MAX_SIDE, MAX_FLOORS = 100, 10
MAX_VICTIMS = 1_000
MAX_TILES, MAX_WALLS, MAX_ELEMENTS, MAX_DESIGNS, MAX_TYPES = 20_000, 60_000, 20_000, 200, 200
MAX_TEXT, MAX_LIST = 200, 64
#: The largest file an upload is read from (``json.loads`` of more is never tried).
MAX_BYTES = 4_000_000

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,59}$")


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


def _name(spot):
    x, y, z = spot
    return f"({x}, {y})" + (f" on floor {z}" if z else "")


def _scalar(value) -> bool:
    return value is None or (
        isinstance(value, (bool, int, float, str))
        and (not isinstance(value, str) or len(value) <= MAX_TEXT)
        and (not isinstance(value, float) or math.isfinite(value))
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


def _side(value, what, *, allowed=SIDES, none=True):
    if value is None and none:
        return None
    if value not in allowed:
        raise MapFormatError(f"{what} must be one of {', '.join(allowed)}.")
    return value


# --- types, holes ---------------------------------------------------------------------------


def _types(data) -> list[dict]:
    """The embedded types, checked, with the built-in ones always first."""
    raw = _list(data, "types", MAX_TYPES, "types")
    found: dict[str, dict] = {}
    for t in raw:
        try:
            clean = schema.validate_type(t)
        except schema.ElementTypeError as error:
            raise MapFormatError(str(error)) from error
        if clean["id"] in found:
            raise MapFormatError(f"The element type {clean['id']} is listed twice.")
        found[clean["id"]] = clean
    return [
        *schema.BUILTIN_TYPES.values(),
        *(t for i, t in found.items() if i not in schema.BUILTIN_TYPES),
    ]


def _holes(data, size) -> list[list[int]]:
    seen = set()
    for i, raw in enumerate(_list(data, "holes", size[0] * size[1], "holes"), 1):
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            raise MapFormatError(f"Hole {i} must be a tile: x and y.")
        x = _int(raw[0], f"Hole {i}: x", 0, size[0] - 1)
        y = _int(raw[1], f"Hole {i}: y", 0, size[1] - 1)
        seen.add((x, y))
    return [list(h) for h in sorted(seen, key=lambda h: (h[1], h[0]))]


def _not_hole(spot, holes, what):
    if (spot[0], spot[1]) in holes:
        raise MapFormatError(f"{what} is on a tile that is taken out of the map.")


# --- Line designs and tiles ------------------------------------------------------------------


def canonical_design(key, design) -> dict:
    """The design ``key`` of a tile set as the document keeps it (see the module docstring), or
    :class:`MapFormatError`: shapes and links checked, edges and a drawing's paths worked out."""
    if not isinstance(key, str) or not _NAME.match(key):
        raise MapFormatError("A tile design has an id that is not a plain word.")
    _dict(design, f"Design {key}")
    kind = design.get("kind") or "drawing"
    if kind not in ("drawing", "picture"):
        raise MapFormatError(f"Design {key}: the kind is drawing.")
    try:
        # a picture (an older file's) has no shapes here: its tile is blank
        shapes = [] if kind == "picture" else drawing.canonical_shapes(design.get("shapes") or [])
        links = sets.canonical_links(design.get("links") or [])
    except (drawing.DrawingError, sets.LinksError) as error:
        raise MapFormatError(f"Design {key}: {error}") from error
    role = design.get("role", "normal")
    if role not in connections.ROLES:
        raise MapFormatError(f"Design {key}: the role is normal, start or end.")
    read = {"role": role, "shapes": shapes}
    paths = {  # the sides the line joins, worked out from the shapes
        connections.FROM_LEGACY[a]: connections.FROM_LEGACY[b]
        for a, b in connections.design_paths(read).items()
    }
    return {
        "name": _text(design.get("name", ""), f"Design {key}: the name", empty=True),
        "kind": "drawing",
        "role": role,
        "shapes": shapes,
        "edges": connections.design_edges(read),
        "links": links,
        "paths": paths,
        "source": _text(design.get("source", ""), f"Design {key}: the source", empty=True),
    }


def _tile_set(data):
    raw = _dict(data.get("tile_set") or {}, "The tile set")
    designs_raw = _dict(raw.get("designs") or {}, "The tile set's designs")
    if len(designs_raw) > MAX_DESIGNS:
        raise MapFormatError(f"The tile set has more than {MAX_DESIGNS} designs.")
    designs = {key: canonical_design(key, design) for key, design in designs_raw.items()}
    tile_id = raw.get("id", "")
    return {"id": _text(tile_id, "The tile set's id", empty=True), "designs": designs}


def _line_tiles(data, size, designs, holes):
    out = {}
    for i, raw in enumerate(_list(data, "tiles", MAX_TILES, "tiles"), 1):
        _dict(raw, f"Tile {i}")
        spot = _spot(raw, size, f"Tile {i}")
        where = f"Tile {_name(spot)}"
        _not_hole(spot, holes, where)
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
        out[spot] = {
            "x": spot[0],
            "y": spot[1],
            "z": spot[2],
            "design": design,
            "rotation": rotation,
            "mirror": bool(raw.get("mirror")),
        }
    return out


# --- walls, elements ------------------------------------------------------------------------


def _walls(data, size, holes):
    seen = {}
    for i, raw in enumerate(_list(data, "walls", MAX_WALLS, "walls"), 1):
        _dict(raw, f"Wall {i}")
        spot = _spot(raw, size, f"Wall {i}")
        side = _side(raw.get("side"), f"Wall {i}: side", allowed=WALL_SIDES, none=False)
        x, y, z = spot
        bx, by = (x, y - 1) if side == "north" else (x - 1, y)
        if bx < 0 or by < 0 or (x, y) in holes or (bx, by) in holes:
            continue  # the border, and the edges round a hole, are implicit
        seen[(z, y, x, side)] = {"x": x, "y": y, "z": z, "side": side}
    return [seen[k] for k in sorted(seen, key=lambda k: (k[0], k[1], k[2], k[3] != "north"))]


def attr_problem(field, value) -> str | None:
    """Why ``value`` does not fit the hand field ``field`` (a predicate, "must be ..."), or None.
    A field of a kind this site lacks takes any value."""
    kind = field["kind"]
    if kind == "choice" and value not in field["options"]:
        return f"must be one of {', '.join(field['options'])}"
    if kind == "number" and (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not field.get("min", float("-inf")) <= value <= field.get("max", float("inf"))
    ):
        return "must be a number in range"
    if kind == "tick" and not isinstance(value, bool):
        return "must be yes or no"
    if kind == "text" and not isinstance(value, str):
        return "must be text"
    if kind == "rings":
        colours, count = field["rings"]["colours"], field["rings"]["count"]
        if (
            not isinstance(value, list)
            or len(value) != count
            or any(r not in colours for r in value)
        ):
            return f"must be {count} rings, each one of {', '.join(colours)}"
    return None


def _check_attrs(element, element_type, where):
    """The attributes of a placement against the hand fields its type declares (a key the type does
    not declare is kept as it is)."""
    declared = {f["key"]: f for f in element_type["fields"]}
    for key, value in element["attrs"].items():
        field = declared.get(key)
        if field is not None and (problem := attr_problem(field, value)):
            raise MapFormatError(f"{where}: {key} {problem}.")


def _elements(data, size, types, holes):
    out, ids, floor_changes = [], set(), set()
    for i, raw in enumerate(_list(data, "elements", MAX_ELEMENTS, "elements"), 1):
        _dict(raw, f"Element {i}")
        id_ = _text(raw.get("id"), f"Element {i}: id")
        if id_ in ids:
            raise MapFormatError(f"Element id {id_} is used twice.")
        ids.add(id_)
        type_id = raw.get("type")
        if not isinstance(type_id, str) or not _NAME.match(type_id):
            raise MapFormatError(f"Element {id_}: the type must be a plain word.")
        if type_id not in types:
            raise MapFormatError(
                f"Element {id_} is of type {type_id}, which the map does not list in its types."
            )
        element_type = types[type_id]
        spot = _spot(raw.get("tile"), size, f"Element {id_}")
        _not_hole(spot, holes, f"Element {id_}")
        element = {"id": id_, "type": type_id, "tile": list(spot)}
        placement = element_type["placement"]
        if placement == "wall":
            element["wall"] = _side(raw.get("wall"), f"Element {id_}: wall", none=False)
        elif placement == "corner":
            element["corner"] = _side(
                raw.get("corner"), f"Element {id_}: corner", allowed=CORNERS, none=False
            )
        element["attrs"] = _attrs(raw.get("attrs"), f"Element {id_}")
        _check_attrs(element, element_type, f"Element {id_}")
        if options := element_type.get("options"):
            option = raw.get("option", options[0]["id"])
            if option not in [o["id"] for o in options]:
                raise MapFormatError(f"Element {id_}: its type has no option {option}.")
            element["option"] = option
        # a value a type update put there stays marked until the organizer changes or keeps it
        marked = _attrs(raw.get("reset"), f"Element {id_}: reset")
        was = marked.pop("option_was", None)  # the name of the removed option the note is about
        reset = {
            key: value
            for key, value in marked.items()
            if (key != "option" or "option" in element)
            and (element.get("option") if key == "option" else element["attrs"].get(key)) == value
        }
        if "option" in reset and isinstance(was, str):
            reset["option_was"] = was
        if reset:
            element["reset"] = reset
        if type_id == schema.FLOOR_CHANGE:
            to = element["attrs"].get("to")
            where = f"The floor change at {_name(spot)}"
            if isinstance(to, bool) or not isinstance(to, int) or not 0 <= to < size[2]:
                raise MapFormatError(f"{where} leads to a floor this map does not have.")
            if to == spot[2]:
                raise MapFormatError(f"{where} leads to its own floor.")
            if spot in floor_changes:
                raise MapFormatError(f"{_name(spot)} has two floor changes.")
            floor_changes.add(spot)
        out.append(element)
    return out


# --- the document ---------------------------------------------------------------------------


def _start(value, size, what, holes):
    if value is None:
        return None
    spot = _spot(value, size, what)
    _not_hole(spot, holes, what)
    return {"x": spot[0], "y": spot[1], "z": spot[2]}


def read(data) -> dict:
    """``data`` (decoded JSON) as a canonical map document, or :class:`MapFormatError`."""
    if not is_map(data):
        raise MapFormatError(_("This is not a map file of this site (format rcj-rescue-map)."))
    version = data.get("version")
    if version == 1:
        raise MapFormatError(_(OLDER))
    if isinstance(version, bool) or not isinstance(version, int) or version != VERSION:
        raise MapFormatError(
            _("This map file is version %(version)s; this site reads version %(ours)s.")
            % {"version": version, "ours": VERSION}
        )
    # The errors marked "not translated" are about files changed by hand; the builders never write
    # such a map.
    league = data.get("league")
    if league not in LEAGUES:
        raise MapFormatError("The map's league must be line or maze.")  # not translated
    raw_size = _dict(data.get("size"), "The map's size")  # not translated
    size = (
        _int(raw_size.get("width"), "The map's width", 1, MAX_SIDE),  # not translated
        _int(raw_size.get("length"), "The map's length", 1, MAX_SIDE),  # not translated
        _int(raw_size.get("floors", 1), "The map's floors", 1, MAX_FLOORS),  # not translated
    )
    holes_list = _holes(data, size)
    holes = {tuple(h) for h in holes_list}
    types_list = _types(data)
    types = {t["id"]: t for t in types_list}
    doc = {
        "format": FORMAT,
        "version": VERSION,
        "league": league,
        "name": _text(data.get("name", ""), "The map's name", empty=True),  # not translated
        "finished": bool(data.get("finished")),
        "size": {"width": size[0], "length": size[1], "floors": size[2]},
        "holes": holes_list,
        "types": types_list,
    }
    designs, tiles = {}, {}
    league_type = data.get("league_type", "standard")
    if league_type not in LEAGUE_TYPES:
        raise MapFormatError("The map's league type must be standard or entry.")  # not translated
    doc["league_type"] = league_type
    if league == "line":
        doc["start"] = _start(data.get("start"), size, "The start tile", holes)  # not translated
        tile_set = _tile_set(data)
        designs = tile_set["designs"]
        tiles = _line_tiles(data, size, designs, holes)
        victims = _dict(data.get("victims") or {}, "The map's victims")  # not translated
        live, dead = victims.get("live", 0), victims.get("dead", 0)
        doc["victims"] = {
            "live": _int(live, "The live victims", 0, MAX_VICTIMS),  # not translated
            "dead": _int(dead, "The dead victims", 0, MAX_VICTIMS),  # not translated
        }
        doc["tile_set"] = tile_set
        doc["tiles"] = [tiles[k] for k in sorted(tiles, key=lambda k: (k[2], k[1], k[0]))]
    doc["walls"] = _walls(data, size, holes)
    doc["elements"] = _elements(data, size, types, holes)
    if league == "line":
        doc["route"] = line_route.route(doc)
        doc["path"] = line_route.path_summary(doc["route"]["passages"])
    return doc


def empty(league: str, *, name: str = "", width: int = 4, length: int = 4, floors: int = 1) -> dict:
    """A blank map of ``league`` (what a stored definition that is not a map document stands for)."""
    data = {
        "format": FORMAT,
        "version": VERSION,
        "league": league,
        "name": name,
        "size": {"width": width, "length": length, "floors": floors},
    }
    if league == "line":
        data["tile_set"] = {"id": "", "designs": {}}
    return read(data)


def export(doc: dict) -> str:
    """The text of a map file: ``doc`` (any map document, read again so it is canonical)."""
    return json.dumps(read(doc), indent=2, ensure_ascii=False) + "\n"


def load_text(text: str) -> dict:
    """The map document in ``text`` (an uploaded file), or :class:`MapFormatError`."""
    if len(text) > MAX_BYTES:
        raise MapFormatError(_("This map file is too large to read."))
    try:
        data = json.loads(text)
    except ValueError, RecursionError:
        raise MapFormatError(_("This file is not a map file: it is not valid JSON.")) from None
    return read(data)
