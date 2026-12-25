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
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.rule_graph.evaluate import evaluate
from rescue.elements.seeds import seed_types
from rescue.maps import legacy_editor
from rescue.maps.maze_linear import analyse
from rescue.rules import library
from rescue.rules.adapters import maze
from rescue.rules.adapters.binds import inputs_by_binds
from rescue.run_writes import InvalidJudgeLog
from rescue.tests.maze_map_editor_helpers import maze_document
from tests.helpers import run_node

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "maze_linear.json").read_text("utf-8"))
TYPES = seed_types("maze")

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


OPEN_MAZE = """
const fs = require("fs"), vm = require("vm");
for (const name of ["rescue_editor_doc", "rescue_maze_overlay"]) {
  vm.runInThisContext(fs.readFileSync(`./static/js/${name}.js`, "utf8"));
}
const doc = {
  size: {width: 100, length: 100, floors: 1}, holes: [], walls: [],
  types: [{id: "start", role: "start"}], elements: [{type: "start", tile: [0, 0, 0]}],
};
const found = RCJMazeOverlay.analyse(doc);
console.log(JSON.stringify([found.reachable.size, found.linear.size]));
"""


def test_the_browser_analysis_of_a_large_open_maze_does_not_overflow_the_stack():
    # the largest floor a map may have: every tile is reachable, and the ring of tiles along the
    # outer wall and the tile diagonal to the start are linear
    assert run_node(OPEN_MAZE) == [100 * 100, 4 * 99 + 1]


def doc_of(floors, elevators=None, placed=()):
    """The map document of the text rows: walls on edges, the border implicit. ``elevators``:
    ``{lattice cell: floor}``; ``placed`` as in :func:`maze_document`."""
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


def rows_of(doc, keys, mark, z=0):
    return [
        "".join(mark if f"{x},{y},{z}" in keys else "." for x in range(doc["size"]["width"]))
        for y in range(doc["size"]["length"])
    ]


def linear_rows(doc):
    return rows_of(doc, analyse(doc).linear, "L")


@pytest.mark.sweep
def test_tiles_along_the_outer_wall_are_linear_and_the_middle_is_floating():
    # The start tile counts as walled on all sides, which also makes its diagonal neighbour linear.
    assert linear_rows(doc_of([OPEN_5x5])) == [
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
    assert linear_rows(doc_of([rows])) == ["LLLLL", "LLLLL", "LLLLL", "L...L", "LLLLL"]


@pytest.mark.sweep
def test_walls_that_do_not_touch_the_outer_wall_stay_floating():
    rows = list(OPEN_5x5)
    rows[5], rows[6] = "|   |     |", "+ + +-+ + +"
    assert linear_rows(doc_of([rows])) == linear_rows(doc_of([OPEN_5x5]))


@pytest.mark.sweep
def test_a_black_tile_counts_as_walled_so_it_extends_the_linear_area():
    rows = list(OPEN_5x5)
    rows[1] = "|S   B    |"
    assert linear_rows(doc_of([rows])) == [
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
    reachable = analyse(doc_of([rows])).reachable
    assert "4,4,0" not in reachable and "3,4,0" in reachable


@pytest.mark.sweep
def test_an_elevator_makes_the_other_floor_reachable():
    floors = [["+-+-+", "|S  |", "+-+-+"], ["+-+-+", "|   |", "+-+-+"]]
    assert "0,0,1" in analyse(doc_of(floors, {"3,1,0": 1, "3,1,1": 0})).reachable
    assert "0,0,1" not in analyse(doc_of(floors)).reachable


@pytest.mark.sweep
def test_nothing_is_calculated_before_a_start_tile_is_set():
    rows = list(OPEN_5x5)
    rows[1] = "|         |"
    analysis = analyse(doc_of([rows]))
    assert not analysis.linear and not analysis.reachable


@pytest.mark.sweep
def test_a_large_maze_does_not_run_out_of_recursion():
    side = 40  # 1,600 tiles on each of 3 floors; the chain of walls and the flood are 1,000+ deep
    open_row, wall = "|" + " " * (2 * side - 1) + "|", "+-" * side + "+"
    rows = [wall] + [r for _ in range(side) for r in (open_row, "+ " * side + "+")]
    rows[-1] = wall
    start_floor = [rows[0], "|S" + " " * (2 * side - 2) + "|", *rows[2:]]
    analysis = analyse(doc_of([start_floor, rows, rows], {"3,1,0": 1, "5,1,1": 2}))
    assert len(analysis.reachable) == 3 * side * side
    assert len(analysis.linear) >= 4 * (side - 1)  # at least the ring of tiles along the outer wall


@pytest.mark.sweep
def test_the_editor_gets_isLinear_from_the_walls():
    shown = legacy_editor.to_editor(doc_of([OPEN_5x5]))
    assert shown["cells"]["5,5,0"]["isLinear"] is False
    assert shown["cells"]["1,3,0"]["isLinear"] is True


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
    # elevators (nothing leads back) are not documents; the browser's port is checked on them.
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
    assert [rows_of(doc, found.linear, "L", z) for z in floors] == case["linear"]
    assert [rows_of(doc, found.reachable, "R", z) for z in floors] == case["reachable"]


@pytest.mark.sweep
def test_the_no_entry_effect_of_the_embedded_types_decides_which_tiles_count_as_walled():
    rows = list(OPEN_5x5)
    rows[1] = "|S   B    |"
    doc = doc_of([rows])
    assert linear_rows(doc) == ["LLLLL", "LLLLL", "L...L", "L...L", "LLLLL"]
    plain = {**TYPES["black"], "effects": {"no_entry": False}}
    doc["types"] = [plain if t["id"] == "black" else t for t in doc["types"]]
    # as if the tile were not black
    assert linear_rows(doc) == ["LLLLL", "LL..L", "L...L", "L...L", "LLLLL"]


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
