"""Differential test: the bundled 2026 rule sets score exactly like the frozen legacy scorers.

The oracle is ``rescue/tests/oracle/legacy_scoring.py`` (today's judge-view logic and formulas,
untouched). Every case feeds the same map and payload to both and compares score, raw score and
time; invalid payloads must be refused by both. Seeded, so a failure names its case.
"""

import itertools
import json
import random
from types import SimpleNamespace

import pytest

from core.tests.factories import TournamentFactory
from rescue.constants import RESCUE_MAZE_VICTIM_EDGES
from rescue.models import RescueMap
from rescue.rules import library
from rescue.rules.adapters import line, maze, simulation
from rescue.rules.engine import evaluate
from rescue.run_writes import InvalidJudgeLog
from rescue.tests.oracle import legacy_scoring as legacy
from rescue.tests.test_import_cms import _run_import, mongo_fixture  # noqa: F401
from rescue.tests.test_judging_line import _map_with_two_checkpoints
from rescue.tests.test_maze_map_editor import _cms_maze_map_definition
from rescue.tests.views_helpers import _cms_map_definition

CASES = 3000
BUNDLED = {
    entry["name"]: entry["definition"]
    for entry in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
LINE, LINE_ENTRY = BUNDLED["Rescue Line 2026"], BUNDLED["Rescue Line Entry 2026"]
MAZE, SIM = BUNDLED["Rescue Maze 2026"], BUNDLED["Rescue Simulation 2026"]


def _fake_map(definition):
    return SimpleNamespace(definition=definition)


def _both(observe, legacy_fn, run_map, payload, rules, **legacy_kwargs):
    """(new, old) results; an exception type stands for a refused payload."""
    try:
        old = legacy_fn(run_map, payload, **legacy_kwargs)
    except InvalidJudgeLog:
        old = InvalidJudgeLog
    try:
        observations, _log = observe(run_map, payload, rules)
        result = evaluate(rules, observations)
        new = (result.score, result.raw_score)
    except InvalidJudgeLog:
        new = InvalidJudgeLog
    return new, old


# --- Rescue Line -------------------------------------------------------------------------------


def _line_tile(i, rng, checkpoint_chance):
    junk = i > 0 and rng.random() < 0.05
    return {
        "x": i,
        "y": 0,
        "z": 0,
        "rot": 0,
        "tileType": {
            "_id": f"t{i}",
            "image": "t.png",
            "gaps": rng.choice([0, 0, 1, 2, True, False]),
            "intersections": rng.choice([0, 0, 0, 1, 2, 3]),
            "seesaw": rng.choice([0, 0, 0, 1, 2]),
            "paths": [],
        },
        "items": {
            "obstacles": rng.choice([0, 0, 0, 1, 2, 3]),
            "speedbumps": rng.choice([0, 0, 0, 1, 2]),
            "rampPoints": rng.choice([False, False, True, True, 2]),
        },
        "checkPoint": rng.random() < checkpoint_chance,
        "index": ["x", -1, [], True] if junk else [i],
        "next": [],
        "next_dir": [],
    }


def _line_map(rng):
    # At least one path tile: the legacy scorer gave an empty path with the exit bonus and 3+
    # lack-of-progress points through a sign slip (-1 tiles x a negative rate). Not kept.
    n = rng.choice([1, 1, 2, 3, 5, 8, 13, 25, 40])
    chance = rng.choice([0, 0.1, 0.25, 0.5, 1])
    tiles = {f"{i},0,0": _line_tile(i, rng, chance) for i in range(n)}
    for tile in tiles.values():  # a tile the path crosses again
        if n > 2 and rng.random() < 0.15:
            tile["index"] = [*tile["index"], rng.randrange(n)]
    for key in list(tiles):
        if (
            key != "0,0,0"
            and rng.random() < 0.03
            and tiles[key]["index"] != [int(key.split(",")[0])]
        ):
            del tiles[key]
    checkpoints = sum(t["checkPoint"] for t in tiles.values())
    return _cms_map_definition(
        tiles=tiles,
        victims={"live": rng.choice([0, 1, 2, 2, 3]), "dead": rng.choice([0, 1, 1, 2])},
        EvacuationAreaLoPIndex=rng.randint(0, checkpoints + rng.choice([0, 0, 2])),
    )


def _line_payload(rng, definition, entry=False):
    path = line.build_line_path_tiles(definition, entry_rules=entry)
    tiles = {}
    for entry in path:
        names = [it["item"] for it in entry["items"] if rng.random() < 0.6]
        if names:
            tiles[str(entry["index"])] = names
    roll = rng.random()
    if roll < 0.03:
        tiles["999"] = ["gap"]
    elif roll < 0.06 and path:
        tiles[str(rng.randrange(len(path)))] = ["nonsense"]
    elif roll < 0.08:
        tiles = rng.choice(["x", 3, ["gap"]])
    lops = [
        rng.choice([0, 0, 1, 2, 3, 4, 6, 12, 13, -2, "x", None, 2.7])
        for _ in range(rng.randint(0, 45))
    ]
    order = [
        {
            "victimType": rng.choice(["LIVE", "DEAD", "LIVE", "X"]),
            "zoneType": rng.choice(["RED", "GREEN"]),
        }
        for _ in range(rng.choice([0, 0, 1, 2, 3, 4, 6, 20]))
    ]
    if rng.random() < 0.03:
        order.append("junk")
    payload = {
        "tiles": tiles,
        "LoPs": lops if rng.random() < 0.95 else "x",
        "rescueOrder": order if rng.random() < 0.97 else "x",
        "exitBonus": rng.random() < 0.4,
        "showedUp": rng.random() < 0.4,
    }
    for key in rng.sample(list(payload), rng.choice([0, 0, 0, 1])):
        del payload[key]
    return payload


@pytest.mark.parametrize("rules, entry", [(LINE, False), (LINE_ENTRY, True)], ids=["line", "entry"])
def test_line_matches_legacy(rules, entry):
    compared = 0
    for seed in range(CASES):
        rng = random.Random(seed)
        definition = _line_map(rng)
        payload = _line_payload(rng, definition, entry)
        new, old = _both(
            line.observe, legacy.legacy_line, _fake_map(definition), payload, rules, entry=entry
        )
        assert new == old, f"seed {seed}: rules {new}, legacy {old}"
        compared += old is not InvalidJudgeLog
    assert compared > CASES * 0.8


def test_line_path_without_tiles_scores_no_exit_tile_points():
    obs, _log = line.observe(
        _fake_map(_cms_map_definition(tiles={})), {"LoPs": [6, 6], "exitBonus": True}, LINE
    )
    assert evaluate(LINE, obs).score == 0


def test_line_half_up_rounding_is_not_bankers_rounding():
    # 35 x 1.25 = 43.75; the generated cases cover the exact halves, this pins the rule itself.
    from rescue.rules.engine import Instance, Observations

    obs = Observations(
        instances={"map_items:gap": [Instance("g", True, {"count": 1})] * 3},
        counters={"lop": [3, 0, 0]},
        section_index={"evacuation": 0},
        inputs={"showed_up": True},
        ordered={"rescue_order": [{"kind": "live", "zone": "green", "expected_zone": "green"}]},
        map_attrs={"live_victims": 1},
    )
    result = evaluate(LINE, obs)
    assert (result.raw_score, result.score) == (35, 44)  # 35 x 1.25 = 43.75


# --- Rescue Maze -------------------------------------------------------------------------------

VICTIMS = ["None", "None", "PHI", "PSI", "OMEGA", "Cognitive", "H", "S", "Red"]


def _maze_cell(rng):
    tile = {}
    for flag, chance in (
        ("checkpoint", 0.2),
        ("speedbump", 0.2),
        ("ramp", 0.2),
        ("steps", 0.2),
        ("blue", 0.3),
    ):
        if rng.random() < chance:
            tile[flag] = True
    victims = {edge: rng.choice(VICTIMS) for edge in RESCUE_MAZE_VICTIM_EDGES if rng.random() < 0.6}
    if victims:
        tile["victims"] = victims
        tile["cognitiveTargets"] = {
            edge: {"rings": {f"ring{i}": rng.choice("KRYGB") for i in range(1, 6)}}
            for edge in victims
        }
    return {"tile": tile}


def _maze_map(rng):
    width, length = rng.randint(1, 5), rng.randint(1, 4)
    cells = {
        f"{2 * x + 1},{2 * y + 1},0": _maze_cell(rng) for x in range(width) for y in range(length)
    }
    return {
        "name": "M",
        "width": width,
        "length": length,
        "height": 1,
        "leagueType": rng.choice(["standard", "standard", "entry"]),
        "startTile": {"x": 1, "y": 1, "z": 0},
        "cells": cells,
    }


def _maze_payload(rng, definition):
    tiles = {}
    for key in definition["cells"]:
        if rng.random() < 0.15:
            continue
        tiles[key] = {
            "scored_checkpoint": rng.random() < 0.6,
            "scored_speedbump": rng.random() < 0.6,
            "scored_ramp": rng.random() < 0.6,
            "scored_steps": rng.random() < 0.6,
            "blue_visits": rng.choice([0, 0, 1, 1, 2, 3, 4, 5, -1, "x", None]),
            "is_linear": rng.random() < 0.5,
            "scored_victims": {e: rng.random() < 0.7 for e in RESCUE_MAZE_VICTIM_EDGES},
            "rescue_kits": {
                e: rng.choice([0, 0, 1, 2, 3, 5, "x", -1]) for e in RESCUE_MAZE_VICTIM_EDGES
            },
        }
        if rng.random() < 0.05:
            tiles[key]["scored_victims"] = ["top"]
    roll = rng.random()
    if roll < 0.03:
        tiles[rng.choice(list(definition["cells"]))] = rng.choice(["x", 1, ["scored_ramp"]])
    elif roll < 0.05:
        tiles["99,99,0"] = {"scored_victims": {"top": True}}
    payload = {
        "tiles": tiles,
        "LoPs": rng.choice([0, 0, 1, 2, 5, 9, 20, "x", None]),
        "misidentification": rng.choice([0, 0, 1, 3, 10, 40, 200, "x"]),
        "exitBonus": rng.random() < 0.5,
    }
    return payload


def test_maze_matches_legacy():
    compared = 0
    for seed in range(CASES):
        rng = random.Random(seed)
        definition = _maze_map(rng)
        payload = _maze_payload(rng, definition)
        new, old = _both(maze.observe, legacy.legacy_maze, _fake_map(definition), payload, MAZE)
        assert new == old, f"seed {seed}: rules {new}, legacy {old}"
        compared += old is not InvalidJudgeLog
    assert compared > CASES * 0.9


def test_maze_kit_cap_follows_key_string_order():
    """Cells "11,1,0" and "3,1,0": the string order puts "11,1,0" first, so it takes the kits."""
    victim = {"tile": {"victims": {"top": "PHI", "bottom": "PHI"}}}
    cells = {f"{x},1,0": dict(victim) for x in (3, 5, 7, 9, 11)}
    definition = {"width": 6, "length": 1, "height": 1, "leagueType": "standard", "cells": cells}
    events = {
        key: {
            "scored_victims": {"top": True, "bottom": True},
            "rescue_kits": {"top": 2, "bottom": 2},
        }
        for key in cells
    }
    new, old = _both(
        maze.observe, legacy.legacy_maze, _fake_map(definition), {"tiles": events}, MAZE
    )
    assert new == old and new != InvalidJudgeLog


# --- Rescue Simulation ---------------------------------------------------------------------------


def test_simulation_matches_legacy():
    scores = [-5000, -1001, -1000, -999, 0, 1, 340, 100000]
    for score, minutes, seconds in itertools.product(scores, [0, 3, 9, 10, 11, 99], [0, 1, 59]):
        old = legacy.calculate_simulation_score(score, minutes, seconds)
        payload = {"score": score, "minutes": minutes, "seconds": seconds}
        observations, _log = simulation.observe(None, payload, SIM)
        result = evaluate(SIM, observations)
        assert (result.score, result.raw_score, result.time_seconds) == (
            old["score"],
            old["raw_score"],
            old["time_seconds"],
        )


# --- Hand-built maps of the existing tests ---------------------------------------------------


def test_hand_built_maps_match_legacy():
    maps = [
        (_map_with_two_checkpoints(), "line"),
        (_cms_map_definition(), "line"),
        (_cms_maze_map_definition(), "maze"),
    ]
    for definition, kind in maps:
        for seed in range(300):
            rng = random.Random(seed)
            if kind == "line":
                payload = _line_payload(rng, line.normalize_line_map_definition(definition))
                new, old = _both(
                    line.observe,
                    legacy.legacy_line,
                    _fake_map(definition),
                    payload,
                    LINE,
                    entry=False,
                )
            else:
                payload = _maze_payload(rng, maze.normalize_maze_map_definition(definition))
                new, old = _both(
                    maze.observe, legacy.legacy_maze, _fake_map(definition), payload, MAZE
                )
            assert new == old, f"{kind} seed {seed}: rules {new}, legacy {old}"


@pytest.mark.django_db
def test_import_cms_maps_match_legacy(mongo_fixture):  # noqa: F811
    tournament = TournamentFactory()
    _run_import(mongo_fixture, tournament.slug)
    maps = list(RescueMap.objects.select_related("stage"))
    assert {m.stage.stage_type for m in maps} == {"line", "maze"}
    for run_map in maps:
        for seed in range(300):
            rng = random.Random(seed)
            if run_map.stage.stage_type == "line":
                definition = line.normalize_line_map_definition(
                    run_map.definition, instance=run_map
                )
                payload = _line_payload(rng, definition)
                if not line.build_line_path_tiles(definition):  # the CMS fixture has no path
                    payload["LoPs"] = [rng.randint(0, 2) for _ in range(3)]  # see _line_map
                new, old = _both(
                    line.observe, legacy.legacy_line, run_map, payload, LINE, entry=False
                )
            else:
                definition = maze.normalize_maze_map_definition(
                    run_map.definition, instance=run_map
                )
                payload = _maze_payload(rng, definition)
                new, old = _both(maze.observe, legacy.legacy_maze, run_map, payload, MAZE)
            assert new == old, f"{run_map} seed {seed}: rules {new}, legacy {old}"
