"""The route of a Line map (:mod:`rescue.maps.line_route`): the passages along the line, where the
walk ends, and what the judge's rows make of repeated passages (once per intended direction, rules
5.6 rule 4). The evacuation zone is its walls plus an entrance and an exit (D80, :mod:`rescue.maps.line_zone`). The
browser twin is checked on the same ``fixtures/line_route.json`` and ``line_zone.json``."""

import json
from pathlib import Path

import pytest

from rescue.judge.rows import Placed, line_stretches
from rescue.judge.values import build_values
from rescue.maps import line_route, line_zone, model
from rescue.rules import library
from rescue.rules.graph.evaluate import evaluate
from rescue.rules.models import RescueRuleSet
from rescue.tests.line_map_helpers import ZONE_ROWS, ZONE_WALLS, line_doc, route_of

FIXTURES = json.loads((Path(__file__).parent / "fixtures/line_route.json").read_text("utf-8"))
LINE = next(
    e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    if e["name"] == "Rescue Line 2026"
)
LAYOUT = RescueRuleSet(definition=LINE, layout={}).effective_layout()


def end(doc):
    return doc["route"]["end"]


# --- the walk -------------------------------------------------------------------------------


def test_a_straight_course_ends_at_the_goal_tile():
    doc = line_doc(["h* h goal"])
    assert route_of(doc) == [(0, 0, "west", "east"), (1, 0, "west", "east"), (2, 0, "west", "east")]
    assert end(doc) == "goal"


def test_a_curve_turns_the_direction_with_it():
    doc = line_doc(["h* ws .", ". goal ."])
    assert route_of(doc)[1] == (1, 0, "west", "south")
    assert route_of(doc)[2][:3] == (1, 1, "north")
    assert end(doc) == "goal"


def test_a_tile_turns_with_its_rotation():
    doc = line_doc(["h* h goal"])
    doc["tiles"][1]["rotation"] = 90  # now joins north and south: the line is left
    assert line_route.route(doc)["end"] == "left"
    doc["tiles"][1]["rotation"] = 180  # a straight tile turned half round still joins west-east
    assert line_route.route(doc)["end"] == "goal"


def test_the_start_side_is_the_one_whose_line_leads_on_to_a_tile():
    doc = line_doc([". goal h*"])  # the start tile's only neighbour is to the west
    assert route_of(doc)[0] == (2, 0, "east", "west")


def test_an_intersection_gives_one_exit_per_entry_side():
    """Without a marker the robot goes straight on; a marker baked into the design turns it."""
    straight = line_doc([". goal .", "h* cross h"])
    assert route_of(straight)[1] == (1, 1, "west", "east")
    marked = line_doc(
        [". goal .", "h* cross h"],
        extra_designs={"cross": {"paths": {"west": "north", "north": "south"}}},
    )
    assert route_of(marked)[1] == (1, 1, "west", "north")
    assert end(marked) == "goal"


def test_two_markers_turn_the_robot_round_at_a_dead_end_and_the_stretch_is_listed_again():
    doc = line_doc(["h* h dead_w"])
    assert route_of(doc) == [
        (0, 0, "west", "east"),
        (1, 0, "west", "east"),
        (2, 0, "west", "west"),  # turned round
        (1, 0, "east", "west"),  # the same tiles again, reversed
        (0, 0, "east", "west"),
    ]
    assert end(doc) == "left"  # the line behind the start tile leads nowhere


def test_the_walk_stops_when_it_would_repeat_a_passage():
    # a ring of four corners: the line never ends
    doc = line_doc(["es* ws", "en wn"])
    walk = line_route.route(doc)
    assert walk["end"] == "loop"
    assert len(walk["passages"]) == 4


# The zone is walls plus an entrance tile and an exit tile (D80, D89). A small one: cells (1, 1), (2, 1),
# (1, 2), (2, 2) of a 3 x 3 map, the entrance tile on (1, 1) with its door on the north edge, where
# the line from (1, 0) comes in.
SMALL_WALLS = [(1, 1, "west"), (1, 2, "west"), (2, 1, "north")]
SMALL_ZONE = ["h* ws .", ". in_n .", ". . ."]


def test_a_map_with_walls_but_no_entrance_has_no_zone():
    doc = line_doc(["h* ws .", ". goal .", ". . ."], walls=SMALL_WALLS)
    assert end(doc) == "goal"
    assert not any(p["zone"] for p in doc["route"]["passages"])
    assert line_zone.tiles(doc) == frozenset()


def test_with_an_entrance_only_the_line_ends_at_the_entrance():
    doc = line_doc(SMALL_ZONE, walls=SMALL_WALLS)
    assert end(doc) == "zone"
    assert [p["zone"] for p in doc["route"]["passages"]] == [False, True]
    assert line_zone.tiles(doc) == {(1, 1, 0), (2, 1, 0), (1, 2, 0), (2, 2, 0)}


def test_with_an_exit_the_line_begins_again_on_the_exit_tile():
    doc = line_doc(ZONE_ROWS, walls=ZONE_WALLS)
    assert end(doc) == "goal"
    assert [p["zone"] for p in doc["route"]["passages"]] == [False, True, False, False]
    # the line begins inside the exit tile, like a start tile, and goes on by its one connection
    assert route_of(doc)[2] == (4, 1, None, "east")
    # the exit tile is outside the zone: the flood stops at it
    assert line_zone.tiles(doc) == {(1, 1, 0), (2, 1, 0), (3, 1, 0)}


def test_the_exit_tile_decides_where_the_line_goes_on():
    """The same zone with the exit tile's connection turned: the line goes on south, not east."""
    doc = line_doc([ZONE_ROWS[0], ". in_n . . out_s .", ". . . . goal ."], walls=ZONE_WALLS)
    assert route_of(doc)[2] == (4, 1, None, "south")
    assert end(doc) == "goal"


def test_an_exit_without_an_entrance_is_no_zone():
    doc = line_doc(["h* h goal", ". out_n ."])
    assert end(doc) == "goal"
    assert line_zone.tiles(doc) == frozenset()


def test_the_door_of_the_entrance_tile_is_where_the_zone_stops():
    """The door is the entrance tile's connection. With the door on the east edge the north edge is
    open: the flood leaks into the tile the line comes from, so the zone is not closed."""
    doc = line_doc(["h* ws .", ". in_e .", ". . ."], walls=SMALL_WALLS)
    assert (1, 0, 0) in line_zone.tiles(doc)
    assert (1, 0, 0) in line_zone.leaks(doc, line_zone.tiles(doc), [(1, 0, 0)])


def test_the_entrance_tile_takes_the_line_in_only_at_its_connection():
    """A route that reaches the entrance on a side that is not its connection is left there."""
    doc = line_doc(["h* h in_n"], walls=[(2, 0, "west")])  # the line comes in by the west edge
    assert line_zone.tiles(doc) == {(2, 0, 0)}
    assert line_route.route(doc)["end"] == "left"
    assert not any(p["zone"] for p in doc["route"]["passages"])


def test_the_door_turns_and_mirrors_with_the_placed_tile():
    doc = line_doc(["h* ws .", ". in_n .", ". . ."], walls=SMALL_WALLS)
    entrance = next(t for t in doc["tiles"] if (t["x"], t["y"]) == (1, 1))
    entrance["rotation"] = 90
    assert line_zone.marks(doc, line_zone.ENTRANCE)[0]["wall"] == "east"
    entrance["mirror"] = True  # a mirror turns east and west, not north: the door stays east
    assert line_zone.marks(doc, line_zone.ENTRANCE)[0]["wall"] == "east"
    entrance["rotation"] = 0  # mirrored and not turned: a north door stays north
    assert line_zone.marks(doc, line_zone.ENTRANCE)[0]["wall"] == "north"


def test_a_checkpoint_ends_a_stretch_once_however_often_the_route_passes_it():
    doc = line_doc(["h* h dead_w"], {(1, 0): {"checkpoint": True}})
    marks = [p["checkpoint"] for p in doc["route"]["passages"]]
    assert marks == [False, True, False, False, False]
    assert [r["tiles"] for r in line_stretches(doc)] == [1, 3]


# --- once per intended direction (rules 5.6 rule 4) -----------------------------------------

OBSTACLE = {(1, 0): {"obstacle": 1}}


def obstacle_rows(doc):
    """The obstacle rows of ``doc`` (``Placed`` is what the judge screen builds its rows with)."""
    return Placed("line", doc, LAYOUT["inputs"]).of_input("in_obstacle")


def tick_all(doc):
    """The values a judge ticking every obstacle row enters, and the score the bundled Line graph
    gives them."""
    inputs = {"in_obstacle": {row["id"]: True for row in obstacle_rows(doc)}}
    values = build_values(LAYOUT, LINE, doc, inputs)
    return values, evaluate(LINE, values).score


def test_a_dead_end_out_and_back_scores_a_hazard_twice():
    """The obstacle is driven over west to east, then back east to west: two directions, two rows."""
    on_the_line = line_doc(["h* h dead_w"], OBSTACLE)
    values, with_it = tick_all(on_the_line)
    _, without = tick_all(line_doc(["h* h dead_w"]))
    assert values["in_obstacle"] == [{"done": True}, {"done": True}]
    assert [r["id"] for r in obstacle_rows(on_the_line)] == ["obstacle@1,0,0#0", "obstacle@1,0,0#1"]
    assert with_it - without == 2 * 20


def test_a_repeat_in_the_same_direction_scores_once():
    """After the evacuation zone the line runs over the same tile the same way again."""
    # out east over the obstacle and into the zone (the entrance tile below the last tile), then the
    # exit tile below the junction begins the line again: up onto the junction, east over the obstacle
    rows = ["h* ws_e h ws", ". out_n . in_n"]
    walls = [(2, 1, "north")]
    obstacle = {(2, 0): {"obstacle": 1}}
    doc = line_doc(rows, obstacle, walls=walls)
    assert doc["route"]["end"] == "zone"
    passes = [p for p in doc["route"]["passages"] if p["tile"] == [2, 0, 0]]
    assert len(passes) == 2
    assert (passes[0]["enter"], passes[0]["exit"]) == (passes[1]["enter"], passes[1]["exit"])
    values, with_it = tick_all(doc)
    _, without = tick_all(line_doc(rows, walls=walls))
    assert values["in_obstacle"] == [{"done": True}]
    assert with_it - without == 20


def test_a_tile_crossed_on_two_branches_scores_twice():
    """North to south, then east to west over the same crossing: two directions."""
    rows = [". goal .", "h* cross ws", ". en wn"]
    doc = line_doc(rows, {(1, 1): {"obstacle": 1}})
    crossing = [(p["enter"], p["exit"]) for p in doc["route"]["passages"] if p["tile"] == [1, 1, 0]]
    assert crossing == [("west", "east"), ("south", "north")]
    values, with_it = tick_all(doc)
    _, without = tick_all(line_doc(rows))
    assert values["in_obstacle"] == [{"done": True}, {"done": True}]
    assert with_it - without == 2 * 20


def test_hazards_in_the_evacuation_zone_never_score():
    doc = line_doc(SMALL_ZONE, {(2, 2): {"obstacle": 1}}, walls=SMALL_WALLS)
    assert obstacle_rows(doc) == []


# --- both directions (D93, rules 3.6 rules 3 and 4) ----------------------------------------
#
# The walk is deterministic: a tile gives one exit per entry point, so a route turns round only
# where a design says so (two markers before an intersection) and then drives the stretch behind it
# again the other way. Each of these maps goes back along a stretch it had driven.

#: A T whose marker on the west branch sends the robot north up a stub (the stub's tile is a dead
#: end: the robot turns round at its two markers), and which, entered from the stub, goes on east.
STUB = {
    "t_n": {
        "paths": {"west": "north", "north": "east"},
        "links": [{"input": "in_intersection", "count": 1}],
    },
    "dead_link_s": {
        "paths": {"south": "south"},
        "links": [{"input": "in_intersection", "count": 1}],
    },
}
STUB_ROWS = [". dead_link_s . .", ". v . .", "h* t_n h goal"]

#: A loop out of a T and a dead end half way round it: the robot goes round one way, turns, and
#: comes back round the other way to the T, which it leaves by its third branch.
LOOP = {
    "x": {"paths": {"west": "north", "north": "south"}, "links": STUB["t_n"]["links"]},
    "dead_link_n": {"paths": {"north": "north"}, "links": STUB["t_n"]["links"]},
}
LOOP_ROWS = [". es ws", "h* x dead_link_n", ". goal ."]


def input_rows(doc, input_id):
    return [r["id"] for r in Placed("line", doc, LAYOUT["inputs"]).of_input(input_id)]


def test_a_branch_is_walked_back_along_after_a_dead_end_and_scores_in_the_new_direction():
    doc = line_doc(STUB_ROWS, {(1, 1): {"obstacle": 1}}, extra_designs=STUB)
    assert route_of(doc) == [
        (0, 2, "west", "east"),
        (1, 2, "west", "north"),  # the marker sends the robot up the stub
        (1, 1, "south", "north"),
        (1, 0, "south", "south"),  # turned round at the dead end
        (1, 1, "north", "south"),  # the stub again, the other way
        (1, 2, "north", "east"),  # the T again, entered from the stub: on east
        (2, 2, "west", "east"),
        (3, 2, "west", "east"),
    ]
    assert end(doc) == "goal"
    assert line_route.directions(doc["route"]["passages"]) == [0, 0, 0, 0, 1, 1, 0, 0]
    assert input_rows(doc, "in_obstacle") == ["obstacle@1,1,0#0", "obstacle@1,1,0#1"]
    # the T is two intersections (two ways through it), the dead end one
    assert input_rows(doc, "in_intersection") == [
        "in_intersection@1,2,0#0",
        "in_intersection@1,0,0#0",
        "in_intersection@1,2,0#1",
    ]


def test_a_loop_is_driven_round_again_the_other_way_after_a_dead_end():
    doc = line_doc(LOOP_ROWS, {(1, 0): {"obstacle": 1}}, extra_designs=LOOP)
    assert route_of(doc) == [
        (0, 1, "west", "east"),
        (1, 1, "west", "north"),
        (1, 0, "south", "east"),  # round the loop ...
        (2, 0, "west", "south"),
        (2, 1, "north", "north"),  # ... to the dead end ...
        (2, 0, "south", "west"),  # ... and back round, the corners the other way
        (1, 0, "east", "south"),
        (1, 1, "north", "south"),  # the T again, entered from the loop: straight on
        (1, 2, "north", "south"),
    ]
    assert end(doc) == "goal"
    assert line_route.directions(doc["route"]["passages"]) == [0, 0, 0, 0, 0, 1, 1, 1, 0]
    assert input_rows(doc, "in_obstacle") == ["obstacle@1,0,0#0", "obstacle@1,0,0#1"]


@pytest.mark.parametrize("case", FIXTURES["cases"], ids=lambda c: c["name"])
def test_the_route_is_what_the_fixtures_say(case):
    """The same cases the browser twin must give (tests/browser/test_rescue_editor_parity.py)."""
    assert line_route.route(case["doc"]) == case["route"]


ZONES = json.loads((Path(__file__).parent / "fixtures/line_zone.json").read_text("utf-8"))


@pytest.mark.parametrize("case", ZONES["cases"], ids=lambda c: c["name"])
def test_the_zone_is_the_flood_from_the_entrance_the_fixtures_say(case):
    """The same cases the browser twin must give (tests/browser/test_rescue_editor_parity.py)."""
    assert sorted(f"{x},{y},{z}" for x, y, z in line_zone.tiles(case["doc"])) == case["tiles"]


def test_directions_number_each_distinct_way_over_a_tile():
    doc = line_doc(["h* h dead_w"])
    assert line_route.directions(doc["route"]["passages"]) == [0, 0, 0, 1, 1]
    assert model.line_path(doc)[3]["key"] == "1,0,0"
