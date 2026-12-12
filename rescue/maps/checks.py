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

from rescue.maps import elements
from rescue.maps import model as map_model
from rescue.maps.maze_linear import analyse
from rescue.maps.path_checks import line_path_problems
from rescue.maps.rings import rings_state
from rescue.maps.tile_library import sets
from rescue.rules.layout import check as layout_check
from rescue.rules.layout import model
from rescue.rules.layout.check import MUST, NOTE, TODO

RULES_TODO = "rules-todo"

#: Rule 4.4.6.1: a victim may not hang on or next to these tiles (by standard type id; the types'
#: ``no_entry`` flag adds the rule set's own, such as the black tile).
VICTIM_FORBIDDEN_ON = ("blue", "red", "steps", "ramp", "speedbump")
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


def _removed_inputs(types, graph: dict, placed) -> list[MapProblem]:
    """A Note for each placed type whose input left the rules (``placed(type)``: its placements)."""
    inputs = {n["id"] for n in graph["nodes"]}
    found = []
    for t in types:
        scored = t.get("scored_by")
        if scored and scored["input"] not in inputs and (here := placed(t)):
            found.append(
                MapProblem(
                    NOTE,
                    "input-removed",
                    f"{t['name']} is placed {_plural(len(here), 'time')}, but its input was "
                    "removed from the rules: it scores nothing.",
                    tile=_key_of(here[0]["tile"]),
                    element=here[0].get("id", ""),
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


def _tile_label(x: int, y: int, z: int) -> str:
    return f"({x + 1}, {y + 1}, floor {z})" if z else f"({x + 1}, {y + 1})"


def _tile_name(key: str) -> str:
    return _tile_label(*elements.parse_tile(key))


def _walls(doc: dict) -> set[tuple[str, int, int, int]]:
    """Every wall edge as ``("north" | "west", x, y, z)`` (the one name an edge has)."""
    return {(w["side"], w["x"], w["y"], w["z"]) for w in doc["walls"]}


def _has_wall(doc: dict, walls, x: int, y: int, z: int, side: str) -> bool:
    dx, dy = _ACROSS[side]
    nx, ny = x + dx, y + dy
    width, length, _floors = map_model.size(doc)
    if not (0 <= nx < width and 0 <= ny < length):
        return True  # the border
    if side in ("north", "west"):
        return (side, x, y, z) in walls
    return ("north" if side == "south" else "west", nx, ny, z) in walls


def _kind_of(doc_tiles: dict, types: dict, holds: dict, spot: tuple) -> str | None:
    """What at ``spot`` a victim may not hang on, as words, or None."""
    for type_id in holds.get(spot, ()):
        t = types.get(type_id) or {}
        if (t.get("flags") or {}).get("no_entry") or type_id in VICTIM_FORBIDDEN_ON:
            return f"a {str(t.get('name') or type_id).lower()}"
    if spot in doc_tiles:
        return "a tile that changes floor"
    return None


def _victims(doc: dict, types: dict) -> list[MapProblem]:
    walls = _walls(doc)
    holds: dict[tuple, list[str]] = {}
    for e in doc["elements"]:
        holds.setdefault(tuple(e["tile"]), []).append(e["type"])
    stairs = {(t["x"], t["y"], t["z"]) for t in doc["tiles"]}
    found = []
    for e in map_model.ordered(doc["elements"]):
        t = types.get(e["type"])
        if t is None or t.get("place") != "edge":
            continue
        x, y, z = e["tile"]
        side = e.get("edge")
        name = f"{t['name']} on {_tile_label(x, y, z)}"
        key = map_model.key(x, y, z)
        reasons, tiles = [], [key]
        if (own := _kind_of(stairs, types, holds, (x, y, z))) is not None:
            reasons.append(f"is on {own}")
        dx, dy = _ACROSS.get(side, (0, 0))
        across = (x + dx, y + dy, z)
        if side in _ACROSS and (beyond := _kind_of(stairs, types, holds, across)) is not None:
            reasons.append(f"hangs next to {beyond} on {_tile_label(*across)}")
            tiles.append(map_model.key(*across))
        if reasons:
            found.append(
                MapProblem(
                    MUST,
                    "victim-forbidden",
                    f"{name} {' and '.join(reasons)}: a victim may not (rule 4.4.6.1).",
                    tile=key,
                    element=e["id"],
                    tiles=tuple(tiles),
                )
            )
        if side not in _ACROSS or not _has_wall(doc, walls, x, y, z, side):
            found.append(
                MapProblem(
                    MUST,
                    "victim-no-wall",
                    f"{name} has no wall to hang on.",
                    tile=key,
                    element=e["id"],
                    tiles=(key,),
                )
            )
    return found


def _rings_attribute(element_type: dict) -> dict | None:
    return next((a for a in element_type.get("attributes") or [] if a.get("kind") == "rings"), None)


def _cognitive(doc: dict, types: dict) -> list[MapProblem]:
    found = []
    for e in doc["elements"]:
        attr = _rings_attribute(types.get(e["type"]) or {})
        if attr is None:
            continue
        rule, key = attr["rings"], map_model.tile_key(e["tile"])
        read = rings_state(e["attrs"].get(attr["key"]), rule)
        state = e["attrs"].get(attr.get("decides") or "state")
        where = f"{types[e['type']]['name']} on {_tile_label(*e['tile'])}"
        if read is None:
            message = f"{where} has no full pattern of {rule.get('count', 5)} rings."
        elif state is not None and state != read:
            message = f"{where} says it is {state}, but its rings make it {read}."
        else:
            continue
        found.append(
            MapProblem(MUST, "cognitive-rings", message, tile=key, element=e["id"], tiles=(key,))
        )
    return found


def _entry(doc: dict, types: dict) -> list[MapProblem]:
    if doc.get("league_type") != "entry":
        return []
    found = []
    for e in map_model.ordered(doc["elements"]):
        t = types.get(e["type"]) or {}
        if e["type"] in elements.ENTRY_REFUSED or t.get("place") == "edge":
            key = map_model.tile_key(e["tile"])
            found.append(
                MapProblem(
                    MUST,
                    "entry-refused",
                    f"{t.get('name', e['type'])} on {_tile_label(*e['tile'])} is not allowed in "
                    "Rescue Maze Entry.",
                    tile=key,
                    element=e["id"],
                    tiles=(key,),
                )
            )
    return found


def _unreachable(doc: dict, types: dict) -> list[MapProblem]:
    reachable = analyse(doc, types).reachable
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
            f"{_plural(len(lost), 'tile')} can't be reached from the start: {names}.",
            tile=lost[0],
            tiles=tuple(lost),
        )
    ]


def check_maze(doc: dict, types: dict, layout: dict | None, graph: dict | None) -> list[MapProblem]:
    """The problems of a Maze map document, Must fix first, each group in the order found.
    ``types``: the element types in force; ``layout`` and ``graph``: the stage's rules, or None."""
    if doc["start"] is None:
        found = [
            MapProblem(
                MUST,
                "no-start",
                "No start tile: linear and floating tiles can't be worked out yet.",
            )
        ]
    else:
        found = _unreachable(doc, types)
    found += _victims(doc, types) + _cognitive(doc, types) + _entry(doc, types)
    if layout is not None and graph is not None:
        for e in doc["elements"]:
            if e["type"] not in types:
                key = map_model.tile_key(e["tile"])
                found.append(
                    MapProblem(
                        MUST,
                        "unknown-type",
                        f"Element {e['id']} is of a type the rules do not have, so the judge can't enter it.",
                        tile=key,
                        element=e["id"],
                        tiles=(key,),
                    )
                )
        found += _removed_inputs(
            model.element_types(layout).values(),
            graph,
            lambda t: map_model.elements_of(doc, t["id"]),
        )
        found += _rules_todo(layout, graph)
    return _sorted(found)


# --- Line: the map document -------------------------------------------------------------------


def _geometry(doc: dict) -> list[MapProblem]:
    if doc["start"] is None:
        return [MapProblem(TODO, "no-start", "No start tile: the path can't be followed yet.")]
    return []


def _line_victims(doc: dict, layout: dict) -> list[MapProblem]:
    """Line: the live and dead victims of the last stretch, when the rules take them."""
    if not any(e.get("rows") == "added" for e in layout["inputs"].values()):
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


def _line_with_layout(doc: dict, types: dict, layout: dict, graph: dict) -> list[MapProblem]:
    found = []
    for e in doc["elements"]:
        if e["type"] not in types:
            key = map_model.tile_key(e["tile"])
            found.append(
                MapProblem(
                    MUST,
                    "unknown-type",
                    f"Element {e['id']} is of a type the rules do not have, so the judge can't enter it.",
                    tile=key,
                    element=e["id"],
                    tiles=(key,),
                )
            )
    found += _removed_inputs(
        model.element_types(layout).values(),
        graph,
        lambda t: map_model.elements_of(doc, t["id"]),
    )
    return found + _unavailable(doc, layout) + _rules_todo(layout, graph)


def check_line(doc: dict, types: dict, layout: dict | None, graph: dict | None) -> list[MapProblem]:
    """The problems of a Line map document, Must fix first: no start tile, the route (the path
    checks), the victims of the last stretch and what the rules and the tile set do not have."""
    found = _geometry(doc) + line_path_problems(doc)
    if layout is not None and graph is not None:
        found += _line_victims(doc, layout) + _line_with_layout(doc, types, layout, graph)
    return _sorted(found)
