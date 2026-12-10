"""Differential test: the Line Entry 2026 and Simulation 2026 rule graphs score exactly like the frozen legacy scorers (the Technical Challenge sets have no adapter, so no oracle and no parity test).

The oracle is ``rescue/tests/oracle/legacy_scoring.py`` (today's judge-view logic and formulas,
untouched). Every case feeds the same map and payload to both and compares score, raw score and
time; invalid payloads must be refused by both. Seeded, so a failure names its case.
"""

import itertools
import json
import random
from types import SimpleNamespace

import pytest

from rescue.rules import library
from rescue.rules.adapters import line, simulation
from rescue.run_writes import InvalidJudgeLog
from rescue.tests.oracle import legacy_scoring as legacy
from rescue.tests.test_rules_graph_parity import assert_float_boundary_only, score_with_graph
from rescue.tests.views_helpers import _cms_map_definition

CASES = 3000
BUNDLED = {
    entry["name"]: entry["definition"]
    for entry in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
# Rescue Line 2026 and Maze 2026 are the graphs as built in the rule builder, not the legacy
# rules: they have no oracle (hand-computed tests in test_rules_graph_line_2026.py and
# test_rules_graph_maze_2026.py). Line Entry and Simulation keep their parity.
LINE_ENTRY = BUNDLED["Rescue Line Entry 2026"]
SIM = BUNDLED["Rescue Simulation 2026"]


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
LINE_ENTRY_FLOAT_BOUNDARY: dict = {}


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


def test_line_entry_matches_legacy():
    rules, entry, boundary = LINE_ENTRY, True, LINE_ENTRY_FLOAT_BOUNDARY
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
    result = score_with_graph(line, run_map, {"LoPs": [6, 6], "exitBonus": True}, LINE_ENTRY)
    assert result[0] == 0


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
def test_counted_items_and_ramps_match_legacy_for_every_choice_of_the_judge(name):
    rules, entry = LINE_ENTRY, True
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
