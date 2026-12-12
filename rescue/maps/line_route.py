"""The route of a Rescue Line map: the line walked from the start tile, passage by passage.

A **passage** is one drive over one tile: ``{"n", "tile": [x, y, z], "enter", "exit", "elements":
[{"type", "count"}], "checkpoint", "zone"}``. ``enter`` and ``exit`` are the sides of the tile the
robot comes in by and goes out by (a dead end turns round: both are the same side). Repeats appear as
repeats (``n`` keeps counting), so a stretch driven back after a dead end lists its tiles again with
``enter`` and ``exit`` swapped. ``checkpoint`` marks the first passage over a checkpoint tile (the
end of a stretch: a checkpoint is reached once); ``zone`` the passage whose exit leads into the
evacuation zone (the line ends there and begins again at the restart tile, ``start2``).

Where the line goes on is the design's ``paths`` (rotated with the tile): entering from a side gives
one exit, so the green markers of an intersection (two of them: turn round) are already baked into
the design. The walk ends at the goal tile, at the evacuation zone when there is no restart, when the
line is left (the exit leads to no tile, or to a tile whose line does not join that side), or when
it would drive the same passage again for ever.

``route(doc)`` returns ``{"end", "passages"}``; ``end`` is ``goal``, ``zone``, ``left``, ``loop`` or
``none`` (no start tile on the line). The document stores it as ``route``; ``static/js/
rescue_line_route.js`` is the twin the live editor runs, both checked on
``rescue/tests/fixtures/line_route.json``.

Scoring (rules 5.6 rule 4: a hazard scores once per intended direction): :func:`directions` numbers
the distinct directions of a tile; :func:`scoring` lists what each passage newly scores.
"""

from __future__ import annotations

SIDES = ("north", "east", "south", "west")
STEP = {"north": (0, -1), "east": (1, 0), "south": (0, 1), "west": (-1, 0)}
CHECKPOINT = "checkpoint"
RAMP = "ramp"  # Line Entry counts one per run of ramp tiles
#: The picture of the committee's finish tile; a design may also say ``"goal": true``.
GOAL_IMAGES = frozenset({"exit.png"})


def opposite(side: str) -> str:
    return SIDES[(SIDES.index(side) + 2) % 4]


def turn(side: str, quarters: int) -> str:
    """``side`` turned clockwise by ``quarters`` quarter turns (negative: anticlockwise)."""
    return SIDES[(SIDES.index(side) + quarters) % 4]


def is_goal(design: dict) -> bool:
    return bool(design.get("goal") or design.get("image") in GOAL_IMAGES)


class _Course:
    """The tiles of one map by place, with what the walk asks of them."""

    def __init__(self, doc: dict, designs: dict | None):
        self.designs = doc["tile_set"]["designs"] if designs is None else designs
        self.tiles = {(t["x"], t["y"], t["z"]): t for t in doc["tiles"]}
        self.placed: dict[tuple, dict[str, int]] = {}
        for e in doc["elements"]:
            counts = self.placed.setdefault(tuple(e["tile"]), {})
            count = e["attrs"].get("count", 1)
            count = count if isinstance(count, int) and not isinstance(count, bool) else 1
            counts[e["type"]] = counts.get(e["type"], 0) + max(count, 1)

    def design(self, tile: dict) -> dict:
        return self.designs[tile["design"]]

    def zone(self, place) -> bool:
        tile = self.tiles.get(place)
        return bool(tile and self.design(tile).get("zone"))

    def leave(self, tile: dict, enter: str) -> str | None:
        """The side a robot that came in by ``enter`` goes out by (None: the line does not join it)."""
        turns = tile["rotation"] // 90
        out = self.design(tile)["paths"].get(turn(enter, -turns))
        return None if out is None else turn(out, turns)

    def beyond(self, tile: dict, side: str) -> tuple[int, int, int]:
        dx, dy = STEP[side]
        z = tile["z"] + (1 if side == tile["level_up"] else -1 if side == tile["level_down"] else 0)
        return tile["x"] + dx, tile["y"] + dy, z

    def joins(self, place, side: str) -> bool:
        """Whether the tile at ``place`` takes the line in by ``side``."""
        tile = self.tiles.get(place)
        if tile is None:
            return False
        design = self.design(tile)
        return bool(design.get("zone") or is_goal(design) or self.leave(tile, side))

    def start_side(self, tile: dict) -> str | None:
        """The side the robot starts out from: the last side whose line leads on to a tile (the
        side the start tile's line goes out by is the one it was placed facing)."""
        found = None
        for enter in SIDES:
            out = self.leave(tile, enter)
            if out is not None and self.joins(self.beyond(tile, out), opposite(out)):
                found = enter
        if found is None:  # a lone tile: the line begins anywhere it has one
            found = next((s for s in SIDES if self.leave(tile, s) is not None), None)
        return found

    def restart_side(self, tile: dict) -> str | None:
        """The side the line begins again from: the first side of the restart tile that touches the
        evacuation zone and has a line."""
        for enter in SIDES:
            if self.leave(tile, enter) is not None and self.zone(self.beyond(tile, enter)):
                return enter
        return None

    def passage(self, n: int, tile: dict, enter: str, out: str | None) -> dict:
        place = (tile["x"], tile["y"], tile["z"])
        placed = {**self.placed.get(place, {})}
        for type_id, count in self.design(tile)["attrs"].items():
            placed[type_id] = placed.get(type_id, 0) + count
        return {
            "n": n,
            "tile": list(place),
            "enter": enter,
            "exit": out,
            "elements": [
                {"type": t, "count": c}
                for t, c in sorted(placed.items())
                if t != CHECKPOINT and c > 0
            ],
            "checkpoint": False,
            "zone": False,
        }


def route(doc: dict, designs: dict | None = None) -> dict:
    """The route of a Line map document: ``{"end", "passages"}`` (see the module docstring).
    ``designs``: the tile designs by id when not the map's own (``doc["tile_set"]["designs"]``)."""
    course = _Course(doc, designs)
    passages: list[dict] = []
    start = doc.get("start")
    tile = course.tiles.get((start["x"], start["y"], start["z"])) if start else None
    enter = course.start_side(tile) if tile else None
    restart = doc.get("start2")
    restart = course.tiles.get((restart["x"], restart["y"], restart["z"])) if restart else None
    reached, seen, restarted, end = set(), set(), False, "none"
    while tile is not None and enter is not None:
        place = (tile["x"], tile["y"], tile["z"])
        if (place, enter, restarted) in seen:
            end = "loop"
            break
        seen.add((place, enter, restarted))
        out = course.leave(tile, enter)
        passage = course.passage(len(passages), tile, enter, out)
        passage["checkpoint"] = course.placed.get(place, {}).get(CHECKPOINT, 0) > 0 and (
            place not in reached
        )
        reached.add(place)
        passages.append(passage)
        if is_goal(course.design(tile)):
            end = "goal"
            break
        beyond = course.beyond(tile, out) if out else None
        if out is None or beyond not in course.tiles:
            end = "left"
            break
        if course.zone(beyond):
            passage["zone"] = True
            enter = course.restart_side(restart) if restart and not restarted else None
            end = "zone"
            tile, restarted = restart, True
            continue
        if not course.joins(beyond, opposite(out)):
            end = "left"
            break
        tile, enter = course.tiles[beyond], opposite(out)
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
        runs_on = entry and later is not None and _has(later, RAMP)
        fresh = []
        for element in p["elements"]:
            key = (*p["tile"], p["enter"], p["exit"], element["type"])
            if key in scored or (runs_on and element["type"] == RAMP):
                continue
            scored.add(key)
            fresh.append(element)
        out.append({**p, "direction": direction, "elements": fresh})
    return out


def _has(passage: dict, type_id: str) -> bool:
    return any(e["type"] == type_id for e in passage["elements"])
