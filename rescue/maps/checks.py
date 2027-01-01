"""What is wrong or unfinished on a map, against the rules of its stage: the Checks card of the map
builder. Pure: a map document, the layout and graph of the stage's rule set (or None for
both when the stage has no usable rules) and the league kind.

A map is checked as its document (:mod:`rescue.maps.format`): :func:`check_maze`, :func:`check_line`.

Each problem is a Must fix (the map cannot be judged as it is), a To do (a judge cannot enter
something yet) or a Note, and carries the tile or element the builder's button selects. The only
line about the rules is the one count every screen words the same way: ``Judge screen: N inputs
are not set up yet``.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from rescue.elements import options as element_options
from rescue.elements.schema import effect, role_tiles
from rescue.maps import elements, line_placement
from rescue.maps import format as map_format
from rescue.maps import model as map_model
from rescue.maps.maze_linear import analyse
from rescue.maps.path_checks import line_path_problems, tile_label
from rescue.maps.rings import rings_state
from rescue.maps.tile_library import sets
from rescue.rules.layout import check as layout_check
from rescue.rules.layout.check import ELEMENT_INPUTS, MUST, NOTE, TODO

RULES_TODO = "rules-todo"

#: Rule 4.4.6.1: a victim may not hang on or next to these tiles (by the library's type id; a type
#: with the ``no_entry`` effect, such as the black tile, is added by what it does).
VICTIM_FORBIDDEN_ON = ("blue", "red", "stair", "ramp", "speedbump")
_ACROSS = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
_ORDER = {MUST: 0, TODO: 1, NOTE: 2}


@dataclass
class MapProblem:
    level: str
    code: str
    message: str
    tile: str = ""  # "x,y,z": the tile the button selects
    element: str = ""  # the placed element's id, when one is meant
    tiles: tuple[str, ...] = ()  # every tile the problem is about, the first one is ``tile``


def _sorted(found: list[MapProblem]) -> list[MapProblem]:
    return sorted(found, key=lambda p: _ORDER[p.level])


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _removed_inputs(doc: dict, graph: dict) -> list[MapProblem]:
    """A Note for each embedded type placed on the map whose input is not an element input of the
    rules (it left the rules, or the rule set is another one): it scores nothing there."""
    inputs = {n["id"] for n in graph["nodes"] if n.get("type") in ELEMENT_INPUTS}
    found = []
    for t in doc["types"]:
        link = t["link"]
        here = map_model.elements_of(doc, t["id"])
        if link and link["input"] not in inputs and here:
            found.append(
                MapProblem(
                    NOTE,
                    "input-removed",
                    f"{t['name']} is placed {_plural(len(here), 'time')}, but its input is not in "
                    "the rules: it scores nothing.",
                    tile=_key_of(here[0]["tile"]),
                    element=here[0]["id"],
                )
            )
    return found


def _key_of(tile) -> str:
    return tile if isinstance(tile, str) else map_model.tile_key(tile)


def _rules_todo(layout: dict, graph: dict) -> list[MapProblem]:
    todo = layout_check.to_do_count(layout_check.check(layout, graph))
    if not todo:
        return []
    return [
        MapProblem(
            TODO,
            RULES_TODO,
            f"Judge screen: {todo} input{' is' if todo == 1 else 's are'} not set up yet.",
        )
    ]


# --- Maze: the map document -----------------------------------------------------------------


def _tile_name(key: str) -> str:
    return tile_label(elements.parse_tile(key))


def _walls(doc: dict) -> set[tuple[str, int, int, int]]:
    """Every wall edge as ``("north" | "west", x, y, z)`` (the one name an edge has)."""
    return {(w["side"], w["x"], w["y"], w["z"]) for w in doc["walls"]}


def _has_wall(doc: dict, walls, x: int, y: int, z: int, side: str) -> bool:
    dx, dy = _ACROSS[side]
    nx, ny = x + dx, y + dy
    width, length, _floors = map_model.size(doc)
    if not (0 <= nx < width and 0 <= ny < length) or [nx, ny] in doc["holes"]:
        return True  # the border, and the edge along a hole
    if side in ("north", "west"):
        return (side, x, y, z) in walls
    return ("north" if side == "south" else "west", nx, ny, z) in walls


def _on_tile(element_type: dict, tile) -> dict:
    """The words of a message that starts "<type> on <tile>"."""
    return {"type": element_type["name"], "tile": tile_label(tile)}


def _kind_of(changes: dict, types: dict, holds: dict, spot: tuple) -> str | None:
    """What at ``spot`` a victim may not hang on, as words, or None."""
    for type_id in holds.get(spot, ()):
        t = types.get(type_id) or {}
        if effect(t, "no_entry") or type_id in VICTIM_FORBIDDEN_ON:
            return _("a %(type)s") % {"type": str(t.get("name") or type_id).lower()}
    if spot in changes:
        return _("a tile that changes floor")
    return None


def _forbidden(where: dict, own: str | None, beyond: str | None, across: tuple) -> str:
    """Why the victim ``where`` names may not hang there: what it is on, what it hangs next to."""
    words = {**where, "own": own, "beyond": beyond, "across": tile_label(across)}
    if own is None:
        message = _(
            "%(type)s on %(tile)s hangs next to %(beyond)s on %(across)s: a victim may not (rule 4.4.6.1)."
        )
    elif beyond is None:
        message = _("%(type)s on %(tile)s is on %(own)s: a victim may not (rule 4.4.6.1).")
    else:
        message = _(
            "%(type)s on %(tile)s is on %(own)s and hangs next to %(beyond)s on %(across)s: a victim may not (rule 4.4.6.1)."
        )
    return message % words


def _victims(doc: dict, types: dict) -> list[MapProblem]:
    walls = _walls(doc)
    holds: dict[tuple, list[str]] = {}
    for e in doc["elements"]:
        holds.setdefault(tuple(e["tile"]), []).append(e["type"])
    changes = map_model.floor_links(doc)
    found = []
    for e in map_model.ordered(doc["elements"]):
        t = types[e["type"]]
        if t["placement"] != "wall":
            continue
        x, y, z = e["tile"]
        side = e["wall"]
        where = _on_tile(t, e["tile"])
        key = map_model.key(x, y, z)
        tiles = [key]
        own = _kind_of(changes, types, holds, (x, y, z))
        dx, dy = _ACROSS[side]
        across = (x + dx, y + dy, z)
        if (beyond := _kind_of(changes, types, holds, across)) is not None:
            tiles.append(map_model.key(*across))
        if own is not None or beyond is not None:
            found.append(
                MapProblem(
                    MUST,
                    "victim-forbidden",
                    _forbidden(where, own, beyond, across),
                    tile=key,
                    element=e["id"],
                    tiles=tuple(tiles),
                )
            )
        if not _has_wall(doc, walls, x, y, z, side):
            found.append(
                MapProblem(
                    MUST,
                    "victim-no-wall",
                    _("%(type)s on %(tile)s has no wall to hang on.") % where,
                    tile=key,
                    element=e["id"],
                    tiles=(key,),
                )
            )
    return found


def _cognitive(doc: dict, types: dict) -> list[MapProblem]:
    """A cognitive target's rings must give the option it has (D70)."""
    found = []
    for e in doc["elements"]:
        element_type = types[e["type"]]
        ring = element_options.ring_rule(element_type)
        option = element_options.option_of(element_type, e)
        if ring is None or not element_options.has_rings(option):
            continue
        field, rule = ring
        key = map_model.tile_key(e["tile"])
        read = rings_state(e["attrs"].get(field), rule)
        words = {
            **_on_tile(element_type, e["tile"]),
            "count": rule["count"],
            "option": option["name"],
        }
        if read is None:
            message = _("%(type)s on %(tile)s has no full pattern of %(count)s rings.")
        elif read != option["name"]:
            message = _("%(type)s on %(tile)s is %(option)s, but its rings do not give that.")
        else:
            continue
        found.append(
            MapProblem(
                MUST, "cognitive-rings", message % words, tile=key, element=e["id"], tiles=(key,)
            )
        )
    return found


def _entry(doc: dict, types: dict) -> list[MapProblem]:
    if doc.get("league_type") != "entry":
        return []
    found = []
    for e in map_model.ordered(doc["elements"]):
        t = types[e["type"]]
        if e["type"] in elements.ENTRY_REFUSED or t["placement"] == "wall":
            key = map_model.tile_key(e["tile"])
            found.append(
                MapProblem(
                    MUST,
                    "entry-refused",
                    _("%(type)s on %(tile)s is not allowed in Rescue Maze Entry.")
                    % _on_tile(t, e["tile"]),
                    tile=key,
                    element=e["id"],
                    tiles=(key,),
                )
            )
    return found


def _value_words(value) -> str:
    if isinstance(value, bool):
        return _("yes") if value else _("no")
    if isinstance(value, list):
        return ", ".join(map(str, value))
    return str(value) if value != "" else _("empty")


def _type_updates(doc: dict, types: dict) -> list[MapProblem]:
    """What a changed element type left for the organizer (:func:`rescue.elements.embed.
    update_embedded`): elements that share a place because their tile had none free (Must fix), and
    values that were reset (a Note, until the organizer changes or keeps the value)."""
    found, held = [], {}
    for e in map_model.ordered(doc["elements"]):
        t = types[e["type"]]
        key = map_model.tile_key(e["tile"])
        where = _on_tile(t, e["tile"])
        spot = e.get("wall") or e.get("corner")
        # one element per edge or corner of a tile, one of each type elsewhere on it
        first = held.setdefault((key, spot or e["type"]), e)
        if first is not e:
            if not spot:
                message = _(
                    "%(type)s on %(tile)s shares the tile with %(other)s: move or remove one."
                )
            elif spot in map_format.CORNERS:
                message = _(
                    "%(type)s on %(tile)s shares a corner with %(other)s: move or remove one."
                )
            else:
                message = _(
                    "%(type)s on %(tile)s shares an edge with %(other)s: move or remove one."
                )
            found.append(
                MapProblem(
                    MUST,
                    "stacked",
                    message % {**where, "other": types[first["type"]]["name"]},
                    tile=key,
                    element=e["id"],
                    tiles=(key,),
                )
            )
        if reset := e.get("reset"):
            labels = {f["key"]: f["label"] for f in t["fields"]}
            names = {o["id"]: o["name"] for o in t.get("options") or ()}
            values = "; ".join(
                (
                    _("“%(was)s” was removed and it is now %(value)s")
                    % {"was": reset["option_was"], "value": names[v]}
                    if "option_was" in reset
                    else _("it is now %(value)s") % {"value": names[v]}
                )
                if k == "option"
                else _("%(field)s is now %(value)s")
                % {"field": labels.get(k, k), "value": _value_words(v)}
                for k, v in reset.items()
                if k != "option_was"
            )
            found.append(
                MapProblem(
                    NOTE,
                    "value-reset",
                    _("%(type)s on %(tile)s: the element type changed, so %(values)s.")
                    % {**where, "values": values},
                    tile=key,
                    element=e["id"],
                    tiles=(key,),
                )
            )
    return found


def _unreachable(doc: dict) -> list[MapProblem]:
    reachable = analyse(doc).reachable
    lost = [
        key
        for key in (map_model.key(*spot) for spot in map_model.maze_tiles(doc))
        if key not in reachable
    ]
    if not lost:
        return []
    names = ", ".join(_tile_name(k) for k in lost[:4]) + (", …" if len(lost) > 4 else "")
    return [
        MapProblem(
            MUST,
            "unreachable",
            ngettext(
                "%(count)s tile can't be reached from the start: %(names)s.",
                "%(count)s tiles can't be reached from the start: %(names)s.",
                len(lost),
            )
            % {"count": len(lost), "names": names},
            tile=lost[0],
            tiles=tuple(lost),
        )
    ]


def check_maze(doc: dict, layout: dict | None, graph: dict | None) -> list[MapProblem]:
    """The problems of a Maze map document, Must fix first, each group in the order found.
    ``layout`` and ``graph``: the stage's rules, or None."""
    types = map_model.types(doc)
    starts = [map_model.key(*spot) for spot in role_tiles(doc, "start")]
    if not starts:
        found = [
            MapProblem(
                MUST,
                "no-start",
                _("No start tile: linear and floating tiles can't be worked out yet."),
            )
        ]
    else:
        found = _unreachable(doc)
        if len(starts) > 1:
            found.append(
                MapProblem(
                    MUST,
                    "many-starts",
                    _("%(count)s start tiles (%(names)s): a map has one.")
                    % {"count": len(starts), "names": ", ".join(_tile_name(k) for k in starts)},
                    tile=starts[1],
                    tiles=tuple(starts),
                )
            )
    found += _victims(doc, types) + _cognitive(doc, types) + _entry(doc, types)
    found += _type_updates(doc, types)
    if layout is not None and graph is not None:
        found += _removed_inputs(doc, graph)
        found += _rules_todo(layout, graph)
    return _sorted(found)


# --- Line: the map document -------------------------------------------------------------------


def _geometry(doc: dict) -> list[MapProblem]:
    starts = [(t["x"], t["y"], t["z"]) for t in line_placement.start_tiles(doc)]
    found = []
    if doc["start"] is None:
        found.append(
            MapProblem(TODO, "no-start", _("No start tile: the path can't be followed yet."))
        )
    elif not starts:  # a locked map, or one not saved since: the builder drops a start set by hand
        spot = tuple(doc["start"][k] for k in "xyz")
        key = map_model.key(*spot)
        found.append(
            MapProblem(
                NOTE,
                "start-by-hand",
                _("No start tile on the map: the start was set by hand on %(tile)s.")
                % {"tile": tile_label(spot)},
                tile=key,
                tiles=(key,),
            )
        )
    if len(starts) > 1:
        keys = tuple(map_model.key(*spot) for spot in starts)
        found.append(
            MapProblem(
                MUST,
                "many-starts",
                _("%(count)s start tiles (%(names)s): a map has one.")
                % {"count": len(keys), "names": ", ".join(_tile_name(k) for k in keys)},
                tile=keys[1],
                tiles=keys,
            )
        )
    return found


def _line_victims(doc: dict, layout: dict) -> list[MapProblem]:
    """Line: the live and dead victims of the last stretch, when the map has an evacuation zone and
    the rules take them."""
    if not map_model.has_zone(doc) or not any(
        e.get("rows") == "added" for e in layout["inputs"].values()
    ):
        return []
    live, dead = (map_model.victim_counts(doc)[k] for k in ("live", "dead"))
    if live + dead == 0:
        return [
            MapProblem(
                TODO,
                "no-victims",
                "The map has no live or dead victims, so the judge has none to add in the last stretch.",
            )
        ]
    return [MapProblem(NOTE, "victims", f"Victims in the last stretch: {live} live, {dead} dead.")]


def _unavailable(doc: dict, layout: dict) -> list[MapProblem]:
    """A To do for each tile design the map embeds with an attribute the rule set has no input for."""
    found = []
    for key, design in doc["tile_set"]["designs"].items():
        cleared = sets.link_attrs(design, layout).cleared
        if not cleared:
            continue
        tiles = tuple(map_model.tile_key(t) for t in doc["tiles"] if t["design"] == key)
        what = ", ".join(c.name for c in cleared)
        found.append(
            MapProblem(
                TODO,
                "design-unavailable",
                f"Tile design {design.get('name') or key}: {what} {sets.NOT_AVAILABLE}.",
                tile=tiles[0] if tiles else "",
                tiles=tiles,
            )
        )
    return found


def _line_with_layout(doc: dict, layout: dict, graph: dict) -> list[MapProblem]:
    return _removed_inputs(doc, graph) + _unavailable(doc, layout) + _rules_todo(layout, graph)


def check_line(doc: dict, layout: dict | None, graph: dict | None) -> list[MapProblem]:
    """The problems of a Line map document, Must fix first: no start tile, the route (the path
    checks), the victims of the last stretch and what the rules and the tile set do not have."""
    found = _geometry(doc) + line_path_problems(doc) + _type_updates(doc, map_model.types(doc))
    if layout is not None and graph is not None:
        found += _line_victims(doc, layout) + _line_with_layout(doc, layout, graph)
    return _sorted(found)
