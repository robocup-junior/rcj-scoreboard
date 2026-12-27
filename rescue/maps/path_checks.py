"""Is the path of a map possible? The route checks of the map builders (spec D58), as
:class:`rescue.maps.checks.MapProblem` lists: a Must fix (the map cannot be judged as it is), a To do
or a Note, each with the tiles to highlight (``tiles``, ``"x,y,z"`` keys; ``tile`` is the first).

* :func:`line_path_problems`: the route (:mod:`rescue.maps.line_route`) reaches the end tile (or,
  when the map has an evacuation zone, its entrance and, with an exit, the exit and then the end
  tile), loops nowhere, leaves no dead end without a way out, and every placed tile is on it or
  joined to it; the zone (:mod:`rescue.maps.line_zone`) has one entrance, at most one exit, and is
  closed by walls. A map with no entrance has no zone and no zone check. An **Entry** map
  (``league_type``, D104) ends its route at the zone and may have no exit: an exit is a Must fix
  (as a Maze Entry map's refused elements are: the map says one thing and the league another, and
  the exit would silently do nothing).
* :func:`maze_path_problems`: from the start every checkpoint and every victim is reachable
  (:func:`rescue.maps.maze_linear.analyse`; a checkpoint is a type with the ``ends_stretch`` effect,
  a victim one placed on a wall), and the robot can get back to the start from where it
  has been: a To do, a Must fix when the rules pay an exit bonus (which asks the robot to stand on
  the start tile).

Pure; messages are plain sentences.
"""

from __future__ import annotations

from collections import deque

from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from rescue.elements.schema import effect, role_tiles
from rescue.maps import floors, line_route, line_zone
from rescue.maps.maze_linear import analyse
from rescue.maps.tile_library import connections
from rescue.rules.layout.check import MUST, NOTE, TODO

SHOWN = 4  # tiles named in a message; the problem's ``tiles`` has them all


def _problem(level: str, code: str, message: str, tiles: list[tuple]):
    from rescue.maps.checks import MapProblem  # late: checks calls these checks

    keys = tuple(dict.fromkeys(",".join(map(str, t)) for t in tiles))
    return MapProblem(level, code, message, tile=keys[0] if keys else "", tiles=keys)


def tile_label(spot) -> str:
    x, y, z = spot  # counted from 1, column first, as the Checks card names tiles
    if not z:
        return f"({x + 1}, {y + 1})"
    return _("(%(x)s, %(y)s, floor %(floor)s)") % {"x": x + 1, "y": y + 1, "floor": z}


def _names(spots: list[tuple]) -> str:
    shown = ", ".join(tile_label(s) for s in spots[:SHOWN])
    return shown + (", …" if len(spots) > SHOWN else "")


def _spot(key: str) -> tuple[int, int, int]:
    x, y, z = (int(part) for part in key.split(","))
    return x, y, z


# --- Line -----------------------------------------------------------------------------------


def line_path_problems(doc: dict, designs: dict | None = None) -> list:
    """The problems of the route of a Line map (``designs``: the tile designs by id when not the
    map's own). A map with no start tile has no route problems (the Checks card says so); the zone's
    and the tiles that do not meet are a problem all the same."""
    if doc.get("start") is None:
        return _zone_problems(doc, []) + _mismatched(doc, designs)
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
                _(
                    "The line does not leave the start tile %(tile)s: its tile has no line from any side that leads to a tile."
                )
                % {"tile": tile_label(last[0])},
                last,
            )
        )
    elif end == "loop":
        found.append(
            _problem(
                MUST,
                "route-loop",
                _(
                    "The route loops without ending: after tile %(tile)s it drives the same way over a tile again."
                )
                % {"tile": tile_label(last[0])},
                list(dict.fromkeys(tuple(p["tile"]) for p in passages)),
            )
        )
    elif end == "left":
        found.append(
            _problem(
                MUST,
                "route-left",
                _(
                    "The line is left at tile %(tile)s: it leads to no tile, or to one whose line does not join it."
                )
                % {"tile": tile_label(last[0])},
                last,
            )
        )
    found += _zone_route(doc, passages, end, last)
    found += _dead_ends(passages)
    found += _strays(doc, designs, passages)
    found += _zone_problems(doc, passages)
    found += _mismatched(doc, designs)
    return found


def _zone_route(doc: dict, passages: list[dict], end: str, last: list) -> list:
    """Where the route must end: at the entrance when the zone has no exit (always on an Entry map,
    D104: the line ends at the zone); at the exit and then the end tile when it has one; at the end
    tile when the map has no zone."""
    entrances = line_zone.marks(doc, line_zone.ENTRANCE)
    exits = line_zone.marks(doc, line_zone.EXIT) if line_zone.expects_exit(doc) else []
    found = []
    reached = any(p["zone"] for p in passages)
    if entrances and not reached:
        found.append(
            _problem(
                MUST, "route-no-zone", _("The route does not reach the evacuation zone."), last
            )
        )
    if entrances and exits and reached:
        spot = tuple(exits[0]["tile"])
        if spot not in {tuple(p["tile"]) for p in passages}:
            found.append(
                _problem(
                    MUST,
                    "route-no-exit",
                    _(
                        "The route does not reach the exit: the line does not begin again on its tile."
                    ),
                    [spot],
                )
            )
    if (not entrances or exits) and end != "goal" and not found:
        found.append(
            _problem(MUST, "route-no-end", _("The route does not reach the end tile."), last)
        )
    return found


def _marked(code: str, message: str, marks: list[dict]) -> list:
    return [_problem(MUST, code, message, [tuple(e["tile"]) for e in marks])] if marks else []


def _zone_problems(doc: dict, passages: list[dict]) -> list:
    """The checks of the evacuation zone itself (D80): an exit needs an entrance, one entrance and
    one exit at most, walls that close the zone, and a Note for walls that enclose nothing."""
    entrances, exits = (
        line_zone.marks(doc, line_zone.ENTRANCE),
        line_zone.marks(doc, line_zone.EXIT),
    )
    found = []
    if exits and not entrances:
        found += _marked("zone-exit-no-entrance", _("The exit has no entrance."), exits)
    if len(entrances) > 1:
        found += _marked(
            "zone-two-entrances",
            _("The map has two evacuation zone entrances: keep one."),
            entrances,
        )
    if exits and doc.get("league_type") == "entry":
        found += _marked(
            "zone-exit-entry",
            _("An Entry map has no zone exit: the line ends at the evacuation zone's entrance."),
            exits,
        )
    if len(exits) > 1:
        found += _marked(
            "zone-two-exits", _("The map has two evacuation zone exits: keep one."), exits
        )
    zone = line_zone.tiles(doc)
    if entrances and not exits and line_zone.expects_exit(doc):
        found.append(
            _problem(
                MUST,
                "zone-no-exit",
                _(
                    "The evacuation zone has no exit: place the exit marker on the tile before its exit gap."
                ),
                [tuple(entrances[0]["tile"])],
            )
        )
    if zone and exits and line_zone.beyond(exits[0]) not in zone:
        found.append(
            _marked(
                "zone-exit-away",
                _(
                    "The exit is not next to the evacuation zone: its edge must face the zone's exit gap."
                ),
                exits[:1],
            )[0]
        )
    if entrances and not doc["walls"]:
        found.append(
            _problem(NOTE, "zone-no-walls", _("The evacuation zone has no walls yet."), [])
        )
    elif entrances:
        leaks = line_zone.leaks(doc, zone, [tuple(p["tile"]) for p in passages])
        if leaks:
            found.append(
                _problem(
                    MUST,
                    "zone-not-closed",
                    _(
                        "The evacuation zone is not closed: its walls leave a gap besides its entrance and exit, so the zone reaches tile %(tile)s (it must stay outside)."
                    )
                    % {"tile": tile_label(leaks[0])},
                    leaks,
                )
            )
    loose = line_zone.loose_walls(doc, zone)
    if loose:
        spots = [(w["x"], w["y"], w["z"]) for w in loose]
        found.append(
            _problem(
                NOTE,
                "walls-outside-zone",
                ngettext(
                    "%(count)s wall encloses no evacuation zone: %(tiles)s.",
                    "%(count)s walls enclose no evacuation zone: %(tiles)s.",
                    len(loose),
                )
                % {"count": len(loose), "tiles": _names(spots)},
                spots,
            )
        )
    return found


def mismatched_pairs(doc: dict, designs: dict | None = None) -> list[tuple]:
    """``[((x, y, z), (x, y, z), "east" | "south")]``: the placed tiles whose edge points do not meet
    the ones of the tile beside them on the edge they share (the turned points of both, spec D68). A
    tile inside the evacuation zone is left out: the line ends at the zone and begins again at its
    exit."""
    designs = doc["tile_set"]["designs"] if designs is None else designs
    zone = line_zone.tiles(doc)
    tiles = {(t["x"], t["y"], t["z"]): t for t in doc["tiles"]}
    found = []
    for spot, t in sorted(tiles.items(), key=lambda kv: kv[0][::-1]):
        for side in ("east", "south"):
            dx, dy = line_route.STEP[side]
            other = tiles.get((spot[0] + dx, spot[1] + dy, spot[2]))
            if other is None:
                continue
            a, b = designs[t["design"]], designs[other["design"]]
            if spot in zone or (other["x"], other["y"], other["z"]) in zone:
                continue
            if not connections.neighbours_match(
                connections.document_design(a),
                t["rotation"],
                t["mirror"],
                connections.document_design(b),
                other["rotation"],
                other["mirror"],
                side,
            ):
                found.append((spot, (other["x"], other["y"], other["z"]), side))
    return found


def _mismatched(doc: dict, designs: dict | None) -> list:
    """A Must fix for each pair of neighbouring tiles whose line points do not meet."""
    return [
        _problem(
            MUST,
            "tile-mismatch",
            _(
                "The tiles %(one)s and %(other)s don't meet: their lines leave the edge they share at different places."
            )
            % {"one": tile_label(a), "other": tile_label(b)},
            [a, b],
        )
        for a, b, _side in mismatched_pairs(doc, designs)
    ]


def _xyz(spot: dict) -> tuple[int, int, int]:
    return spot["x"], spot["y"], spot["z"]


def _dead_ends(passages: list[dict]) -> list:
    """A dead end turns the robot round; it has a way out when the route then reaches a tile it
    had not been on before (or the zone)."""
    found = []
    for i, p in enumerate(passages):
        if p["enter"] is None or p["enter"] != p["exit"]:
            continue
        before = {tuple(q["tile"]) for q in passages[: i + 1]}
        if not any(tuple(q["tile"]) not in before or q["zone"] for q in passages[i + 1 :]):
            spot = tuple(p["tile"])
            found.append(
                _problem(
                    MUST,
                    "dead-end-no-way-out",
                    _(
                        "The dead end at tile %(tile)s has no way out: turning round leads back onto a stretch that ends."
                    )
                    % {"tile": tile_label(spot)},
                    [spot],
                )
            )
    return found


def _strays(doc: dict, designs: dict | None, passages: list[dict]) -> list:
    """Tiles that are not on the route and whose line is joined to none that is."""
    course = line_route.Course(doc, designs)
    tiles = course.tiles
    on_route = {tuple(p["tile"]) for p in passages}
    zone = {s for s in tiles if course.zone(s)}
    reached, queue = set(on_route), deque(on_route)
    while queue:
        for other in course.neighbours(queue.popleft()):
            if other not in reached:
                reached.add(other)
                queue.append(other)
    lost = sorted((s for s in tiles if s not in reached and s not in zone), key=lambda s: s[::-1])
    if not lost:
        return []
    return [
        _problem(
            TODO,
            "tile-off-route",
            ngettext(
                "%(count)s tile is not on the route and not connected to it: %(tiles)s.",
                "%(count)s tiles are not on the route and not connected to it: %(tiles)s.",
                len(lost),
            )
            % {"count": len(lost), "tiles": _names(lost)},
            lost,
        )
    ]


# --- Maze -----------------------------------------------------------------------------------


def _open_edges(doc: dict) -> dict[tuple, list[tuple]]:
    """Where a robot can go from each tile of a Maze map: across an edge with no wall (the border and
    the edges along holes are walls), and through a floor change (both ways: the partner leads back)."""
    width, length, floor_count = (doc["size"][k] for k in ("width", "length", "floors"))
    walls = {(w["side"], w["x"], w["y"], w["z"]) for w in doc["walls"]}
    holes = {(x, y) for x, y in doc["holes"]}
    changes = floors.floor_links(doc)
    out = {}
    for z in range(floor_count):
        for y in range(length):
            for x in range(width):
                if (x, y) in holes:
                    continue
                here = []
                for side, (dx, dy) in line_route.STEP.items():
                    nx, ny = x + dx, y + dy
                    if not (0 <= nx < width and 0 <= ny < length) or (nx, ny) in holes:
                        continue
                    edge = (side, x, y, z) if side in ("north", "west") else None
                    if edge is None:
                        edge = ("north" if side == "south" else "west", nx, ny, z)
                    if edge not in walls:
                        here.append((nx, ny, z))
                if (x, y, z) in changes:
                    here.append((x, y, changes[x, y, z]))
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


def maze_path_problems(doc: dict, rule_set_layout=None, *, graph=None) -> list:
    """The problems of the path of a Maze map document, read with the types it embeds.
    ``rule_set_layout`` and ``graph`` (the rule set's): without an exit bonus input the missing way
    back is only a To do. A map with no start tile has none (the Checks card says so)."""
    starts = role_tiles(doc, "start")
    if not starts:
        return []
    found = []
    types = {t["id"]: t for t in doc["types"]}
    reachable = {_spot(k) for k in analyse(doc).reachable}
    origin = starts[0]
    for code, message, wanted in (
        (
            "no-way-to-checkpoint",
            _("No way from the start to the checkpoint at %(tiles)s."),
            {_tile(e) for e in doc["elements"] if effect(types[e["type"]], "ends_stretch")},
        ),
        (
            "no-way-to-victim",
            _("No way from the start to the victim at %(tiles)s."),
            {_tile(e) for e in doc["elements"] if _victim(types, e)},
        ),
    ):
        lost = sorted(wanted - reachable, key=lambda s: s[::-1])
        if lost:
            found.append(_problem(MUST, code, message % {"tiles": _names(lost)}, lost))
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
        if _exit_bonus(rule_set_layout, graph):
            level = MUST
            message = _(
                "No way back to the start from tile %(tile)s: the exit bonus needs the robot to stand on the start tile."
            )
        else:
            level = TODO
            message = _("No way back to the start from tile %(tile)s.")
        found.append(
            _problem(
                level, "no-way-back", message % {"tile": tile_label(farthest)}, [farthest, *stuck]
            )
        )
    return found


def _tile(element: dict) -> tuple[int, int, int]:
    return tuple(element["tile"])


def _victim(types: dict, element: dict) -> bool:
    return types[element["type"]]["placement"] == "wall"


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
