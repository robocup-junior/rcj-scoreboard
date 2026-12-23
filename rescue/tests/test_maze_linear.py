"""Linear and floating Maze tiles, computed from the walls (``rescue/maps/maze_linear.py``).

Maps are drawn as text, as in the CMS tests this ports (``test/mazeLinear.test.js``, MIT): every
character is one cell of the lattice (x = column, y = row); ``-`` and ``|`` are walls, ``S`` the
start tile, ``B`` a black tile, ``+`` and a space are nothing. Results are read per tile row:
``L`` linear, ``.`` floating; ``R`` reachable. ``fixtures/maze_linear.json`` holds 78 maps (the
CMS cases and seeded random ones, with black tiles, several floors and elevators) and what the
CMS's own ``mazeLinear.js`` computes for each, run with node (``scripts/gen_maze_linear_fixtures.js``
makes the file); the same file is checked against the JavaScript port in ``tests/browser/test_rescue_editor_parity.py``.
"""

import json
import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.rule_graph.evaluate import evaluate
from rescue.elements.seeds import seed_types
from rescue.maps import legacy_editor
from rescue.maps.maze_linear import analyse, recalculate
from rescue.rules import library
from rescue.rules.adapters import maze
from rescue.rules.adapters.binds import inputs_by_binds
from rescue.run_writes import InvalidJudgeLog
from rescue.tests.maze_map_editor_helpers import maze_document

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "maze_linear.json").read_text("utf-8"))
CASES = {case["name"]: case for case in FIXTURES["cases"]}
TYPES = seed_types("maze")


def recalc(definition, types=TYPES):
    return recalculate(definition, types)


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
    cells = {}
    for z, rows in enumerate(floors):
        for y, row in enumerate(rows):
            for x, char in enumerate(row):
                if char in "-|":
                    cells[f"{x},{y},{z}"] = {"isTile": False, "isWall": True, "halfWall": 0}
        for y in range(1, 2 * length, 2):
            for x in range(1, 2 * width, 2):
                key = f"{x},{y},{z}"
                floor = elevators.get(key, z if tiles_at_own_floor else None)
                tile = {
                    "black": rows[y][x] == "B",
                    "start": rows[y][x] == "S",
                    "changeFloorTo": floor,
                }
                cells[key] = {"isTile": True, "isWall": False, "tile": tile}
    return {"width": width, "length": length, "height": len(floors), "cells": cells}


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


# A tile with no floor change (``changeFloorTo`` None) and one that "changes" to its own floor are the
# same to the CMS; every map is checked the first way, the named CMS cases also the second.
OWN_FLOOR = [(c, True) for c in FIXTURES["cases"][:8]]
EVERY = [(c, False) for c in FIXTURES["cases"]]


@pytest.mark.parametrize(
    "case, own_floor", EVERY + OWN_FLOOR, ids=[f"{c['name']}-{o}" for c, o in EVERY + OWN_FLOOR]
)
def test_every_fixture_matches_what_the_cms_computes(case, own_floor):
    definition = drawn(case["floors"], case["elevators"], tiles_at_own_floor=own_floor)
    analysis = recalc(definition)
    floors = range(len(case["floors"]))
    assert [linear_rows(definition, analysis, z) for z in floors] == case["linear"]
    assert [rows_of(definition, analysis.reachable, "R", z) for z in floors] == case["reachable"]
    # ``isLinear`` on the tile cells is the same answer, on every tile cell.
    stored = {k for k, c in definition["cells"].items() if c.get("isLinear")}
    assert stored == set(analysis.linear)
    assert all("isLinear" in c for c in definition["cells"].values() if c["isTile"])


@pytest.mark.sweep
def test_tiles_along_the_outer_wall_are_linear_and_the_middle_is_floating():
    # The start tile counts as walled on all sides, which also makes its diagonal neighbour linear.
    definition = drawn([OPEN_5x5])
    assert linear_rows(definition, recalc(definition)) == [
        "LLLLL",
        "LL..L",
        "L...L",
        "L...L",
        "LLLLL",
    ]


@pytest.mark.sweep
def test_walls_joined_to_the_outer_wall_make_the_tiles_next_to_them_linear():
    rows = list(OPEN_5x5)
    rows[1], rows[3], rows[4] = "|S  |     |", "|   |     |", "+ + +-+ + +"
    definition = drawn([rows])
    analysis = recalc(definition)
    assert linear_rows(definition, analysis) == ["LLLLL", "LLLLL", "LLLLL", "L...L", "LLLLL"]
    assert definition["cells"]["5,4,0"].get("isLinear") is None  # a wall cell: only tiles carry it


@pytest.mark.sweep
def test_walls_that_do_not_touch_the_outer_wall_stay_floating():
    rows = list(OPEN_5x5)
    rows[5], rows[6] = "|   |     |", "+ + +-+ + +"
    definition = drawn([rows])
    plain = drawn([OPEN_5x5])
    assert linear_rows(definition, recalc(definition)) == linear_rows(plain, recalc(plain))


@pytest.mark.sweep
def test_a_black_tile_counts_as_walled_so_it_extends_the_linear_area():
    rows = list(OPEN_5x5)
    rows[1] = "|S   B    |"
    definition = drawn([rows])
    assert linear_rows(definition, recalc(definition)) == [
        "LLLLL",
        "LLLLL",
        "L...L",
        "L...L",
        "LLLLL",
    ]


@pytest.mark.sweep
def test_tiles_closed_off_by_walls_are_not_reachable():
    rows = list(OPEN_5x5)
    rows[8], rows[9] = "+ + + + +-+", "|       | |"
    definition = drawn([rows])
    reachable = recalc(definition).reachable
    assert "9,9,0" not in reachable and "7,9,0" in reachable


@pytest.mark.sweep
def test_an_elevator_makes_the_other_floor_reachable():
    floors = [["+-+-+", "|S  |", "+-+-+"], ["+-+-+", "|   |", "+-+-+"]]
    with_elevator = drawn(floors, {"3,1,0": 1, "3,1,1": 0})
    assert "1,1,1" in recalc(with_elevator).reachable
    without = drawn(floors)
    assert "1,1,1" not in recalc(without).reachable


@pytest.mark.sweep
def test_nothing_is_calculated_before_a_start_tile_is_set():
    rows = list(OPEN_5x5)
    rows[1] = "|         |"
    definition = drawn([rows])
    definition["cells"]["1,1,0"]["isLinear"] = True  # a stale answer
    analysis = recalc(definition)
    assert not analysis.linear and not analysis.reachable
    assert not any(c.get("isLinear") for c in definition["cells"].values())


@pytest.mark.sweep
def test_the_answer_does_not_depend_on_the_order_the_cells_are_stored_in():
    case = CASES["random 11"]
    definition = drawn(case["floors"], case["elevators"])
    expected = recalc(definition)
    for seed in range(5):
        items = list(definition["cells"].items())
        random.Random(seed).shuffle(items)
        shuffled = {**definition, "cells": dict(items)}
        assert recalc(shuffled) == expected


@pytest.mark.sweep
def test_a_large_maze_does_not_run_out_of_recursion():
    side = 40  # 1,600 tiles on each of 3 floors; the chain of walls and the flood are 1,000+ deep
    open_row, wall = "|" + " " * (2 * side - 1) + "|", "+-" * side + "+"
    rows = [wall] + [r for _ in range(side) for r in (open_row, "+ " * side + "+")]
    rows[-1] = wall
    start_floor = [rows[0], "|S" + " " * (2 * side - 2) + "|", *rows[2:]]
    definition = drawn([start_floor, rows, rows], {"3,1,0": 1, "3,1,1": 2})
    analysis = recalc(definition)
    assert len(analysis.reachable) == 3 * side * side
    assert len(analysis.linear) >= 4 * (side - 1)  # at least the ring of tiles along the outer wall


def doc_of(floors, elevators=None, placed=()):
    """The map document of the text rows (see ``drawn``): walls on edges, the border implicit."""
    walls, black, start = [], [], None
    for z, rows in enumerate(floors):
        for y, row in enumerate(rows):
            for x, char in enumerate(row):
                if char == "-" and y % 2 == 0 and 0 < y < len(rows) - 1 and x % 2:
                    walls.append(((x - 1) // 2, y // 2, z, "north"))
                elif char == "|" and x % 2 == 0 and 0 < x < len(row) - 1 and y % 2:
                    walls.append((x // 2, (y - 1) // 2, z, "west"))
                elif char == "B":
                    black.append(("black", (x - 1) // 2, (y - 1) // 2, z))
                elif char == "S":
                    start = ((x - 1) // 2, (y - 1) // 2, z)
    tiles = []
    for key, floor in (elevators or {}).items():
        x, y, z = (int(part) for part in key.split(","))
        if floor != z:
            tiles.append(((x - 1) // 2, (y - 1) // 2, z, floor))
    width, length = (len(floors[0][0]) - 1) // 2, (len(floors[0]) - 1) // 2
    return maze_document(
        size=(width, length, len(floors)),
        start=start,
        walls=walls,
        placed=[*black, *placed],
        tiles=tiles,
    )


@pytest.mark.sweep
def test_the_editor_gets_isLinear_from_the_walls():
    shown = legacy_editor.to_editor(doc_of([OPEN_5x5]))
    assert shown["cells"]["5,5,0"]["isLinear"] is False
    assert shown["cells"]["1,3,0"]["isLinear"] is True


def own_rows(doc, keys, mark, z=0):
    return [
        "".join(mark if f"{x},{y},{z}" in keys else "." for x in range(doc["size"]["width"]))
        for y in range(doc["size"]["length"])
    ]


#: The fixtures whose border walls are complete: a document's border is implicit, so these are the
#: maps it can say.
WITH_BORDER = [
    c
    for c in FIXTURES["cases"]
    if all(
        all(r[x] == "-" for r in (rows[0], rows[-1]) for x in range(1, len(rows[0]), 2))
        and all(r[0] == r[-1] == "|" for r in rows[1::2])
        for rows in c["floors"]
    )
    # A floor change of a document leads both ways (its partner is derived): the CMS's one-way
    # elevators (nothing leads back) are not documents; the lattice test above covers them.
    and all(
        c["elevators"].get(f"{key.rsplit(',', 1)[0]},{floor}") == int(key.rsplit(",", 1)[1])
        for key, floor in c["elevators"].items()
    )
]


@pytest.mark.parametrize("case", WITH_BORDER, ids=lambda c: c["name"])
def test_a_map_document_gives_the_answer_the_cms_computes(case):
    """The same maps as documents: walls on edges, the border implied, black tiles and the start
    tile walled by the flag of their element types."""
    doc = doc_of(case["floors"], case["elevators"])
    found = analyse(doc)
    floors = range(len(case["floors"]))
    assert [own_rows(doc, found.linear, "L", z) for z in floors] == case["linear"]
    assert [own_rows(doc, found.reachable, "R", z) for z in floors] == case["reachable"]


@pytest.mark.sweep
def test_the_no_entry_effect_of_the_embedded_types_decides_which_tiles_count_as_walled():
    rows = list(OPEN_5x5)
    rows[1] = "|S   B    |"
    definition = drawn([rows])
    black_is_plain = {**TYPES, "black": {**TYPES["black"], "effects": {"no_entry": False}}}
    with_effect = linear_rows(definition, recalc(definition))
    without = linear_rows(definition, recalc(definition, black_is_plain))
    assert with_effect == ["LLLLL", "LLLLL", "L...L", "L...L", "LLLLL"]
    assert without == ["LLLLL", "LL..L", "L...L", "L...L", "LLLLL"]  # as if the tile were not black
    doc = doc_of([rows])
    doc["types"] = [black_is_plain.get(t["id"], t) for t in doc["types"]]
    assert own_rows(doc, analyse(doc).linear, "L") == without


@pytest.mark.sweep
def test_a_hole_takes_a_tile_out_and_the_border_runs_round_it():
    doc = doc_of([OPEN_5x5])
    plain = analyse(doc)
    doc["holes"] = [[4, 2]]
    found = analyse(doc)
    assert "4,2,0" not in found.reachable | found.linear  # no tile there
    assert "3,2,0" in found.linear  # its neighbour now has the border beside it
    assert "3,2,0" not in plain.linear
    assert found.reachable == plain.reachable - {"4,2,0"}


@pytest.mark.sweep
def test_a_floor_change_leads_both_ways_and_a_chain_of_walls_continues_through_it():
    doc = maze_document(size=(3, 1, 2), start=(0, 0, 0), tiles=[(2, 0, 0, 1)])
    found = analyse(doc)
    assert "2,0,1" in found.reachable  # the partner on the other floor is derived, not stored
    assert [e["type"] for e in doc["elements"]] == ["start", "floor_change"]


def test_the_maze_adapter_reads_a_victims_tile_type_from_the_walls_not_from_the_judge():
    # next to the outer wall, and in the middle
    document = doc_of([OPEN_5x5], placed=[("phi", 0, 2, 0, "north"), ("phi", 2, 2, 0, "north")])
    payload = {
        "tiles": {
            "1,5,0": {"scored_victims": {"top": True}},
            "5,5,0": {"scored_victims": {"top": True}},
        }
    }
    values, log = maze.observe(SimpleNamespace(definition=document), payload)
    assert [row["tile"] for row in values["maze.victims"]] == ["linear", "floating"]
    assert log["tiles"]["1,5,0"] == {"scored_victims": {"top": True}}
    with pytest.raises(
        InvalidJudgeLog
    ):  # the judge's old per-tile tick is no longer a thing to send
        maze.observe(
            SimpleNamespace(definition=document),
            {"tiles": {"1,5,0": {"is_linear": True}}},
        )


MAZE_2026 = next(
    e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    if e["name"] == "Rescue Maze 2026"
)


@pytest.mark.parametrize(
    "victim, key, score",
    [
        # Bundled Maze 2026: a letter victim pays 5 on a linear tile and 15 on a floating one, a
        # cognitive one 10 and 30, plus 10 for being identified (reliability bonus). "1,5,0" is next
        # to the outer wall of the open 5x5 maze, "5,5,0" is in the middle.
        ("phi", "1,5,0", 5 + 10),
        ("phi", "5,5,0", 15 + 10),
        ("YYYYY", "1,5,0", 10 + 10),
        ("YYYYY", "5,5,0", 30 + 10),
    ],
)
def test_a_victim_pays_by_the_tile_type_the_walls_give(victim, key, score):
    x, y, _ = (int(part) for part in key.split(","))
    if victim == "phi":
        placed = ("phi", (x - 1) // 2, (y - 1) // 2, 0, "north")
    else:
        attrs = {"rings": list(victim)}
        placed = ("cognitive", (x - 1) // 2, (y - 1) // 2, 0, "north", attrs)
    payload = {"tiles": {key: {"scored_victims": {"top": True}}}}
    values, _log = maze.observe(
        SimpleNamespace(definition=doc_of([OPEN_5x5], placed=[placed])), payload
    )
    result = evaluate(MAZE_2026, inputs_by_binds(MAZE_2026, values))
    assert result.score == score


ANALYSIS_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "maze_analysis.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.sweep
@pytest.mark.parametrize("case", ANALYSIS_CASES, ids=range(len(ANALYSIS_CASES)))
def test_the_linear_and_reachable_tiles_of_a_document_are_what_the_fixture_says(case):
    """``maze_analysis.json`` is the Python's answer the JavaScript twin is held to
    (``tests/browser/test_rescue_editor_parity.py``): the Python must still give it."""
    found = analyse(case["doc"])
    assert sorted(found.linear) == sorted(case["linear"])
    assert sorted(found.reachable) == sorted(case["reachable"])
