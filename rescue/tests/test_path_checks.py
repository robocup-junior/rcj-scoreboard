"""Is the path possible? The route checks of the Line builder and the reachability checks of the Maze
builder (:mod:`rescue.maps.path_checks`): each problem once, with the tiles it names."""

import json

import pytest

from rescue.maps import format as map_format
from rescue.maps.path_checks import line_path_problems, maze_path_problems
from rescue.rules import library
from rescue.rules.layout import element_types as et
from rescue.rules.layout.check import MUST, TODO
from rescue.rules.models import RescueRuleSet
from rescue.tests.line_map_helpers import line_doc

GOOD = ["h* ws .", ". zone .", ". en+ goal"]


def codes(problems):
    return {p.code: p for p in problems}


def test_a_course_that_reaches_the_zone_and_the_exit_has_no_problems():
    assert line_path_problems(line_doc(GOOD)) == []


def test_a_map_with_no_start_tile_is_left_to_the_checks_card():
    assert line_path_problems(line_doc(["h h goal"])) == []


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        # the line is left at a tile that leads nowhere
        (["h* h"], {"route-left", "route-no-zone", "route-no-exit"}),
        # four corners: the route drives round for ever
        (["es* ws", "en wn"], {"route-loop", "route-no-zone", "route-no-exit"}),
        # into the zone, but no restart tile touches it
        (
            ["h* ws .", ". zone .", "en+ . goal"],
            {"route-restart", "route-no-exit", "tile-off-route"},
        ),
        # a dead end whose turn-round only leads back along the way it came
        (["h* h dead_w"], {"route-left", "route-no-zone", "route-no-exit", "dead-end-no-way-out"}),
        # a tile of the course nothing joins
        ([*GOOD, "h . ."], {"tile-off-route"}),
        # the start tile's line leads to no tile
        (["h*"], {"route-left", "route-no-zone", "route-no-exit"}),
    ],
)
def test_each_route_problem_is_found(rows, expected):
    assert set(codes(line_path_problems(line_doc(rows)))) == expected


def test_a_problem_names_the_tiles_to_highlight():
    found = codes(line_path_problems(line_doc(["h* h dead_w"])))
    assert found["dead-end-no-way-out"].tiles == ("2,0,0",)
    assert found["dead-end-no-way-out"].tile == "2,0,0"
    assert found["route-left"].tiles == ("0,0,0",)
    assert found["route-left"].level == MUST
    stray = codes(line_path_problems(line_doc([*GOOD, "h . h"])))["tile-off-route"]
    assert stray.level == TODO
    assert stray.tiles == ("0,3,0", "2,3,0")
    assert "(1, 4), (3, 4)" in stray.message


def test_a_dead_end_with_a_way_on_is_not_a_problem():
    # the junction sends the robot up the stub to the dead end and, coming back, on to the goal
    rows = [". dead_s .", "h* jt goal"]
    doc = line_doc(rows, extra_designs={"jt": {"paths": {"west": "north", "north": "east"}}})
    assert "dead-end-no-way-out" not in codes(line_path_problems(doc))
    assert doc["route"]["end"] == "goal"


# --- Maze -----------------------------------------------------------------------------------

MAZE = next(
    e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    if e["name"] == "Rescue Maze 2026/2027"
)
TYPES = et.standard_types("maze")


def maze_doc(*, width=3, length=1, floors=1, walls=(), elements=(), stairs=()):
    return map_format.read(
        {
            "format": map_format.FORMAT,
            "version": map_format.VERSION,
            "league": "maze",
            "size": {"width": width, "length": length, "floors": floors},
            "start": {"x": 0, "y": 0, "z": 0},
            "tiles": [{"x": x, "y": y, "z": z, "stairs_to": to} for (x, y, z), to in stairs],
            "walls": [{"x": x, "y": y, "z": z, "side": s} for x, y, z, s in walls],
            "elements": [
                {
                    "id": f"{t}@{x},{y},{z}#{edge or 0}",
                    "type": t,
                    "tile": [x, y, z],
                    "attrs": {},
                    **({"edge": edge} if edge else {}),
                }
                for t, (x, y, z), edge in elements
            ],
        }
    )


def test_an_open_maze_has_no_path_problems():
    doc = maze_doc(elements=[("checkpoint", (2, 0, 0), None), ("phi", (1, 0, 0), "north")])
    assert maze_path_problems(doc, TYPES) == []


def test_a_checkpoint_and_a_victim_behind_a_wall_cannot_be_reached():
    doc = maze_doc(
        walls=[(1, 0, 0, "west")],
        elements=[("checkpoint", (2, 0, 0), None), ("phi", (1, 0, 0), "north")],
    )
    found = codes(maze_path_problems(doc, TYPES))
    assert set(found) == {"no-way-to-checkpoint", "no-way-to-victim"}
    assert found["no-way-to-checkpoint"].level == MUST
    assert found["no-way-to-checkpoint"].tiles == ("2,0,0",)
    assert found["no-way-to-victim"].tiles == ("1,0,0",)
    assert "(3, 1)" in found["no-way-to-checkpoint"].message


STAIRS_UP = {"width": 2, "floors": 2, "stairs": [((1, 0, 0), 1)]}  # one way: nothing leads down


def test_no_way_back_to_the_start_is_a_to_do_unless_the_rules_pay_an_exit_bonus():
    doc = maze_doc(**STAIRS_UP)
    found = codes(maze_path_problems(doc, TYPES))
    assert set(found) == {"no-way-back"}
    assert found["no-way-back"].level == TODO
    assert found["no-way-back"].tile == "0,0,1"  # the farthest tile it can reach
    assert set(found["no-way-back"].tiles) == {"0,0,1", "1,0,1"}

    rules = RescueRuleSet(definition=MAZE, layout={})
    with_bonus = maze_path_problems(doc, TYPES, rules.effective_layout(), graph=MAZE)
    assert codes(with_bonus)["no-way-back"].level == MUST
    assert "exit bonus" in codes(with_bonus)["no-way-back"].message


def test_a_stair_that_leads_back_down_keeps_the_way_back():
    doc = maze_doc(**{**STAIRS_UP, "stairs": [((1, 0, 0), 1), ((1, 0, 1), 0)]})
    assert maze_path_problems(doc, TYPES) == []


def test_a_map_with_no_start_tile_has_no_path_problems():
    doc = maze_doc()
    doc["start"] = None
    assert maze_path_problems(doc, TYPES) == []
