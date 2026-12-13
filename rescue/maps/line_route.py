"""The route of a Rescue Line map: the line walked from the start tile, passage by passage.

A **passage** is one drive over one tile: ``{"n", "tile": [x, y, z], "enter", "exit", "elements":
[{"type", "input", "count"}], "checkpoint", "zone"}``. ``enter`` and ``exit`` are the sides of the tile
the robot comes in by and goes out by (a dead end turns round: both are the same side; the start
tile of role ``start`` has no ``enter``). Repeats appear as repeats (``n`` keeps counting), so a
stretch driven back after a dead end lists its tiles again with ``enter`` and ``exit`` swapped.
``checkpoint`` marks the first passage over a tile that holds an element whose type **ends a stretch**
(the effect, not a name: a checkpoint is reached once); ``zone`` the passage whose exit leads into
the evacuation zone (the line ends there; it begins again at the exit tile, when the map has an exit).

An ``elements`` entry is what the passage can score: a placed element of a type (``type``; ``input``
the rule set input its type links to, None for a type with no link) or a link of the tile's design
(``type`` None, ``input`` the input; a gap, an intersection), ``count`` how many.

Where the line goes on is the design's **edge points** (spec D67, D68): the robot comes in by a point
on an edge, leaves by the point the design connects it to (an intersection's exit is decided by its
green markers, a dead end leaves by the point it came in by), both turned with the tile's rotation
and mirror, and meets the next tile at the same point (:func:`rescue.maps.tile_library.connections.
turned_routes`). All of that is read in :meth:`Course.routes`, the one place the route touches a
design. The walk ends at the end tile (role ``end``, a goal), at the evacuation zone when there is no
exit, when the line is left (the exit leads to no tile, or to a tile with no matching point), or
when it would drive the same passage again for ever.

**The zone** (:mod:`rescue.maps.line_zone`, D80) is no tile: it is the walls the entrance's door leads
into. A map with no entrance has no zone and the route ends at the end tile like any map. The line
ends when a passage leaves towards a zone tile (the passage is marked ``zone``, ``end`` is ``zone``);
with an exit on the map the route then **restarts on the exit tile**, the tile carrying the
``zone_exit`` element, and runs on to the end tile. The restart enters the exit tile by the route that
comes in by the exit's door side; when the exit tile has no such route it takes the first route by
side order north, east, south, west (a call: an exit tile has one connection, a start-role tile
begins its line inside it). Zone tiles are never passages: what lies in the zone is not on the route.

``route(doc)`` returns ``{"end", "passages"}``; ``end`` is ``goal``, ``zone``, ``left``, ``loop`` or
``none`` (no start tile on the line). The document stores it as ``route``; ``static/js/
rescue_editor_route.js`` is the twin the live editor runs.

Scoring (rules 5.6 rule 4: a hazard scores once per intended direction): :func:`directions` numbers
the distinct directions of a tile; :func:`scoring` lists what each passage newly scores.
"""

from __future__ import annotations

from rescue.elements.schema import FLOOR_CHANGE, START, effect
from rescue.maps import floors, line_zone
from rescue.maps.tile_library import connections

SIDES = ("north", "east", "south", "west")
STEP = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
#: The item name a reached checkpoint has in :func:`rescue.maps.model.line_path`.
CHECKPOINT = "checkpoint"
#: Line Entry counts one ramp per run of ramp tiles: the input its ramp type links to.
RAMP_INPUT = "in_ramp"
#: The picture of the committee's finish tile; a design may also say ``"goal": true`` or have role end.
GOAL_IMAGES = frozenset({"exit.png"})
#: Where the line of a start tile begins: inside the tile, not at an edge.
_BEGIN = {"side": None, "at": 0}


def opposite(side: str) -> str:
    return SIDES[(SIDES.index(side) + 2) % 4]


def turn(side: str, quarters: int) -> str:
    """``side`` turned clockwise by ``quarters`` quarter turns (negative: anticlockwise)."""
    return SIDES[(SIDES.index(side) + quarters) % 4]


def is_goal(design: dict) -> bool:
    return bool(
        design.get("goal") or design.get("role") == "end" or design.get("image") in GOAL_IMAGES
    )


def connection_design(design: dict) -> dict:
    """``design`` (a map document's, whose ``paths`` use the document's sides) as
    :mod:`rescue.maps.tile_library.connections` reads it (picture paths in the editor's words)."""
    return {
        "kind": design.get("kind") or ("drawing" if design.get("shapes") else "picture"),
        "role": design.get("role", "normal"),
        "shapes": design.get("shapes") or [],
        "paths": {
            connections.LEGACY[a]: connections.LEGACY[b]
            for a, b in (design.get("paths") or {}).items()
        },
    }


def _same(a: dict, b: dict) -> bool:
    return a["side"] == b["side"] and abs(a["at"] - b["at"]) <= connections.MATCH_MM


def _across(point: dict) -> dict:
    """The point on the next tile where a line leaving by ``point`` arrives."""
    return {"side": opposite(point["side"]), "at": point["at"]}


def _key(point: dict | None):
    return None if point is None else (point["side"], round(point["at"]))


class Course:
    """The tiles of one map by place, with what the walk asks of them."""

    def __init__(self, doc: dict, designs: dict | None):
        self.designs = doc["tile_set"]["designs"] if designs is None else designs
        self.tiles = {(t["x"], t["y"], t["z"]): t for t in doc["tiles"]}
        self.floors = floors.floor_links(doc)
        types = {t["id"]: t for t in doc["types"]}
        self.placed: dict[tuple, dict[str, int]] = {}
        self.ends: dict[tuple, bool] = {}
        self.types = types
        self.zone_tiles = line_zone.tiles(doc)
        for e in doc["elements"]:
            place, element_type = tuple(e["tile"]), types[e["type"]]
            if effect(element_type, "ends_stretch"):
                self.ends[place] = True
            elif e["type"] not in (FLOOR_CHANGE, START) and (
                element_type["link"] or not line_zone.is_mark(element_type)
            ):
                counts = self.placed.setdefault(place, {})
                count = e["attrs"].get("count", 1)
                count = count if isinstance(count, int) and not isinstance(count, bool) else 1
                counts[e["type"]] = counts.get(e["type"], 0) + max(count, 1)
        self._routes: dict[tuple, list[dict]] = {}
        self._edges: dict[tuple, list[dict]] = {}

    def design(self, tile: dict) -> dict:
        return self.designs[tile["design"]]

    def zone(self, place) -> bool:
        return place in self.zone_tiles

    def routes(self, tile: dict) -> list[dict]:
        """``[{"enter": point, "exit": point}]`` of the tile as placed (turned and mirrored)."""
        k = (tile["design"], tile["rotation"], tile["mirror"])
        if k not in self._routes:
            read = connection_design(self.design(tile))
            self._routes[k] = connections.turned_routes(read, tile["rotation"], tile["mirror"])
        return self._routes[k]

    def edge_points(self, tile: dict) -> list[dict]:
        """The edge points of the tile as placed."""
        k = (tile["design"], tile["rotation"], tile["mirror"])
        if k not in self._edges:
            read = connection_design(self.design(tile))
            self._edges[k] = connections.turned(read, tile["rotation"], tile["mirror"])
        return self._edges[k]

    def leave(self, tile: dict, enter: dict) -> dict | None:
        """The point a robot that came in at ``enter`` goes out by (None: the line does not join it;
        ``_BEGIN``: the line of a start tile, which begins inside it)."""
        if enter is _BEGIN:
            points = self.edge_points(tile)
            return points[0] if len(points) == 1 else None
        return next((r["exit"] for r in self.routes(tile) if _same(r["enter"], enter)), None)

    def beyond(self, tile: dict, side: str) -> tuple[int, int, int]:
        dx, dy = STEP[side]
        place = (tile["x"], tile["y"], tile["z"])
        return tile["x"] + dx, tile["y"] + dy, self.floors.get(place, tile["z"])

    def accepts(self, place, enter: dict) -> bool:
        """Whether the tile at ``place`` takes the line in at ``enter`` (a zone cell takes it from any
        side: the line ends there)."""
        if place in self.zone_tiles:
            return True
        tile = self.tiles.get(place)
        if tile is None:
            return False
        design = self.design(tile)
        if design.get("role") == "end":  # the one connection of an end tile must meet the line
            return any(_same(p, enter) for p in self.edge_points(tile))
        if is_goal(design):  # a finish picture of the committee takes the line from any side
            return True
        return self.leave(tile, enter) is not None

    def start_entry(self, tile: dict) -> dict | None:
        """Where the robot starts out: a start tile begins its line inside it; any other tile is
        entered by the last route whose exit leads on to a tile (a lone tile: its first route)."""
        if self.design(tile).get("role") == "start":
            return _BEGIN if self.leave(tile, _BEGIN) else None
        found = None
        for r in self.routes(tile):
            if self.accepts(self.beyond(tile, r["exit"]["side"]), _across(r["exit"])):
                found = r["enter"]
        if found is None and self.routes(tile):
            found = self.routes(tile)[0]["enter"]
        return found

    def restart_entry(self, tile: dict, door: str) -> dict | None:
        """Where the line begins again on the exit tile: a start-role tile begins inside itself; any
        other is entered by the route that comes in by the exit's ``door`` side, else by the first
        route in side order north, east, south, west."""
        if self.design(tile).get("role") == "start":
            return _BEGIN if self.leave(tile, _BEGIN) else None
        routes = sorted(self.routes(tile), key=lambda r: SIDES.index(r["enter"]["side"]))
        found = next(
            (r for r in routes if r["enter"]["side"] == door), routes[0] if routes else None
        )
        return found["enter"] if found else None

    def neighbours(self, place) -> list[tuple]:
        """The tiles whose edge points meet this tile's (same point on the touching edge)."""
        tile = self.tiles[place]
        found = []
        for p in self.edge_points(tile):
            other = self.beyond(tile, p["side"])
            neighbour = self.tiles.get(other)
            if neighbour is not None and any(
                _same(q, _across(p)) for q in self.edge_points(neighbour)
            ):
                found.append(other)
        return found

    def items(self, tile: dict) -> list[dict]:
        """What a passage over ``tile`` can score: its placed elements and the links of its design."""
        place = (tile["x"], tile["y"], tile["z"])
        out = [
            {"type": t, "input": ((self.types[t].get("link") or {}).get("input")), "count": c}
            for t, c in sorted(self.placed.get(place, {}).items())
            if c > 0
        ]
        out += [
            {"type": None, "input": link["input"], "count": link["count"]}
            for link in sorted(self.design(tile).get("links") or [], key=lambda link: link["input"])
        ]
        return out

    def passage(self, n: int, tile: dict, enter: dict, out: dict | None) -> dict:
        place = (tile["x"], tile["y"], tile["z"])
        return {
            "n": n,
            "tile": list(place),
            "enter": enter["side"],
            "exit": out["side"] if out else None,
            "elements": self.items(tile),
            "checkpoint": False,
            "zone": False,
        }


def route(doc: dict, designs: dict | None = None) -> dict:
    """The route of a Line map document: ``{"end", "passages"}`` (see the module docstring).
    ``designs``: the tile designs by id when not the map's own (``doc["tile_set"]["designs"]``)."""
    course = Course(doc, designs)
    passages: list[dict] = []
    start = doc.get("start")
    tile = course.tiles.get((start["x"], start["y"], start["z"])) if start else None
    enter = course.start_entry(tile) if tile else None
    exits = line_zone.marks(doc, line_zone.EXIT) if course.zone_tiles else []
    restart = course.tiles.get(tuple(exits[0]["tile"])) if exits else None
    reached, seen, restarted, end = set(), set(), False, "none"
    while tile is not None and enter is not None:
        place = (tile["x"], tile["y"], tile["z"])
        if (place, _key(enter), restarted) in seen:
            end = "loop"
            break
        seen.add((place, _key(enter), restarted))
        out = course.leave(tile, enter)
        passage = course.passage(len(passages), tile, enter, out)
        passage["checkpoint"] = course.ends.get(place, False) and place not in reached
        reached.add(place)
        passages.append(passage)
        if is_goal(course.design(tile)):
            end = "goal"
            break
        beyond = course.beyond(tile, out["side"]) if out else None
        if out is None:
            end = "left"
            break
        if course.zone(beyond):
            passage["zone"] = True
            again = restart is not None and not restarted
            enter = course.restart_entry(restart, exits[0]["wall"]) if again else None
            end = "zone"
            tile, restarted = restart, True
            continue
        if beyond not in course.tiles or not course.accepts(beyond, _across(out)):
            end = "left"
            break
        tile, enter = course.tiles[beyond], _across(out)
    return {"end": end, "passages": passages}


def path_summary(passages: list[dict]) -> dict:
    """The document's ``path``: how many passages the route has and how many checkpoints it has
    reached when it enters the evacuation zone (the stretch whose lack of progress the zone counts)."""
    reached = 0
    for p in passages:
        reached += p["checkpoint"]
        if p["zone"]:
            break
    return {"count": len(passages), "evacuation_lop_index": reached}


def directions(passages: list[dict]) -> list[int]:
    """The direction number of each passage: the n-th distinct (enter, exit) the route has driven
    over its tile, counting from 0. A repeat of a direction has the same number."""
    seen: dict[tuple, dict[tuple, int]] = {}
    out = []
    for p in passages:
        known = seen.setdefault(tuple(p["tile"]), {})
        out.append(known.setdefault((p["enter"], p["exit"]), len(known)))
    return out


def scoring(passages: list[dict], *, entry: bool = False) -> list[dict]:
    """What each passage newly scores: the passages (same order, repeats included) with
    ``direction`` (see :func:`directions`) and ``elements`` cut to those not yet scored in that
    direction of that tile. ``entry`` (Line Entry counts one ramp per run of ramp tiles): a ramp
    tile whose next passage is a ramp tile too does not count (the last tile of the run does)."""
    numbers = directions(passages)
    scored: set[tuple] = set()
    out = []
    for position, (p, direction) in enumerate(zip(passages, numbers, strict=True)):
        later = passages[position + 1] if position + 1 < len(passages) else None
        runs_on = entry and later is not None and _has_ramp(later)
        fresh = []
        for element in p["elements"]:
            key = (*p["tile"], p["enter"], p["exit"], element["type"], element["input"])
            if key in scored or (runs_on and element["input"] == RAMP_INPUT):
                continue
            scored.add(key)
            fresh.append(element)
        out.append({**p, "direction": direction, "elements": fresh})
    return out


def _has_ramp(passage: dict) -> bool:
    return any(e["input"] == RAMP_INPUT for e in passage["elements"])
