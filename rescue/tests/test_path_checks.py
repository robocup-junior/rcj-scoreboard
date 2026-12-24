"""Is the path possible? The route checks of the Line builder and the reachability checks of the Maze
builder (:mod:`rescue.maps.path_checks`): each problem once, with the tiles it names."""

import json

import pytest

from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format
from rescue.maps import line_route, line_zone
from rescue.maps.path_checks import line_path_problems, maze_path_problems
from rescue.rules import library
from rescue.rules.layout.check import MUST, NOTE, TODO
from rescue.rules.models import RescueRuleSet
from rescue.tests.line_map_helpers import ZONE_MARKS, ZONE_ROWS, ZONE_WALLS, design, line_doc

ENTRANCE = {(1, 0): {"zone_entrance": "south"}}
SMALL_WALLS = [(1, 1, "west"), (1, 2, "west"), (2, 1, "north")]

ZONED = {"rows": ZONE_ROWS, "elements": ZONE_MARKS, "walls": ZONE_WALLS}


def zoned(**changes):
    """The map with the zone of the helpers, ``changes`` overriding rows, elements or walls."""
    use = {**ZONED, **changes}
    return line_doc(use["rows"], use["elements"], walls=use["walls"])


def codes(problems):
    return {p.code: p for p in problems}


@pytest.mark.sweep
def test_a_course_to_the_end_tile_and_a_closed_zone_with_both_doors_have_no_problems():
    assert line_path_problems(line_doc(["h* h goal"])) == []
    doc = zoned()
    assert line_path_problems(doc) == []
    # both markers sit on the tile before their gap: the line goes in at one and on from the other
    assert line_route.route(doc)["end"] == "goal"
    assert line_zone.tiles(doc) == {(1, 1, 0), (2, 1, 0), (3, 1, 0)}


def test_a_request_works_the_zone_out_once_however_many_checks_ask(monkeypatch):
    calls = []
    flood = line_zone._flood
    monkeypatch.setattr(line_zone, "_flood", lambda doc: calls.append(1) or flood(doc))
    doc = zoned()  # building it already walked the route once
    calls.clear()
    with line_zone.remembered():
        first = line_zone.tiles(doc)
        assert line_path_problems(doc) == [] and line_zone.tiles(doc) == first
    assert len(calls) == 1
    line_zone.tiles(doc)
    line_zone.tiles(doc)
    assert len(calls) == 3  # outside a request nothing is kept


@pytest.mark.sweep
def test_a_map_with_no_start_tile_is_left_to_the_checks_card():
    assert line_path_problems(line_doc(["h h goal"])) == []


NO_EXIT_TILE = [ZONE_ROWS[0], ". . . . . goal", ZONE_ROWS[2]]


@pytest.mark.parametrize(
    ("doc", "expected"),
    [
        # the line is left at a tile that leads nowhere
        (line_doc(["h* h"]), {"route-left", "route-no-end"}),
        # four corners: the route drives round for ever
        (line_doc(["es* ws", "en wn"]), {"route-loop", "route-no-end"}),
        # a dead end whose turn-round only leads back along the way it came
        (line_doc(["h* h dead_w"]), {"route-left", "route-no-end", "dead-end-no-way-out"}),
        # the start tile's line leads to no tile
        (line_doc(["h*"]), {"route-left", "route-no-end"}),
        # a tile of the course nothing joins
        (zoned(rows=[*ZONE_ROWS, "h . h . . ."]), {"tile-off-route"}),
        # an entrance only ends the route there (no end tile needed), but standard rules want an exit
        (line_doc(["h* ws .", ". . .", ". . ."], ENTRANCE, walls=SMALL_WALLS), {"zone-no-exit"}),
        # the entrance is never reached
        (
            zoned(rows=["h* h . . . .", *ZONE_ROWS[1:]]),
            {"route-left", "route-no-zone", "tile-off-route"},
        ),
        # the line enters the zone, but no tile begins it again on the exit
        (zoned(rows=NO_EXIT_TILE), {"route-no-exit", "tile-off-route"}),
        # an exit with no entrance, two of either
        (
            line_doc(["h* h goal", ". . ."], {(1, 1): {"zone_exit": "north"}}),
            {"zone-exit-no-entrance"},
        ),
        (
            zoned(elements={**ZONE_MARKS, (3, 0): {"zone_entrance": "south"}}),
            {"zone-two-entrances"},
        ),
        (
            zoned(elements={**ZONE_MARKS, (5, 1): {"zone_exit": "east"}}),
            {"zone-two-exits"},
        ),
        # a gap in the zone's walls: the zone is not closed (the line comes from inside it)
        (zoned(walls=ZONE_WALLS[1:]), {"zone-not-closed", "route-no-end"}),
        # an entrance and no wall anywhere is only a Note
        (zoned(walls=[]), {"zone-no-walls", "route-no-end"}),
        # walls and no entrance: they enclose nothing
        (line_doc(["h* h goal", ". . .", ". . ."], walls=SMALL_WALLS), {"walls-outside-zone"}),
    ],
)
def test_each_route_and_zone_problem_is_found(doc, expected):
    assert set(codes(line_path_problems(doc))) == expected


def test_an_entry_map_ends_at_the_zone_so_an_exit_after_it_is_a_must_fix():
    """D104: Entry needs no exit and no end tile; the exit and what follows it are named."""
    entry = line_doc(ZONE_ROWS, ZONE_MARKS, walls=ZONE_WALLS, league_type="entry")
    found = codes(line_path_problems(entry))
    assert set(found) == {"zone-exit-entry", "tile-off-route"}
    assert found["zone-exit-entry"].level == MUST and found["zone-exit-entry"].tiles == ("4,1,0",)
    no_exit = {(1, 0): ZONE_MARKS[(1, 0)]}
    rows = [ZONE_ROWS[0], ". . . . . .", ZONE_ROWS[2]]
    walls = [*ZONE_WALLS, (4, 1, "west")]  # no exit door: a wall closes the zone there
    assert line_path_problems(line_doc(rows, no_exit, walls=walls, league_type="entry")) == []


@pytest.mark.sweep
def test_an_entry_zone_has_one_gap_and_needs_no_exit():
    """D104: the entrance is the only gap; the line ends at the zone."""
    entry = line_doc(
        ["h* ws .", ". . .", ". . ."], ENTRANCE, walls=SMALL_WALLS, league_type="entry"
    )
    assert line_path_problems(entry) == []
    assert entry["route"]["end"] == "zone"


@pytest.mark.sweep
def test_an_entry_zone_with_a_second_gap_is_not_closed_and_an_exit_is_refused():
    gap = [w for w in SMALL_WALLS if w != (1, 2, "west")]
    rows = ["h* ws .", ". . .", ". . ."]
    open_wall = line_doc(rows, ENTRANCE, walls=gap, league_type="entry")
    assert "zone-not-closed" in codes(line_path_problems(open_wall))
    with_exit = line_doc(
        rows, {**ENTRANCE, (0, 2): {"zone_exit": "east"}}, walls=gap, league_type="entry"
    )
    assert "zone-exit-entry" in codes(line_path_problems(with_exit))


def test_an_entrance_placed_inside_the_zone_floods_the_course_and_is_not_closed():
    """The old model: the entrance on the first zone cell, its door facing out."""
    inside = {**ZONE_MARKS}
    del inside[(1, 0)]
    inside[(1, 1)] = {"zone_entrance": "north"}
    found = codes(line_path_problems(line_doc(ZONE_ROWS, inside, walls=ZONE_WALLS)))
    assert found["zone-not-closed"].level == MUST


@pytest.mark.sweep
def test_an_exit_whose_edge_does_not_face_the_zone_is_a_must_fix():
    marks = {**ZONE_MARKS, (4, 1): {"zone_exit": "east"}}
    walls = [*ZONE_WALLS, (4, 1, "west")]  # the zone is closed: the exit faces away from it
    found = codes(line_path_problems(line_doc(ZONE_ROWS, marks, walls=walls)))
    assert found["zone-exit-away"].level == MUST


@pytest.mark.sweep
def test_a_zone_beside_the_course_in_a_taller_map_is_closed_with_both_gaps():
    """The reported map: the zone is x 3-5, y 0-1, entered from (3, 2), left at (2, 0)."""
    rows = [". . es . . .", ". . goal . . .", ". . . v . .", ". . . v . .", "h* h h wn . ."]
    rows += [". . . . . ."] * 2
    marks = {(3, 2): {"zone_entrance": "north"}, (2, 0): {"zone_exit": "east"}}
    walls = [(3, 1, "west"), (4, 2, "north"), (5, 2, "north")]
    doc = line_doc(rows, marks, walls=walls)
    assert doc["start"] == {"x": 0, "y": 4, "z": 0}
    assert line_zone.tiles(doc) == {(x, y, 0) for x in (3, 4, 5) for y in (0, 1)}
    found = codes(line_path_problems(doc))
    assert not {"zone-not-closed", "zone-no-exit", "zone-exit-away"} & set(found)
    assert line_route.route(doc)["end"] == "goal"


@pytest.mark.sweep
def test_only_a_wall_that_borders_no_zone_cell_is_named_as_enclosing_nothing():
    stray = (1, 2, "west")  # in the row below the zone
    found = codes(line_path_problems(zoned(walls=[*ZONE_WALLS, stray])))
    assert set(found) == {"walls-outside-zone"}
    assert found["walls-outside-zone"].level == NOTE
    assert found["walls-outside-zone"].tiles == ("1,2,0",)


def test_a_problem_names_the_tiles_to_highlight():
    found = codes(line_path_problems(line_doc(["h* h dead_w"])))
    assert found["dead-end-no-way-out"].tiles == ("2,0,0",)
    assert found["dead-end-no-way-out"].tile == "2,0,0"
    assert found["route-left"].tiles == ("0,0,0",)
    assert found["route-left"].level == MUST
    stray = codes(line_path_problems(zoned(rows=[*ZONE_ROWS, "h . h . . ."])))["tile-off-route"]
    assert stray.level == TODO
    assert stray.tiles == ("0,3,0", "2,3,0")
    assert "(1, 4), (3, 4)" in stray.message


@pytest.mark.sweep
def test_a_dead_end_with_a_way_on_is_not_a_problem():
    # the junction sends the robot up the stub to the dead end and, coming back, on to the goal
    rows = [". dead_s .", "h* jt goal"]
    doc = line_doc(rows, extra_designs={"jt": design({"west": "north", "north": "east"})})
    assert "dead-end-no-way-out" not in codes(line_path_problems(doc))
    assert doc["route"]["end"] == "goal"


@pytest.mark.sweep
def test_a_loop_driven_back_round_after_a_dead_end_is_a_way_out():
    # out round the loop to the dead end, back round the other way, on south from the T
    rows = [". es ws", "h* x dead_n", ". goal ."]
    x = design({"west": "north", "north": "south"})
    doc = line_doc(
        rows, extra_designs={"x": x, "dead_n": design({"north": "north"}, also=("east", "south"))}
    )
    assert doc["route"]["end"] == "goal"
    assert line_path_problems(doc) == []
    # when the T sends the robot back west instead, the way back round only retraces the start
    back = design({"west": "north", "north": "west"})
    doc = line_doc(
        rows[:2],
        extra_designs={"x": back, "dead_n": design({"north": "north"}, also=("east", "south"))},
    )
    assert set(codes(line_path_problems(doc))) == {
        "route-left",
        "route-no-end",
        "dead-end-no-way-out",
    }


# --- Maze -----------------------------------------------------------------------------------

MAZE = next(
    e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    if e["name"] == "Rescue Maze 2027"
)


def maze_doc(*, width=3, length=1, floors=1, walls=(), elements=(), stairs=(), start=(0, 0, 0)):
    """``elements``: ``(type id, tile, wall or None)``; ``stairs``: ``((x, y, z), floor)`` floor changes;
    ``start``: the tile of the Start element (None: no start)."""
    elements = [("start", start, None), *elements] if start else elements
    return map_format.read(
        {
            "format": map_format.FORMAT,
            "version": map_format.VERSION,
            "league": "maze",
            "size": {"width": width, "length": length, "floors": floors},
            "types": list(seed_types("maze").values()),
            "walls": [{"x": x, "y": y, "z": z, "side": s} for x, y, z, s in walls],
            "elements": [
                {
                    "id": f"{t}@{x},{y},{z}#{wall or 0}",
                    "type": t,
                    "tile": [x, y, z],
                    "attrs": {},
                    **({"wall": wall} if wall else {}),
                }
                for t, (x, y, z), wall in elements
            ]
            + [
                {
                    "id": f"floor_change@{x},{y},{z}#0",
                    "type": "floor_change",
                    "tile": [x, y, z],
                    "attrs": {"to": to},
                }
                for (x, y, z), to in stairs
            ],
        }
    )


@pytest.mark.sweep
def test_an_open_maze_has_no_path_problems():
    doc = maze_doc(elements=[("checkpoint", (2, 0, 0), None), ("phi", (1, 0, 0), "north")])
    assert maze_path_problems(doc) == []


@pytest.mark.sweep
def test_a_checkpoint_and_a_victim_behind_a_wall_cannot_be_reached():
    doc = maze_doc(
        walls=[(1, 0, 0, "west")],
        elements=[("checkpoint", (2, 0, 0), None), ("phi", (1, 0, 0), "north")],
    )
    found = codes(maze_path_problems(doc))
    assert set(found) == {"no-way-to-checkpoint", "no-way-to-victim"}
    assert found["no-way-to-checkpoint"].level == MUST
    assert found["no-way-to-checkpoint"].tiles == ("2,0,0",)
    assert found["no-way-to-victim"].tiles == ("1,0,0",)
    assert "(3, 1)" in found["no-way-to-checkpoint"].message


# the stair up from floor 1 goes on to floor 2 and does not lead back down: nothing leads down to 0
ONE_WAY = {"width": 2, "floors": 3, "stairs": [((1, 0, 0), 1), ((1, 0, 1), 2)]}


def test_no_way_back_to_the_start_is_a_to_do_unless_the_rules_pay_an_exit_bonus():
    doc = maze_doc(**ONE_WAY)
    found = codes(maze_path_problems(doc))
    assert set(found) == {"no-way-back"}
    assert found["no-way-back"].level == TODO
    assert found["no-way-back"].tile == "0,0,2"  # the farthest tile it can reach
    assert set(found["no-way-back"].tiles) == {"0,0,1", "1,0,1", "0,0,2", "1,0,2"}
    rules = RescueRuleSet(definition=MAZE, layout={})
    with_bonus = maze_path_problems(doc, rules.effective_layout(), graph=MAZE)
    assert codes(with_bonus)["no-way-back"].level == MUST
    assert "exit bonus" in codes(with_bonus)["no-way-back"].message


@pytest.mark.sweep
def test_a_floor_change_leads_both_ways_so_the_way_back_exists():
    assert maze_path_problems(maze_doc(width=2, floors=2, stairs=[((1, 0, 0), 1)])) == []


def test_a_hole_is_no_way_through():
    doc = maze_doc(elements=[("checkpoint", (2, 0, 0), None)])
    doc["holes"] = [[1, 0]]
    assert set(codes(maze_path_problems(doc))) == {"no-way-to-checkpoint"}


@pytest.mark.sweep
def test_a_map_with_no_start_tile_has_no_path_problems():
    assert maze_path_problems(maze_doc(start=None)) == []
