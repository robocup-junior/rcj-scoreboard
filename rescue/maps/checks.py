"""What is wrong or unfinished on a map, against the rules of its stage: the Checks card of the map
builder. Pure: a normalized definition, the layout and graph of the stage's rule set (or None for
both when the stage has no usable rules) and the league kind.

Each problem is a Must fix (the map cannot be judged as it is), a To do (a judge cannot enter
something yet) or a Note, and carries the tile or element the builder's button selects. The only
line about the rules is the one count every screen words the same way: ``Judge screen: N inputs
are not set up yet``.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass

from rescue.constants import RESCUE_MAZE_VICTIM_EDGES
from rescue.maps import elements
from rescue.maps.maze_linear import recalculate
from rescue.rules.layout import check as layout_check
from rescue.rules.layout import model
from rescue.rules.layout.check import MUST, NOTE, TODO

RULES_TODO = "rules-todo"


@dataclass
class MapProblem:
    level: str
    code: str
    message: str
    tile: str = ""  # "x,y,z": the tile the button selects
    element: str = ""  # the placed element's id, when one is meant


def _tile_name(key: str) -> str:
    x, y, z = elements.parse_tile(key)
    return f"({x}, {y}, floor {z})" if z else f"({x}, {y})"


def maze_tile_spots(definition: dict) -> list[str]:
    """Every tile place of a Maze map, floor by floor."""
    return [
        elements.tile_key(x, y, z)
        for z in range(definition["height"])
        for y in range(1, 2 * definition["length"], 2)
        for x in range(1, 2 * definition["width"], 2)
    ]


def maze_unreachable(definition: dict) -> list[str]:
    """Tile places no robot can get to from the start tile (none when there is no start tile)."""
    start = definition.get("startTile") or {}
    if (start.get("x", 0), start.get("y", 0), start.get("z", 0)) == (0, 0, 0):
        return []
    reachable = recalculate(copy.deepcopy(definition)).reachable
    return [key for key in maze_tile_spots(definition) if key not in reachable]


def _maze_victims(definition: dict):
    for key, cell in sorted((definition.get("cells") or {}).items()):
        tile = cell.get("tile") if isinstance(cell, dict) else None
        for edge in RESCUE_MAZE_VICTIM_EDGES:
            marker = (tile or {}).get("victims", {}).get(edge, elements.NO_VICTIM)
            if marker != elements.NO_VICTIM:
                yield key, marker


def _geometry(definition: dict, kind: str) -> list[MapProblem]:
    found: list[MapProblem] = []
    if kind == elements.MAZE:
        start = definition.get("startTile") or {}
        if (start.get("x", 0), start.get("y", 0), start.get("z", 0)) == (0, 0, 0):
            return [
                MapProblem(
                    MUST,
                    "no-start",
                    "No start tile: linear and floating tiles can't be worked out yet.",
                )
            ]
        lost = maze_unreachable(definition)
        if lost:
            names = ", ".join(_tile_name(k) for k in lost[:4]) + (", …" if len(lost) > 4 else "")
            found.append(
                MapProblem(
                    MUST,
                    "unreachable",
                    f"{len(lost)} tile{'s' if len(lost) != 1 else ''} can't be reached from the "
                    f"start: {names}.",
                    tile=lost[0],
                )
            )
        return found
    start = definition.get("startTile") or {}
    if start.get("x", -1) < 0:
        found.append(MapProblem(TODO, "no-start", "No start tile: the path can't be followed yet."))
    return found


def _victims(definition: dict, layout: dict) -> list[MapProblem]:
    """Line: the live and dead victims of the last stretch, when the rules take them."""
    if not any(e.get("rows") == "added" for e in layout["inputs"].values()):
        return []
    live, dead = (
        (definition.get("victims") or {}).get("live", 0),
        (definition.get("victims") or {}).get("dead", 0),
    )
    if live + dead == 0:
        return [
            MapProblem(
                TODO,
                "no-victims",
                "The map has no live or dead victims, so the judge has none to add in the last stretch.",
            )
        ]
    return [MapProblem(NOTE, "victims", f"Victims in the last stretch: {live} live, {dead} dead.")]


def _with_layout(definition: dict, layout: dict, graph: dict, kind: str) -> list[MapProblem]:
    found: list[MapProblem] = []
    types = model.element_types(layout)
    for entry in definition.get("elements") or []:
        if entry["type"] not in types:
            found.append(
                MapProblem(
                    MUST,
                    "unknown-type",
                    f"Element {entry['id']} is of a type the rules do not have, so the judge can't enter it.",
                    tile=entry["tile"],
                    element=entry["id"],
                )
            )
    if kind == elements.MAZE:
        known = {t["store"]["value"] for t in types.values() if t["store"]["kind"] == "victim"}
        for key, marker in _maze_victims(definition):
            if marker not in known:
                found.append(
                    MapProblem(
                        MUST,
                        "unknown-victim",
                        f"The {marker} victim on tile {_tile_name(key)} has no element type in "
                        "the rules, so the judge can't score it.",
                        tile=key,
                    )
                )
    inputs = {n["id"] for n in graph["nodes"]}
    for t in types.values():
        scored = t.get("scored_by")
        if scored and scored["input"] not in inputs:
            placed = elements.placements(definition, kind, t)
            if placed:
                found.append(
                    MapProblem(
                        NOTE,
                        "input-removed",
                        f"{t['name']} is placed {len(placed)} time{'s' if len(placed) != 1 else ''}, but "
                        "its input was removed from the rules: it scores nothing.",
                        tile=placed[0]["tile"],
                        element=placed[0].get("id", ""),
                    )
                )
    todo = layout_check.to_do_count(layout_check.check(layout, graph))
    if todo:
        found.append(
            MapProblem(
                TODO,
                RULES_TODO,
                f"Judge screen: {todo} input{' is' if todo == 1 else 's are'} not set up yet.",
            )
        )
    return found


def check_map(
    definition: dict, layout: dict | None, graph: dict | None, kind: str
) -> list[MapProblem]:
    """The problems of a map, Must fix first, each group in the order found."""
    found = _geometry(definition, kind)
    if layout is not None and graph is not None:
        if kind == elements.LINE:
            found += _victims(definition, layout)
        found += _with_layout(definition, layout, graph, kind)
    order = {MUST: 0, TODO: 1, NOTE: 2}
    return sorted(found, key=lambda p: order[p.level])
