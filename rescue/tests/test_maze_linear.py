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
