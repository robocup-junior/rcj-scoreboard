"""Differential test: the bundled 2026 rule graphs score exactly like the frozen legacy scorers.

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
from rescue.run_writes import InvalidJudgeLog
from rescue.tests.oracle import legacy_scoring as legacy
from rescue.tests.test_import_cms import _run_import, mongo_fixture  # noqa: F401
from rescue.tests.test_judging_line import _map_with_two_checkpoints
from rescue.tests.test_maze_map_editor import _cms_maze_map_definition
from rescue.tests.test_rules_graph_parity import assert_float_boundary_only, score_with_graph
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


def _both(adapter, legacy_fn, run_map, payload, graph, **legacy_kwargs):
    """(new, old) as ``(score, raw)``; ``InvalidJudgeLog`` stands for a refused payload."""
    try:
        old = legacy_fn(run_map, payload, **legacy_kwargs)
    except InvalidJudgeLog:
        old = InvalidJudgeLog
    new = score_with_graph(adapter, run_map, payload, graph, **legacy_kwargs)
    return (new if new is InvalidJudgeLog else new[:2]), old


def _record(mismatches, key, new, old):
    """Keep a score difference to check against the exception table; a refusal must agree."""
    if new != old:
        assert InvalidJudgeLog not in (new, old), f"{key}: rules {new}, legacy {old}"
        mismatches[key] = (old, new)


# Seeds where the legacy float product landed just under an exact half and the graph's exact
# arithmetic rounds it up: {key: (legacy (score, raw), graph (score, raw))}.
LINE_FLOAT_BOUNDARY: dict = {}
LINE_ENTRY_FLOAT_BOUNDARY: dict = {}
HAND_BUILT_FLOAT_BOUNDARY: dict = {}
IMPORT_FLOAT_BOUNDARY: dict = {}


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


@pytest.mark.parametrize(
    "rules, entry, boundary",
    [(LINE, False, LINE_FLOAT_BOUNDARY), (LINE_ENTRY, True, LINE_ENTRY_FLOAT_BOUNDARY)],
    ids=["line", "entry"],
)
def test_line_matches_legacy(rules, entry, boundary):
    compared, mismatches = 0, {}
    for seed in range(CASES):
        rng = random.Random(seed)
        definition = _line_map(rng)
        payload = _line_payload(rng, definition, entry)
        new, old = _both(
            line, legacy.legacy_line, _fake_map(definition), payload, rules, entry=entry
        )
        _record(mismatches, seed, new, old)
        compared += old is not InvalidJudgeLog
    assert compared > CASES * 0.8
    assert_float_boundary_only(mismatches, boundary)


def test_line_path_without_tiles_scores_no_exit_tile_points():
    run_map = _fake_map(_cms_map_definition(tiles={}))
    result = score_with_graph(line, run_map, {"LoPs": [6, 6], "exitBonus": True}, LINE)
    assert result[0] == 0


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
        new, old = _both(maze, legacy.legacy_maze, _fake_map(definition), payload, MAZE)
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
    new, old = _both(maze, legacy.legacy_maze, _fake_map(definition), {"tiles": events}, MAZE)
    assert new == old and new != InvalidJudgeLog


# --- Rescue Simulation ---------------------------------------------------------------------------


def test_simulation_matches_legacy():
    scores = [-5000, -1001, -1000, -999, 0, 1, 340, 100000]
    for score, minutes, seconds in itertools.product(scores, [0, 3, 9, 10, 11, 99], [0, 1, 59]):
        old = legacy.calculate_simulation_score(score, minutes, seconds)
        payload = {"score": score, "minutes": minutes, "seconds": seconds}
        assert score_with_graph(simulation, None, payload, SIM) == (
            old["score"],
            old["raw_score"],
            old["time_seconds"],
        )


# --- Tiles with several of an item, and Line Entry ramps, under every choice of the judge -----------


def _counted_tile(i, *, checkpoint=False, **counts):
    tile = _line_tile(i, random.Random(0), 0)
    tile["index"] = [i]
    tile["checkPoint"] = checkpoint
    tile["tileType"] |= {
        "gaps": counts.get("gaps", 0),
        "intersections": counts.get("intersections", 0),
        "seesaw": counts.get("seesaw", 0),
    }
    tile["items"] = {
        "obstacles": counts.get("obstacles", 0),
        "speedbumps": counts.get("speedbumps", 0),
        "rampPoints": counts.get("ramp", False),
    }
    return tile


def _counted_map(*tiles):
    return _cms_map_definition(
        tiles={f"{i},0,0": t for i, t in enumerate(tiles)},
        victims={"live": 0, "dead": 0},
        EvacuationAreaLoPIndex=0,
    )


def _every_tick(definition, entry):
    """A payload for each subset of the items the judge sees on the map."""
    path = line.build_line_path_tiles(definition, entry_rules=entry)
    slots = [
        (e["index"], it["item"]) for e in path for it in e["items"] if it["item"] != "checkpoint"
    ]
    assert len(slots) <= 10
    for mask in range(2 ** len(slots)):
        tiles = {}
        for bit, (index, name) in enumerate(slots):
            if mask >> bit & 1:
                tiles.setdefault(str(index), []).append(name)
        yield {"tiles": tiles, "LoPs": [0, 0], "exitBonus": True}


COUNTED_MAPS = {
    "two gaps": [{"gaps": 2}, {"gaps": 1}],
    "two speed bumps": [{"speedbumps": 2}, {"speedbumps": 1, "obstacles": 1}],
    "two intersections": [{"intersections": 2}, {"intersections": 1}],
    "two obstacles and two seesaws": [{"obstacles": 2, "seesaw": 2}, {"obstacles": 1}],
    "everything twice": [
        {"gaps": 2, "speedbumps": 2, "intersections": 2},
        {"obstacles": 2, "seesaw": 2},
    ],
    "a three-tile ramp": [{"ramp": True}] * 3 + [{"obstacles": 1}],
    "two separate ramps": [
        {"ramp": True},
        {"ramp": True},
        {"gaps": 1},
        {"ramp": True},
        {"ramp": True},
    ],
}


@pytest.mark.parametrize("name", COUNTED_MAPS)
@pytest.mark.parametrize("rules, entry", [(LINE, False), (LINE_ENTRY, True)], ids=["line", "entry"])
def test_counted_items_and_ramps_match_legacy_for_every_choice_of_the_judge(name, rules, entry):
    counts = COUNTED_MAPS[name]
    tiles = [_counted_tile(i, checkpoint=i == len(counts) - 1, **c) for i, c in enumerate(counts)]
    definition = _counted_map(*tiles)
    scores = set()
    for payload in _every_tick(definition, entry):
        new, old = _both(
            line, legacy.legacy_line, _fake_map(definition), payload, rules, entry=entry
        )
        assert new == old != InvalidJudgeLog, payload
        scores.add(old)
    assert len(scores) > 2


# --- Hand-built maps of the existing tests ---------------------------------------------------


def test_hand_built_maps_match_legacy():
    maps = [
        (_map_with_two_checkpoints(), "line"),
        (_cms_map_definition(), "line"),
        (_cms_maze_map_definition(), "maze"),
    ]
    mismatches = {}
    for index, (definition, kind) in enumerate(maps):
        for seed in range(300):
            rng = random.Random(seed)
            if kind == "line":
                payload = _line_payload(rng, line.normalize_line_map_definition(definition))
                new, old = _both(
                    line, legacy.legacy_line, _fake_map(definition), payload, LINE, entry=False
                )
            else:
                payload = _maze_payload(rng, maze.normalize_maze_map_definition(definition))
                new, old = _both(maze, legacy.legacy_maze, _fake_map(definition), payload, MAZE)
            _record(mismatches, (index, seed), new, old)
    assert_float_boundary_only(mismatches, HAND_BUILT_FLOAT_BOUNDARY)


@pytest.mark.django_db
def test_import_cms_maps_match_legacy(mongo_fixture):  # noqa: F811
    tournament = TournamentFactory()
    _run_import(mongo_fixture, tournament.slug)
    maps = list(RescueMap.objects.select_related("stage"))
    assert {m.stage.stage_type for m in maps} == {"line", "maze"}
    mismatches = {}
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
                new, old = _both(line, legacy.legacy_line, run_map, payload, LINE, entry=False)
            else:
                definition = maze.normalize_maze_map_definition(
                    run_map.definition, instance=run_map
                )
                payload = _maze_payload(rng, definition)
                new, old = _both(maze, legacy.legacy_maze, run_map, payload, MAZE)
            _record(mismatches, (run_map.pk, seed), new, old)
    assert_float_boundary_only(mismatches, IMPORT_FLOAT_BOUNDARY)
