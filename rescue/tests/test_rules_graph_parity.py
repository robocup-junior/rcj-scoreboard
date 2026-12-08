"""The bundled rule graphs score like the schema-1 engine did (fixtures) and like the legacy judge
code (``test_rules_parity.py``), apart from a few exact-half cases the old float product missed."""

import json
from functools import cache
from pathlib import Path
from types import SimpleNamespace

import pytest

from rescue.rules import library
from rescue.rules.adapters import line, maze, simulation
from rescue.rules.adapters.binds import inputs_by_binds
from rescue.rules.graph.evaluate import evaluate
from rescue.run_writes import InvalidJudgeLog

FIXTURES = Path(__file__).parent / "fixtures" / "rule_parity.json"
BUNDLED = {
    entry["name"]: entry["definition"]
    for entry in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
LINE, LINE_ENTRY = BUNDLED["Rescue Line 2026"], BUNDLED["Rescue Line Entry 2026"]
MAZE, SIM = BUNDLED["Rescue Maze 2026"], BUNDLED["Rescue Simulation 2026"]
ADAPTERS = {"line": line, "maze": maze, "simulation": simulation}  # by word of the set name


def score_with_graph(adapter, run_map, payload, graph, **options):
    """``(score, raw score, time)`` of one run, or ``InvalidJudgeLog`` when the payload is refused.
    ``options`` are the adapter's own (Line: ``entry``, from the league)."""
    try:
        values, _log = adapter.observe(run_map, payload, graph, **options)
    except InvalidJudgeLog:
        return InvalidJudgeLog
    result = evaluate(graph, inputs_by_binds(graph, values))
    return result.score, result.raw_score, result.time_seconds


def score_values(graph, **values):
    """``(score, raw)`` from judge values by bind (``line__exit`` stands for ``line.exit``)."""
    result = evaluate(
        graph, inputs_by_binds(graph, {k.replace("__", "."): v for k, v in values.items()})
    )
    return result.score, result.raw_score


def assert_float_boundary_only(mismatches, expected):
    """Every difference is the exception table's, exactly, and is one point of the score."""
    assert mismatches == expected
    for key, (old, new) in mismatches.items():
        assert old[1] == new[1] and abs(old[0] - new[0]) == 1, key


# Fixture runs where the old float product landed just under an exact half and the graph's exact
# arithmetic rounds it up: {(set name, run index): (legacy (score, raw), graph (score, raw))}.
FLOAT_BOUNDARY: dict[tuple[str, int], tuple[tuple[int, int], tuple[int, int]]] = {}


@cache
def _fixture_mismatches():
    data = json.loads(FIXTURES.read_text(encoding="utf-8"))["sets"]
    found = {}
    for name, entry in data.items():
        graph = BUNDLED[name]
        adapter = next(a for word, a in ADAPTERS.items() if word in name.lower())
        for index, run in enumerate(entry["runs"]):
            run_map = (
                SimpleNamespace(definition=entry["maps"][run["map"]]) if entry["maps"] else None
            )
            options = {"entry": entry["entry"]} if adapter is line else {}
            got = score_with_graph(adapter, run_map, run["payload"], graph, **options)
            want = run["expected"]
            if want == "refused":
                assert got is InvalidJudgeLog, (name, index)
            elif got is InvalidJudgeLog:
                pytest.fail(f"{name} run {index}: refused, expected {want}")
            elif got != (want["score"], want["raw"], want["time"]):
                found[(name, index)] = ((want["score"], want["raw"]), got[:2])
                assert got[2] == want["time"], (name, index)
    return found


def test_graphs_score_like_the_schema_1_engine_on_the_fixtures():
    unexpected = {k: v for k, v in _fixture_mismatches().items() if k not in FLOAT_BOUNDARY}
    assert unexpected == {}


def test_the_only_differences_are_float_boundary_cases():
    assert_float_boundary_only(_fixture_mismatches(), FLOAT_BOUNDARY)


# --- Hand-computed examples (2026 rules) -------------------------------------------------------

FIVE = [{"done": True}] * 5  # five obstacles ticked
LIVE_GREEN = {"kind": "live", "zone": "green"}


def _line(**values):
    empty = {
        f"line__items__{k}": []
        for k in ("gap", "speedbump", "intersection", "ramp", "obstacle", "seesaw")
    }
    empty |= {
        "line__stretches": [],
        "line__last_stretch": [{"tiles": 0, "lop": 0}],
        "line__lops_evac": 0,
        "line__lops_total": 0,
        "line__live_victims": 0,
        "line__victims": [],
        "line__exit": False,
        "line__showed_up": False,
    }
    return score_values(LINE, **(empty | values))


@pytest.mark.parametrize(
    "evac_lops, score",
    [(0, 147), (1, 142), (2, 137), (3, 131), (4, 131), (9, 131)],
)
def test_line_evacuation_multiplier_drops_by_5_hundredths_to_the_1_25_floor(evac_lops, score):
    # 5 obstacles = 100, +5 for scoring = 105. 105 x 1.4 = 147, x 1.35 = 141.75, x 1.3 = 136.5
    # (a half rounds up, not to the even 136), x 1.25 = 131.25; never below 1.25.
    result = _line(
        line__items__obstacle=FIVE,
        line__live_victims=1,
        line__victims=[LIVE_GREEN],
        line__lops_evac=evac_lops,
    )
    assert result == (score, 105)


def test_line_a_victim_in_the_wrong_zone_gets_no_multiplier():
    result = _line(
        line__items__obstacle=FIVE,
        line__live_victims=1,
        line__victims=[{**LIVE_GREEN, "zone": "red"}],
    )
    assert result == (105, 105)


def test_line_dead_victims_count_only_after_all_live_ones():
    dead = {"kind": "dead", "zone": "red"}
    base = {"line__items__obstacle": FIVE, "line__live_victims": 2}
    # One of two live victims, then the dead one: the dead one does not count yet (105 x 1.4).
    assert _line(**base, line__victims=[LIVE_GREEN, dead]) == (147, 105)
    # Both live, then the dead one: 105 x 1.4 x 1.4 x 1.4 = 288.12.
    assert _line(**base, line__victims=[LIVE_GREEN, LIVE_GREEN, dead]) == (288, 105)


@pytest.mark.parametrize(
    "lops, score",
    [(0, 65), (1, 60), (3, 50), (12, 0), (13, 0)],
)
def test_line_exit_bonus_is_60_less_5_per_lack_of_progress_never_below_0(lops, score):
    # +5 for scoring on top, but only while the run scores.
    assert _line(line__exit=True, line__lops_total=lops) == (score, score)


def test_line_exit_bonus_needs_the_exit_and_the_last_stretch_needs_it_too():
    assert _line(line__exit=False) == (0, 0)
    # 3 tiles at 3 points (1 lack of progress) = 9, 60 exit, 5 for scoring.
    stretch = [{"tiles": 3, "lop": 1}]
    assert _line(line__exit=True, line__last_stretch=stretch) == (74, 74)
    assert _line(line__exit=False, line__last_stretch=stretch) == (0, 0)


def test_line_stretches_pay_per_tile_only_up_to_the_checkpoint_reached():
    stretches = [
        {"tiles": 4, "reached": True, "lop": 0},  # 4 x 5
        {"tiles": 4, "reached": False, "lop": 0},  # not reached: nothing
        {"tiles": 2, "reached": True, "lop": 2},  # 2 x 1
    ]
    assert _line(line__stretches=stretches) == (27, 27)  # 22 + 5 for scoring


def test_line_showed_up_gives_5_only_when_showed_up_or_scoring():
    assert _line(line__showed_up=True) == (5, 5)
    assert _line() == (0, 0)
    assert _line(line__items__gap=[{"done": True}]) == (15, 15)


# Maze: every victim also earns the 10 for a reliable find, every kit another 10.


def _maze(**values):
    empty = {f"maze__items__{k}": [] for k in ("checkpoint", "speedbump", "ramp", "steps")}
    empty |= {
        "maze__blue": [],
        "maze__victims": [],
        "maze__lops": 0,
        "maze__misidentifications": 0,
        "maze__exit": False,
    }
    return score_values(MAZE, **(empty | values))[0]


def _victim(kind, tile, kits=0, allowed=2, scored=True):
    return {"type": kind, "allowed": allowed, "scored": scored, "tile": tile, "kits": kits}


@pytest.mark.parametrize(
    "kind, tile, score",
    [
        ("letter", "linear", 15),
        ("letter", "floating", 25),
        ("other", "linear", 20),
        ("other", "floating", 40),
    ],
)
def test_maze_victim_points_by_type_and_tile(kind, tile, score):
    assert _maze(maze__victims=[_victim(kind, tile)]) == score  # 5, 15, 10 or 30, plus 10


def test_maze_kits_are_10_then_30_each_with_10_for_a_kit_and_capped():
    victim = ("letter", "linear")
    assert _maze(maze__victims=[_victim(*victim, kits=1)]) == 35  # 15 + 10 + 10
    assert _maze(maze__victims=[_victim(*victim, kits=2)]) == 65  # 15 + 30 + 20
    assert _maze(maze__victims=[_victim(*victim, kits=2, allowed=1)]) == 35  # the victim allows 1
    assert _maze(maze__victims=[_victim(*victim, kits=2, scored=False)]) == 0
    # Five victims with two kits each: 8 kits in total, so the fifth gets none: 4 x 65 + 15.
    assert _maze(maze__victims=[_victim(*victim, kits=2)] * 5) == 275


@pytest.mark.parametrize(
    "visits, score", [([1], 40), ([2], 20), ([3], 10), ([4], 0), ([0], 0), ([1, 1], 80)]
)
def test_maze_blue_tile_pays_30_20_10_by_visit_and_10_for_the_first_visit(visits, score):
    assert _maze(maze__blue=[{"visits": v} for v in visits]) == score


def test_maze_exit_bonus_only_with_the_exit():
    done = [{"done": True}]
    run = {
        "maze__victims": [_victim("letter", "linear")],  # 5 + 10
        "maze__blue": [{"visits": 1}],  # 30 + 10
        "maze__items__steps": done,  # 10
        "maze__items__ramp": done,  # 10
        "maze__items__checkpoint": done,  # 10
    }
    assert _maze(**run) == 85
    assert _maze(**run, maze__exit=True) == 115  # + 10 victim + 10 blue + 5 steps + 5 ramp


def test_maze_lack_of_progress_never_takes_the_reliability_points_below_0_and_nor_does_the_total():
    victim = [_victim("letter", "linear")]
    assert _maze(maze__victims=victim, maze__lops=2) == 5  # 10 - 30 floors at 0, the 5 stays
    assert _maze(maze__misidentifications=2, maze__items__checkpoint=[{"done": True}]) == 0
    assert _maze(maze__misidentifications=9) == 0
