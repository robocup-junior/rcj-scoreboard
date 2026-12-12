"""Is the path of a map possible? The route checks of the map builders (spec D58), as
:class:`rescue.maps.checks.MapProblem` lists: a Must fix (the map cannot be judged as it is), a To do
or a Note, each with the tiles to highlight (``tiles``, ``"x,y,z"`` keys; ``tile`` is the first).

* :func:`line_path_problems`: the route (:mod:`rescue.maps.line_route`) reaches the evacuation zone
  and the exit, loops nowhere, leaves no dead end without a way out, and every placed tile is on it
  or joined to it.
* :func:`maze_path_problems`: from the start every checkpoint and every victim is reachable
  (:func:`rescue.maps.maze_linear.analyse`), and the robot can get back to the start from where it
  has been: a To do, a Must fix when the rules pay an exit bonus (which asks the robot to stand on
  the start tile).

Pure; messages are plain sentences.
"""

from __future__ import annotations

from collections import deque

from rescue.maps import line_route
from rescue.maps.maze_linear import analyse
from rescue.rules.layout.check import MUST, TODO

SHOWN = 4  # tiles named in a message; the problem's ``tiles`` has them all


def _problem(level: str, code: str, message: str, tiles: list[tuple]):
    from rescue.maps.checks import MapProblem  # late: checks calls these checks

    keys = tuple(dict.fromkeys(",".join(map(str, t)) for t in tiles))
    return MapProblem(level, code, message, tile=keys[0] if keys else "", tiles=keys)


def _name(spot) -> str:
    x, y, z = spot  # counted from 1, column first, as the Checks card names tiles
    return f"({x + 1}, {y + 1}, floor {z})" if z else f"({x + 1}, {y + 1})"


def _names(spots: list[tuple]) -> str:
    shown = ", ".join(_name(s) for s in spots[:SHOWN])
    return shown + (", …" if len(spots) > SHOWN else "")


def _spot(key: str) -> tuple[int, int, int]:
    x, y, z = (int(part) for part in key.split(","))
    return x, y, z


# --- Line -----------------------------------------------------------------------------------


def line_path_problems(
    doc: dict, designs: dict | None = None, types=None, rule_set_layout=None
) -> list:
    """The problems of the route of a Line map (``designs``: the tile designs by id when not the
    map's own). A map with no start tile has none (the Checks card says so). ``types`` and
    ``rule_set_layout`` are accepted for the same call as the Maze check: the Line rules ask nothing
    of them."""
    if doc.get("start") is None:
        return []
    found = []
    walk = line_route.route(doc, designs)
    passages = walk["passages"]
    end = walk["end"]
    last = [tuple(passages[-1]["tile"])] if passages else [_xyz(doc["start"])]
    if end == "none":
        found.append(
            _problem(
                MUST,
                "route-start",
                f"The line does not leave the start tile {_name(last[0])}: its tile has no line "
                "from any side that leads to a tile.",
                last,
            )
        )
    elif end == "loop":
        found.append(
            _problem(
                MUST,
                "route-loop",
                f"The route loops without ending: after tile {_name(last[0])} it drives the same "
                "way over a tile again.",
                list(dict.fromkeys(tuple(p["tile"]) for p in passages)),
            )
        )
    elif end == "left":
        found.append(
            _problem(
                MUST,
                "route-left",
                f"The line is left at tile {_name(last[0])}: it leads to no tile, or to one whose "
                "line does not join it.",
                last,
            )
        )
    elif end == "zone":
        found.append(
            _problem(
                MUST,
                "route-restart",
                "The line enters the evacuation zone but does not begin again: put the restart "
                "tile next to the zone's exit.",
                [_xyz(doc["start2"])] if doc.get("start2") else last,
            )
        )
    if not any(p["zone"] for p in passages):
        found.append(
            _problem(
                MUST,
                "route-no-zone",
                "The route does not reach the evacuation zone.",
                last,
            )
        )
    if end != "goal":
        found.append(_problem(MUST, "route-no-exit", "The route does not reach the exit.", last))
    found += _dead_ends(passages)
    found += _strays(doc, designs, passages)
    return found


def _xyz(spot: dict) -> tuple[int, int, int]:
    return spot["x"], spot["y"], spot["z"]


def _dead_ends(passages: list[dict]) -> list:
    """A dead end turns the robot round; it has a way out when the route then reaches a tile it
    had not been on before (or the zone)."""
    found = []
    for i, p in enumerate(passages):
        if p["enter"] != p["exit"] or p["exit"] is None:
            continue
        before = {tuple(q["tile"]) for q in passages[: i + 1]}
        if not any(tuple(q["tile"]) not in before or q["zone"] for q in passages[i + 1 :]):
            spot = tuple(p["tile"])
            found.append(
                _problem(
                    MUST,
                    "dead-end-no-way-out",
                    f"The dead end at tile {_name(spot)} has no way out: turning round leads back "
                    "onto a stretch that ends.",
                    [spot],
                )
            )
    return found


def _strays(doc: dict, designs: dict | None, passages: list[dict]) -> list:
    """Tiles that are not on the route and whose line is joined to none that is."""
    designs = doc["tile_set"]["designs"] if designs is None else designs
    tiles = {(t["x"], t["y"], t["z"]): t for t in doc["tiles"]}

    def sides(spot) -> list[str]:
        tile = tiles[spot]
        turns = tile["rotation"] // 90
        paths = designs[tile["design"]]["paths"]
        return sorted({line_route.turn(s, turns) for pair in paths.items() for s in pair})

    def next_to(spot):
        for side in sides(spot):
            tile = tiles[spot]
            other = (
                spot[0] + line_route.STEP[side][0],
                spot[1] + line_route.STEP[side][1],
                spot[2]
                + (1 if side == tile["level_up"] else -1 if side == tile["level_down"] else 0),
            )
            if other in tiles and line_route.opposite(side) in sides(other):
                yield other

    on_route = {tuple(p["tile"]) for p in passages}
    zone = {s for s, t in tiles.items() if designs[t["design"]]["zone"]}
    reached, queue = set(on_route), deque(on_route)
    while queue:
        for other in next_to(queue.popleft()):
            if other not in reached:
                reached.add(other)
                queue.append(other)
    lost = sorted((s for s in tiles if s not in reached and s not in zone), key=lambda s: s[::-1])
    if not lost:
        return []
    n = len(lost)
    return [
        _problem(
            TODO,
            "tile-off-route",
            f"{n} tile{'s are' if n != 1 else ' is'} not on the route and not connected to it: "
            f"{_names(lost)}.",
            lost,
        )
    ]


# --- Maze -----------------------------------------------------------------------------------


def _open_edges(doc: dict) -> dict[tuple, list[tuple]]:
    """Where a robot can go from each tile of a Maze map: across an edge with no wall, and by the
    stairs of a tile that changes floor (one way: the other floor's tile must lead back)."""
    width, length, floors = (doc["size"][k] for k in ("width", "length", "floors"))
    walls = {(w["side"], w["x"], w["y"], w["z"]) for w in doc["walls"]}
    stairs = {(t["x"], t["y"], t["z"]): t["stairs_to"] for t in doc["tiles"]}
    out = {}
    for z in range(floors):
        for y in range(length):
            for x in range(width):
                here = []
                for side, (dx, dy) in line_route.STEP.items():
                    nx, ny = x + dx, y + dy
                    if not (0 <= nx < width and 0 <= ny < length):
                        continue
                    edge = (side, x, y, z) if side in ("north", "west") else None
                    if edge is None:
                        edge = ("north" if side == "south" else "west", nx, ny, z)
                    if edge not in walls:
                        here.append((nx, ny, z))
                if (x, y, z) in stairs:
                    here.append((x, y, stairs[x, y, z]))
                out[x, y, z] = here
    return out


def _exit_bonus(layout, graph) -> bool:
    """Whether the rules pay an exit bonus: a tick input the judge enters in the panel."""
    if not layout or not graph:
        return False
    entered = layout.get("inputs") or {}
    return any(
        n.get("type") == "tick" and (entered.get(n["id"]) or {}).get("enter") == "panel"
        for n in graph["nodes"]
    )


def maze_path_problems(doc: dict, types: dict, rule_set_layout=None, *, graph=None) -> list:
    """The problems of the path of a Maze map document, with ``types`` the element types in force.
    ``rule_set_layout`` and ``graph`` (the rule set's): without an exit bonus input the missing way
    back is only a To do. A map with no start tile has none (the Checks card says so)."""
    start = doc.get("start")
    if start is None:
        return []
    found = []
    reachable = {_spot(k) for k in analyse(doc, types).reachable}
    origin = _xyz(start)
    for what, wanted in (
        ("checkpoint", {_tile(e) for e in doc["elements"] if e["type"] == "checkpoint"}),
        ("victim", {_tile(e) for e in doc["elements"] if _victim(types, e)}),
    ):
        lost = sorted(wanted - reachable, key=lambda s: s[::-1])
        if lost:
            found.append(
                _problem(
                    MUST,
                    f"no-way-to-{what}",
                    f"No way from the start to the {what} at {_names(lost)}.",
                    lost,
                )
            )
    forward = _open_edges(doc)
    back: dict[tuple, list[tuple]] = {}
    for here, there in forward.items():
        for other in there:
            back.setdefault(other, []).append(here)
    distance = _distances(forward, origin)
    returns = set(_distances(back, origin))
    stuck = sorted(
        (s for s in distance if s in reachable and s not in returns), key=lambda s: s[::-1]
    )
    if stuck:
        farthest = max(stuck, key=lambda s: (distance[s], s))
        level = MUST if _exit_bonus(rule_set_layout, graph) else TODO
        found.append(
            _problem(
                level,
                "no-way-back",
                f"No way back to the start from tile {_name(farthest)}"
                + (
                    ": the exit bonus needs the robot to stand on the start tile."
                    if level == MUST
                    else "."
                ),
                [farthest, *stuck],
            )
        )
    return found


def _tile(element: dict) -> tuple[int, int, int]:
    return tuple(element["tile"])


def _victim(types: dict, element: dict) -> bool:
    return (types.get(element["type"]) or {}).get("place") == "edge"


def _distances(edges: dict[tuple, list[tuple]], origin) -> dict[tuple, int]:
    """Steps from ``origin`` to each tile it reaches along ``edges``."""
    steps = {origin: 0}
    queue = deque([origin])
    while queue:
        here = queue.popleft()
        for there in edges.get(here, ()):
            if there not in steps:
                steps[there] = steps[here] + 1
                queue.append(there)
    return steps
