"""What is wrong or unfinished on a map, against the rules of its stage: the Checks card of the map
builder. Pure: a map document, the layout and graph of the stage's rule set (None for both
when the stage has no usable rules).

A map is checked as its document (:mod:`rescue.maps.format`): :func:`check_maze`, :func:`check_line`.

Each problem is a Must fix (the map cannot be judged as it is), a To do (a judge cannot enter
something yet) or a Note, and carries the tile or element the builder's button selects. The only
line about the rules is the one count every screen words the same way: ``Judge screen: N inputs
are not set up yet``.
"""

from __future__ import annotations

from rescue.elements.schema import effect, role_tiles
from rescue.maps import elements, grid
from rescue.maps import model as map_model
from rescue.maps.maze_linear import analyse
from rescue.maps.path_checks import MapProblem, line_path_problems
from rescue.maps.rings import rings_state
from rescue.maps.tile_library import sets
from rescue.rules.layout import check as layout_check
from rescue.rules.layout.check import ELEMENT_INPUTS, MUST, NOTE, TODO

RULES_TODO = "rules-todo"

#: Rule 4.4.6.1: a victim may not hang on or next to these tiles, by the rule set input their type
#: links to. A type with the ``no_entry`` effect, such as the black tile, is added by what it does,
#: and a red tile, which no input scores, by its id.
VICTIM_FORBIDDEN_ON = ("in_blue", "in_steps", "in_ramp", "in_speedbump")
RED_TILE = "red"
_ORDER = {MUST: 0, TODO: 1, NOTE: 2}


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
                    tile=grid.tile_key(here[0]["tile"]),
                    element=here[0]["id"],
                )
            )
    return found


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


def _kind_of(changes: dict, types: dict, holds: dict, spot: tuple) -> str | None:
    """What at ``spot`` a victim may not hang on, as words, or None."""
    for type_id in holds.get(spot, ()):
        t = types[type_id]
        if effect(t, "no_entry") or elements.feeds(t, VICTIM_FORBIDDEN_ON) or type_id == RED_TILE:
            return f"a {t['name'].lower()}"
    if spot in changes:
        return "a tile that changes floor"
    return None


def _victims(doc: dict, types: dict) -> list[MapProblem]:
    walls = grid.walls(doc)
    holds: dict[tuple, list[str]] = {}
    for e in doc["elements"]:
        holds.setdefault(tuple(e["tile"]), []).append(e["type"])
    changes = grid.floor_links(doc)
    found = []
    for e in map_model.ordered(doc["elements"]):
        t = types[e["type"]]
        if t["placement"] != "wall":
            continue
        spot, side = tuple(e["tile"]), e["wall"]
        name = f"{t['name']} on {elements.tile_label(*spot)}"
        key = grid.tile_key(spot)
        reasons, tiles = [], [key]
        if (own := _kind_of(changes, types, holds, spot)) is not None:
            reasons.append(f"is on {own}")
        across = grid.step(spot, side)
        if (beyond := _kind_of(changes, types, holds, across)) is not None:
            reasons.append(f"hangs next to {beyond} on {elements.tile_label(*across)}")
            tiles.append(grid.tile_key(across))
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
        if grid.edge(spot, side) not in walls:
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


def _rings_field(element_type: dict) -> dict | None:
    return next((f for f in element_type["fields"] if f["kind"] == "rings"), None)


def _cognitive(doc: dict, types: dict) -> list[MapProblem]:
    """The state of a cognitive target is its rings': rings that are no full pattern, a stored
    state that is not what they make, and rings that make no state unless the target says fake."""
    found = []
    for e in doc["elements"]:
        field = _rings_field(types[e["type"]])
        if field is None:
            continue
        rule, key = field["rings"], grid.tile_key(e["tile"])
        read = rings_state(e["attrs"].get(field["key"]), rule)
        stored = e["attrs"].get(field.get("decides") or "state")
        where = f"{types[e['type']]['name']} on {elements.tile_label(*e['tile'])}"
        if read is None:
            message = f"{where} has no full pattern of {rule['count']} rings."
        elif stored is not None and stored != read:
            message = f"{where} says it is {stored}, but its rings make it {read}."
        elif read == rule["other"] and stored != read:
            message = (
                f"{where} has rings that make no state: mark it {read} on purpose, or change them."
            )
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
        t = types[e["type"]]
        if elements.feeds(t, elements.ENTRY_REFUSED) or t["placement"] == "wall":
            key = grid.tile_key(e["tile"])
            found.append(
                MapProblem(
                    MUST,
                    "entry-refused",
                    f"{t['name']} on {elements.tile_label(*e['tile'])} is not allowed in "
                    "Rescue Maze Entry.",
                    tile=key,
                    element=e["id"],
                    tiles=(key,),
                )
            )
    return found


def _unreachable(doc: dict) -> list[MapProblem]:
    reachable = analyse(doc).reachable
    lost = [spot for spot in sorted(grid.tiles(doc)) if grid.tile_key(spot) not in reachable]
    if not lost:
        return []
    names = ", ".join(elements.tile_label(*s) for s in lost[:4]) + (", …" if len(lost) > 4 else "")
    keys = tuple(map(grid.tile_key, lost))
    return [
        MapProblem(
            MUST,
            "unreachable",
            f"{_plural(len(lost), 'tile')} can't be reached from the start: {names}.",
            tile=keys[0],
            tiles=keys,
        )
    ]


def check_maze(doc: dict, layout: dict | None, graph: dict | None) -> list[MapProblem]:
    """The problems of a Maze map document, Must fix first, each group in the order found.
    ``layout`` and ``graph``: the stage's rules, or None."""
    types = map_model.types(doc)
    starts = role_tiles(doc, "start")
    if not starts:
        found = [
            MapProblem(
                MUST,
                "no-start",
                "No start tile: linear and floating tiles can't be worked out yet.",
            )
        ]
    else:
        found = _unreachable(doc)
        if len(starts) > 1:
            names = ", ".join(elements.tile_label(*s) for s in starts)
            keys = tuple(map(grid.tile_key, starts))
            found.append(
                MapProblem(
                    MUST,
                    "many-starts",
                    f"{len(starts)} start tiles ({names}): a map has one.",
                    tile=keys[1],
                    tiles=keys,
                )
            )
    found += _victims(doc, types) + _cognitive(doc, types) + _entry(doc, types)
    if layout is not None and graph is not None:
        found += _removed_inputs(doc, graph)
        found += _rules_todo(layout, graph)
    return _sorted(found)


# --- Line: the map document -------------------------------------------------------------------


def _geometry(doc: dict) -> list[MapProblem]:
    if doc["start"] is None:
        return [MapProblem(TODO, "no-start", "No start tile: the path can't be followed yet.")]
    return []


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
        cleared = sets.link_attrs(design, layout["inputs"]).cleared
        if not cleared:
            continue
        tiles = tuple(grid.tile_key(t) for t in doc["tiles"] if t["design"] == key)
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
    found = _geometry(doc) + line_path_problems(doc)
    if layout is not None and graph is not None:
        found += _line_victims(doc, layout) + _line_with_layout(doc, layout, graph)
    return _sorted(found)
