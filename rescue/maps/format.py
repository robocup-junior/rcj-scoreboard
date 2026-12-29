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
    elements    [{id, type, tile: [x, y, z], wall?, corner?, attrs}]  what the organizer set on a
                placement, never what is computed (the linear / floating kind of a tile is not
                stored). ``wall`` (north, east, south, west) for a type placed on a wall,
                ``corner`` (ne, se, sw, nw) for a type placed in a corner; icon and fill placements
                have neither. A floor change is an element of the built-in type ``floor_change``:
                ``attrs.to`` is the target floor, the same x, y there is its partner (derived).
                Ids are stable (``<type>@x,y,z#<wall, corner or n>``), never reused for another type.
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
        raise MapFormatError(
            _("%(what)s must be a whole number from %(low)s to %(high)s.")
            % {"what": what, "low": low, "high": high}
        )
    return value


def _text(value, what, *, empty=False):
    if not isinstance(value, str) or len(value) > MAX_TEXT or (not value and not empty):
        raise MapFormatError(
            _("%(what)s must be text of at most %(limit)s characters.")
            % {"what": what, "limit": MAX_TEXT}
        )
    return value


def _list(data, key, limit):
    value = data.get(key, [])
    if not isinstance(value, list) or len(value) > limit:
        raise MapFormatError(
            _("The map's %(key)s must be a list of at most %(limit)s.")
            % {"key": key, "limit": limit}
        )
    return value


def _dict(value, what):
    if not isinstance(value, dict):
        raise MapFormatError(_("%(what)s must be an object.") % {"what": what})
    return value


def _spot(value, size, what):
    """``[x, y, z]`` or ``{x, y, z}`` inside ``size`` as a tuple."""
    if isinstance(value, dict):
        value = [value.get("x"), value.get("y"), value.get("z")]
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise MapFormatError(_("%(what)s must be a tile: x, y and z.") % {"what": what})
    width, length, floors = size
    x = _int(value[0], f"{what}: x", 0, width - 1)
    y = _int(value[1], f"{what}: y", 0, length - 1)
    z = _int(value[2], f"{what}: z", 0, floors - 1)
    return x, y, z


def _name(spot):
    x, y, z = spot
    if not z:
        return f"({x}, {y})"
    return _("(%(x)s, %(y)s) on floor %(floor)s") % {"x": x, "y": y, "floor": z}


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
            raise MapFormatError(
                _("%(what)s: an attribute has a name that is not a plain word.") % {"what": what}
            )
        if isinstance(item, list):
            if len(item) > MAX_LIST or not all(_scalar(i) for i in item):
                raise MapFormatError(
                    _("%(what)s: attribute %(name)s must be a short list of values.")
                    % {"what": what, "name": key}
                )
            item = list(item)
        elif not _scalar(item):
            raise MapFormatError(
                _("%(what)s: attribute %(name)s must be a plain value.")
                % {"what": what, "name": key}
            )
        out[key] = item
    return out


def _not_one_of(what, choices) -> str:
    return _("%(what)s must be one of %(choices)s.") % {
        "what": what,
        "choices": ", ".join(choices),
    }


def _side(value, what, *, allowed=SIDES, none=True):
    if value is None and none:
        return None
    if value not in allowed:
        raise MapFormatError(_not_one_of(what, allowed))
    return value


# --- types, holes ---------------------------------------------------------------------------


def _types(data) -> list[dict]:
    """The embedded types, checked, with the built-in ones always first."""
    raw = _list(data, "types", MAX_TYPES)
    found: dict[str, dict] = {}
    for t in raw:
        try:
            clean = schema.validate_type(t)
        except schema.ElementTypeError as error:
            raise MapFormatError(str(error)) from error
        if clean["id"] in found:
            raise MapFormatError(
                _("The element type %(id)s is listed twice.") % {"id": clean["id"]}
            )
        found[clean["id"]] = clean
    return [
        *schema.BUILTIN_TYPES.values(),
        *(t for i, t in found.items() if i not in schema.BUILTIN_TYPES),
    ]


def _holes(data, size) -> list[list[int]]:
    seen, hole = set(), _("Hole %(number)s")
    for i, raw in enumerate(_list(data, "holes", size[0] * size[1]), 1):
        where = hole % {"number": i}
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            raise MapFormatError(_("%(what)s must be a tile: x and y.") % {"what": where})
        x = _int(raw[0], f"{where}: x", 0, size[0] - 1)
        y = _int(raw[1], f"{where}: y", 0, size[1] - 1)
        seen.add((x, y))
    return [list(h) for h in sorted(seen, key=lambda h: (h[1], h[0]))]


def _not_hole(spot, holes, what):
    if (spot[0], spot[1]) in holes:
        raise MapFormatError(
            _("%(what)s is on a tile that is taken out of the map.") % {"what": what}
        )


# --- Line designs and tiles ------------------------------------------------------------------


def canonical_design(key, design) -> dict:
    """The design ``key`` of a tile set as the document keeps it (see the module docstring), or
    :class:`MapFormatError`: shapes and links checked, edges and a drawing's paths worked out."""
    if not isinstance(key, str) or not _NAME.match(key):
        raise MapFormatError(_("A tile design has an id that is not a plain word."))
    _dict(design, _("Design %(id)s") % {"id": key})
    kind = design.get("kind") or "drawing"
    if kind not in ("drawing", "picture"):
        raise MapFormatError(_("Design %(id)s: the kind is drawing.") % {"id": key})
    try:
        # a picture (an older file's) has no shapes here: its tile is blank
        shapes = [] if kind == "picture" else drawing.canonical_shapes(design.get("shapes") or [])
        links = sets.canonical_links(design.get("links") or [])
    except (drawing.DrawingError, sets.LinksError) as error:
        raise MapFormatError(
            _("Design %(id)s: %(problem)s") % {"id": key, "problem": error}
        ) from error
    role = design.get("role", "normal")
    if role not in connections.ROLES:
        raise MapFormatError(_("Design %(id)s: the role is normal, start or end.") % {"id": key})
    read = {"role": role, "shapes": shapes}
    paths = {  # the sides the line joins, worked out from the shapes
        connections.FROM_LEGACY[a]: connections.FROM_LEGACY[b]
        for a, b in connections.design_paths(read).items()
    }
    return {
        "name": _text(
            design.get("name", ""), _("Design %(id)s: the name") % {"id": key}, empty=True
        ),
        "kind": "drawing",
        "role": role,
        "shapes": shapes,
        "edges": connections.design_edges(read),
        "links": links,
        "paths": paths,
        "source": _text(
            design.get("source", ""), _("Design %(id)s: the source") % {"id": key}, empty=True
        ),
    }


def _tile_set(data):
    raw = _dict(data.get("tile_set") or {}, _("The tile set"))
    designs_raw = _dict(raw.get("designs") or {}, _("The tile set's designs"))
    if len(designs_raw) > MAX_DESIGNS:
        raise MapFormatError(
            _("The tile set has more than %(limit)s designs.") % {"limit": MAX_DESIGNS}
        )
    designs = {key: canonical_design(key, design) for key, design in designs_raw.items()}
    tile_id = raw.get("id", "")
    return {"id": _text(tile_id, _("The tile set's id"), empty=True), "designs": designs}


def _line_tiles(data, size, designs, holes):
    out, tile = {}, _("Tile %(name)s")
    for i, raw in enumerate(_list(data, "tiles", MAX_TILES), 1):
        where = tile % {"name": i}
        _dict(raw, where)
        spot = _spot(raw, size, where)
        where = tile % {"name": _name(spot)}
        _not_hole(spot, holes, where)
        design = raw.get("design")
        if design not in designs:
            raise MapFormatError(
                _("%(what)s uses design %(design)s, which the tile set does not have.")
                % {"what": where, "design": repr(design)}
            )
        if spot in out:
            raise MapFormatError(_("%(what)s is placed twice.") % {"what": where})
        rotation = _int(raw.get("rotation", 0), f"{where}: rotation", 0, 359)
        if rotation % 90:
            raise MapFormatError(
                _("%(what)s: rotation must be 0, 90, 180 or 270.") % {"what": where}
            )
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
    seen, wall = {}, _("Wall %(number)s")
    for i, raw in enumerate(_list(data, "walls", MAX_WALLS), 1):
        where = wall % {"number": i}
        _dict(raw, where)
        spot = _spot(raw, size, where)
        side = _side(raw.get("side"), f"{where}: side", allowed=WALL_SIDES, none=False)
        x, y, z = spot
        bx, by = (x, y - 1) if side == "north" else (x - 1, y)
        if bx < 0 or by < 0 or (x, y) in holes or (bx, by) in holes:
            continue  # the border, and the edges round a hole, are implicit
        seen[(z, y, x, side)] = {"x": x, "y": y, "z": z, "side": side}
    return [seen[k] for k in sorted(seen, key=lambda k: (k[0], k[1], k[2], k[3] != "north"))]


def _check_attrs(element, element_type, where):
    """The attributes of a placement against the hand fields its type declares (a key the type does
    not declare, and a field of a kind this site lacks, is kept as it is)."""
    declared = {f["key"]: f for f in element_type["fields"]}
    for key, value in element["attrs"].items():
        field = declared.get(key)
        if field is None:
            continue
        kind = field["kind"]
        if kind == "choice" and value not in field["options"]:
            raise MapFormatError(_not_one_of(f"{where}: {key}", field["options"]))
        if kind == "number" and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not field.get("min", float("-inf")) <= value <= field.get("max", float("inf"))
        ):
            raise MapFormatError(
                _("%(what)s must be a number in range.") % {"what": f"{where}: {key}"}
            )
        if kind == "tick" and not isinstance(value, bool):
            raise MapFormatError(_("%(what)s must be yes or no.") % {"what": f"{where}: {key}"})
        if kind == "text" and not isinstance(value, str):
            raise MapFormatError(_("%(what)s must be text.") % {"what": f"{where}: {key}"})
        if kind == "rings":
            colours, count = field["rings"]["colours"], field["rings"]["count"]
            if (
                not isinstance(value, list)
                or len(value) != count
                or any(r not in colours for r in value)
            ):
                raise MapFormatError(
                    _("%(what)s must be %(count)s rings, each one of %(colours)s.")
                    % {"what": f"{where}: {key}", "count": count, "colours": ", ".join(colours)}
                )


def _elements(data, size, types, holes):
    out, ids, floor_changes = [], set(), set()
    named = _("Element %(id)s")
    for i, raw in enumerate(_list(data, "elements", MAX_ELEMENTS), 1):
        where = named % {"id": i}
        _dict(raw, where)
        id_ = _text(raw.get("id"), f"{where}: id")
        where = named % {"id": id_}
        if id_ in ids:
            raise MapFormatError(_("Element id %(id)s is used twice.") % {"id": id_})
        ids.add(id_)
        type_id = raw.get("type")
        if not isinstance(type_id, str) or not _NAME.match(type_id):
            raise MapFormatError(_("%(what)s: the type must be a plain word.") % {"what": where})
        if type_id not in types:
            raise MapFormatError(
                _("%(what)s is of type %(type)s, which the map does not list in its types.")
                % {"what": where, "type": type_id}
            )
        element_type = types[type_id]
        spot = _spot(raw.get("tile"), size, where)
        _not_hole(spot, holes, where)
        element = {"id": id_, "type": type_id, "tile": list(spot)}
        placement = element_type["placement"]
        if placement == "wall":
            element["wall"] = _side(raw.get("wall"), f"{where}: wall", none=False)
        elif placement == "corner":
            element["corner"] = _side(
                raw.get("corner"), f"{where}: corner", allowed=CORNERS, none=False
            )
        element["attrs"] = _attrs(raw.get("attrs"), where)
        _check_attrs(element, element_type, where)
        if type_id == schema.FLOOR_CHANGE:
            to = element["attrs"].get("to")
            where = _("The floor change at %(tile)s") % {"tile": _name(spot)}
            if isinstance(to, bool) or not isinstance(to, int) or not 0 <= to < size[2]:
                raise MapFormatError(
                    _("%(what)s leads to a floor this map does not have.") % {"what": where}
                )
            if to == spot[2]:
                raise MapFormatError(_("%(what)s leads to its own floor.") % {"what": where})
            if spot in floor_changes:
                raise MapFormatError(_("%(tile)s has two floor changes.") % {"tile": _name(spot)})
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
    league = data.get("league")
    if league not in LEAGUES:
        raise MapFormatError(_("The map's league must be line or maze."))
    raw_size = _dict(data.get("size"), _("The map's size"))
    size = (
        _int(raw_size.get("width"), _("The map's width"), 1, MAX_SIDE),
        _int(raw_size.get("length"), _("The map's length"), 1, MAX_SIDE),
        _int(raw_size.get("floors", 1), _("The map's floors"), 1, MAX_FLOORS),
    )
    holes_list = _holes(data, size)
    holes = {tuple(h) for h in holes_list}
    types_list = _types(data)
    types = {t["id"]: t for t in types_list}
    doc = {
        "format": FORMAT,
        "version": VERSION,
        "league": league,
        "name": _text(data.get("name", ""), _("The map's name"), empty=True),
        "finished": bool(data.get("finished")),
        "size": {"width": size[0], "length": size[1], "floors": size[2]},
        "holes": holes_list,
        "types": types_list,
    }
    designs, tiles = {}, {}
    league_type = data.get("league_type", "standard")
    if league_type not in LEAGUE_TYPES:
        raise MapFormatError(_("The map's league type must be standard or entry."))
    doc["league_type"] = league_type
    if league == "line":
        doc["start"] = _start(data.get("start"), size, _("The start tile"), holes)
        tile_set = _tile_set(data)
        designs = tile_set["designs"]
        tiles = _line_tiles(data, size, designs, holes)
        victims = _dict(data.get("victims") or {}, _("The map's victims"))
        live, dead = victims.get("live", 0), victims.get("dead", 0)
        doc["victims"] = {
            "live": _int(live, _("The live victims"), 0, MAX_VICTIMS),
            "dead": _int(dead, _("The dead victims"), 0, MAX_VICTIMS),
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
