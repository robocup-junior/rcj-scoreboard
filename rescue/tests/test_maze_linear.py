"""Linear and floating Maze tiles, computed from the walls (``rescue/maps/maze_linear.py``).

Maps are drawn as text, as in the CMS tests this ports (``test/mazeLinear.test.js``, MIT): every
character is one cell of the lattice (x = column, y = row); ``-`` and ``|`` are walls, ``S`` the
start tile, ``B`` a black tile, ``+`` and a space are nothing. Results are read per tile row:
``L`` linear, ``.`` floating; ``R`` reachable. ``fixtures/maze_linear.json`` holds 78 maps (the
CMS cases and seeded random ones, with black tiles, several floors and elevators) and what the
CMS's own ``mazeLinear.js`` computes for each, run with node (``scripts/gen_maze_linear_fixtures.js``
makes the file); the same file is checked against the JavaScript port in ``tests/browser/test_rescue_maze_linear.py``.
"""

import json
import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from rescue.forms import normalize_maze_map_definition
from rescue.maps.maze_linear import recalculate
from rescue.rules.adapters import maze

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "maze_linear.json").read_text("utf-8"))
CASES = {case["name"]: case for case in FIXTURES["cases"]}

OPEN_5x5 = [
    "+-+-+-+-+-+",
    "|S        |",
    "+ + + + + +",
    "|         |",
    "+ + + + + +",
    "|         |",
    "+ + + + + +",
    "|         |",
    "+ + + + + +",
    "|         |",
    "+-+-+-+-+-+",
]


def drawn(floors, elevators=None, *, tiles_at_own_floor=False):
    """A Maze map definition from text rows; ``elevators`` is ``{"x,y,z": other floor}``."""
    elevators = elevators or {}
    width, length = (len(floors[0][0]) - 1) // 2, (len(floors[0]) - 1) // 2
    cells, start = {}, {"x": 0, "y": 0, "z": 0}
    for z, rows in enumerate(floors):
        for y, row in enumerate(rows):
            for x, char in enumerate(row):
                if char in "-|":
                    cells[f"{x},{y},{z}"] = {"isTile": False, "isWall": True, "halfWall": 0}
        for y in range(1, 2 * length, 2):
            for x in range(1, 2 * width, 2):
                key = f"{x},{y},{z}"
                floor = elevators.get(key, z if tiles_at_own_floor else None)
                tile = {"black": rows[y][x] == "B", "changeFloorTo": floor}
                cells[key] = {"isTile": True, "isWall": False, "tile": tile}
                if rows[y][x] == "S":
                    start = {"x": x, "y": y, "z": z}
    return {
        "width": width,
        "length": length,
        "height": len(floors),
        "startTile": start,
        "cells": cells,
    }


def rows_of(definition, keys, mark, z=0):
    out = []
    for y in range(1, 2 * definition["length"], 2):
        out.append(
            "".join(
                mark if f"{x},{y},{z}" in keys else "."
                for x in range(1, 2 * definition["width"], 2)
            )
        )
    return out


def linear_rows(definition, analysis, z=0):
    return rows_of(definition, analysis.linear, "L", z)


@pytest.mark.parametrize("case", CASES.values(), ids=list(CASES))
@pytest.mark.parametrize("own_floor", [False, True], ids=["no-floor-change", "floor-is-own"])
def test_every_fixture_matches_what_the_cms_computes(case, own_floor):
    definition = drawn(case["floors"], case["elevators"], tiles_at_own_floor=own_floor)
    analysis = recalculate(definition)
    floors = range(len(case["floors"]))
    assert [linear_rows(definition, analysis, z) for z in floors] == case["linear"]
    assert [rows_of(definition, analysis.reachable, "R", z) for z in floors] == case["reachable"]
    # ``isLinear`` on the tile cells is the same answer, on every tile cell.
    stored = {k for k, c in definition["cells"].items() if c.get("isLinear")}
    assert stored == set(analysis.linear)
    assert all("isLinear" in c for c in definition["cells"].values() if c["isTile"])


def test_tiles_along_the_outer_wall_are_linear_and_the_middle_is_floating():
    # The start tile counts as walled on all sides, which also makes its diagonal neighbour linear.
    definition = drawn([OPEN_5x5])
    assert linear_rows(definition, recalculate(definition)) == [
        "LLLLL",
        "LL..L",
        "L...L",
        "L...L",
        "LLLLL",
    ]


def test_walls_joined_to_the_outer_wall_make_the_tiles_next_to_them_linear():
    rows = list(OPEN_5x5)
    rows[1], rows[3], rows[4] = "|S  |     |", "|   |     |", "+ + +-+ + +"
    definition = drawn([rows])
    analysis = recalculate(definition)
    assert linear_rows(definition, analysis) == ["LLLLL", "LLLLL", "LLLLL", "L...L", "LLLLL"]
    assert definition["cells"]["5,4,0"].get("isLinear") is None  # a wall cell: only tiles carry it


def test_walls_that_do_not_touch_the_outer_wall_stay_floating():
    rows = list(OPEN_5x5)
    rows[5], rows[6] = "|   |     |", "+ + +-+ + +"
    definition = drawn([rows])
    plain = drawn([OPEN_5x5])
    assert linear_rows(definition, recalculate(definition)) == linear_rows(
        plain, recalculate(plain)
    )


def test_a_black_tile_counts_as_walled_so_it_extends_the_linear_area():
    rows = list(OPEN_5x5)
    rows[1] = "|S   B    |"
    definition = drawn([rows])
    assert linear_rows(definition, recalculate(definition)) == [
        "LLLLL",
        "LLLLL",
        "L...L",
        "L...L",
        "LLLLL",
    ]


def test_tiles_closed_off_by_walls_are_not_reachable():
    rows = list(OPEN_5x5)
    rows[8], rows[9] = "+ + + + +-+", "|       | |"
    definition = drawn([rows])
    reachable = recalculate(definition).reachable
    assert "9,9,0" not in reachable and "7,9,0" in reachable


def test_an_elevator_makes_the_other_floor_reachable():
    floors = [["+-+-+", "|S  |", "+-+-+"], ["+-+-+", "|   |", "+-+-+"]]
    with_elevator = drawn(floors, {"3,1,0": 1, "3,1,1": 0})
    assert "1,1,1" in recalculate(with_elevator).reachable
    without = drawn(floors)
    assert "1,1,1" not in recalculate(without).reachable


def test_nothing_is_calculated_before_a_start_tile_is_set():
    rows = list(OPEN_5x5)
    rows[1] = "|         |"
    definition = drawn([rows])
    definition["cells"]["1,1,0"]["isLinear"] = True  # a stale answer
    analysis = recalculate(definition)
    assert not analysis.linear and not analysis.reachable
    assert not any(c.get("isLinear") for c in definition["cells"].values())


def test_the_answer_does_not_depend_on_the_order_the_cells_are_stored_in():
    case = CASES["random 11"]
    definition = drawn(case["floors"], case["elevators"])
    expected = recalculate(definition)
    for seed in range(5):
        items = list(definition["cells"].items())
        random.Random(seed).shuffle(items)
        shuffled = {**definition, "cells": dict(items)}
        assert recalculate(shuffled) == expected


def test_a_large_maze_does_not_run_out_of_recursion():
    side = 40  # 1,600 tiles on each of 3 floors; the chain of walls and the flood are 1,000+ deep
    open_row, wall = "|" + " " * (2 * side - 1) + "|", "+-" * side + "+"
    rows = [wall] + [r for _ in range(side) for r in (open_row, "+ " * side + "+")]
    rows[-1] = wall
    start_floor = [rows[0], "|S" + " " * (2 * side - 2) + "|", *rows[2:]]
    definition = drawn([start_floor, rows, rows], {"3,1,0": 1, "3,1,1": 2})
    analysis = recalculate(definition)
    assert len(analysis.reachable) == 3 * side * side
    assert len(analysis.linear) >= 4 * (side - 1)  # at least the ring of tiles along the outer wall


def test_saving_a_map_stores_isLinear_and_ignores_what_the_client_sent():
    definition = drawn([OPEN_5x5], tiles_at_own_floor=True)
    definition["leagueType"] = "standard"
    # The client claims the middle tile is linear and a corner is floating: the walls decide.
    definition["cells"]["5,5,0"]["isLinear"] = True
    definition["cells"]["1,3,0"]["isLinear"] = False
    saved = normalize_maze_map_definition(definition)
    assert saved["cells"]["5,5,0"]["isLinear"] is False
    assert saved["cells"]["1,3,0"]["isLinear"] is True
    again = normalize_maze_map_definition(json.loads(json.dumps(saved)))
    assert again == saved


def test_the_maze_adapter_reads_a_victims_tile_type_from_the_walls_not_from_the_judge():
    definition = drawn([OPEN_5x5], tiles_at_own_floor=True)
    definition["leagueType"] = "standard"
    for key in ("1,5,0", "5,5,0"):  # next to the outer wall, and in the middle
        definition["cells"][key]["tile"]["victims"] = {"top": "PHI"}
    # The judge's old per-tile tick says the opposite of the walls on both tiles; it is not read.
    payload = {
        "tiles": {
            "1,5,0": {"is_linear": False, "scored_victims": {"top": True}},
            "5,5,0": {"is_linear": True, "scored_victims": {"top": True}},
        }
    }
    values, log = maze.observe(SimpleNamespace(definition=definition), payload)
    assert [row["tile"] for row in values["maze.victims"]] == ["linear", "floating"]
    assert "is_linear" in log["tiles"]["1,5,0"]  # kept as sent, only never read
