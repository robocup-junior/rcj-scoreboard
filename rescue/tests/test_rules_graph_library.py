"""Every bundled rule set is a rule graph that checks and scores."""

import json

import pytest

from rescue.rules import library
from rescue.rules.adapters.binds import BINDS
from rescue.rules.graph import dryrun, model
from rescue.rules.graph.catalogue import NODE_TYPES
from rescue.rules.graph.check import check
from rescue.rules.graph.evaluate import evaluate

TRIO = ["Rescue Line 2026", "Rescue Maze 2026", "Rescue Simulation 2026"]
TECHNICAL = [
    "Rescue Line Technical Challenge 2026",
    "Rescue Maze Technical Challenge 2026",
    "Rescue Simulation Technical Challenge 2026",
]
NAMES = [
    *TRIO,
    "Rescue Line Entry 2026",
    *TECHNICAL,
]


# Rescue Line 2026 and Maze 2026 are the graphs as built in the rule builder: they are read with
# fixed assumptions (2 live victims per field), and these inputs are bound later by the map builder
# / judge screen (docs/superpowers/specs/2026-12-08-rescue-rule-graph-math-nodes.md, "Bundled Line
# 2026 and Maze 2026").
UNBOUND = {
    "Rescue Line 2026": {"list1", "time1"},  # "Stretch from last checkpoint", "Time"
    "Rescue Maze 2026": {"time1"},  # "Time"
}


def _graph(name):
    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    return next(e["definition"] for e in entries if e["name"] == name)


@pytest.fixture(params=NAMES)
def graph(request):
    return _graph(request.param)


def test_a_bundled_graph_has_no_check_problem_and_no_note_unless_it_is_a_technical_challenge(graph):
    problems = check(graph)
    if graph["name"] in TECHNICAL:
        # No adapter feeds a Technical Challenge: every input only notes that it is not bound.
        assert {(p.level, p.code) for p in problems} == {("note", "no-binds")}
    elif graph["name"] in UNBOUND:
        assert {(p.level, p.code) for p in problems} == {("note", "no-binds")}
        assert {n for p in problems for n in p.nodes} == UNBOUND[graph["name"]]
    else:
        assert [p.as_json() for p in problems] == []


def test_a_bundled_graph_passes_the_dry_run(graph):
    assert [p.as_json() for p in dryrun.problems(graph)] == []


def test_every_input_is_bound_and_every_bind_fits_its_node_type(graph):
    binds = BINDS[graph["league"]]
    inputs = [n for n in graph["nodes"] if NODE_TYPES[n["type"]].kind == "input"]
    assert inputs
    if graph["name"] in TECHNICAL:
        assert not any(n["binds"] for n in inputs)
        return
    unbound = UNBOUND.get(graph["name"], set())
    assert {n["id"] for n in inputs if not n.get("binds")} == unbound
    bound = [n for n in inputs if n["id"] not in unbound]
    for n in bound:
        assert n["binds"] in binds, n["id"]
        assert binds[n["binds"]] == n["type"], n["id"]
    assert len({n["binds"] for n in bound}) == len(bound)


def test_a_ticks_node_has_no_settings_and_the_graphs_are_the_current_version(graph):
    assert graph["version"] == model.VERSION
    assert all(n["settings"] == {} for n in graph["nodes"] if n["type"] == "ticks")


@pytest.mark.parametrize("name", ["Rescue Line 2026", "Rescue Line Entry 2026"])
def test_the_line_graph_has_one_rounding_node_before_final(name):
    g = _graph(name)
    rounding = [n["id"] for n in g["nodes"] if n["type"] == "round"]
    assert len(rounding) == 1
    feeding_score = [
        link["from"]["node"]
        for link in g["links"]
        if link["to"] == {"node": "final", "port": "score"}
    ]
    assert feeding_score == rounding


def test_the_line_entry_evacuation_input_feeds_only_the_factor_list():
    g = _graph("Rescue Line Entry 2026")
    evac = next(n["id"] for n in g["nodes"] if n.get("binds") == "line.lops_evac")
    targets = [(link["to"]["node"], link["to"]["port"]) for link in model.links_from(g, evac)]
    assert targets == [
        ("fa_evac.lack", "factors")
    ]  # the step taken off the factor, per lack of progress


def test_the_trio_keeps_the_library_metadata():
    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    by_name = {e["name"]: e for e in entries}
    for name in NAMES:
        entry = by_name[name]
        assert entry["definition"]["name"] == name
        assert entry["definition"]["format"] == "rcj-rule-graph"
        assert entry["kind"] == ("technical_challenge" if name in TECHNICAL else "standard")
        assert entry["year"] == 2026


def test_the_line_entry_graph_scores_the_hand_computed_example():
    # Two checkpoints reached, no lack of progress, exit, showed up, one live victim in green:
    # (tile points + exit bonus 60 + showed up 5) * 1.4, half up.
    g = _graph("Rescue Line Entry 2026")
    ids = {n["binds"]: n["id"] for n in g["nodes"] if n.get("binds")}
    stretches = [{"tiles": 4, "reached": True, "lop": 0}, {"tiles": 3, "reached": True, "lop": 0}]
    run = {
        ids["line.stretches"]: stretches,
        ids["line.last_stretch"]: [{"tiles": 2, "lop": 0}],
        ids["line.live_victims"]: 1,
        ids["line.victims"]: [{"kind": "live", "zone": "green"}],
        ids["line.exit"]: True,
        ids["line.items.gap"]: [{"done": True}],
    }
    tiles = (4 + 3 + 2) * 5
    base = tiles + 10 + 60 + 5
    result = evaluate(g, run)
    assert result.raw_score == base
    assert result.score == (base * 14 + 5) // 10
    assert result.time_seconds is None


def _score(name, **by_node):
    g = _graph(name)
    result = evaluate(g, {f"in_{k}": v for k, v in by_node.items()})
    return result.score, result.time_seconds


def test_line_technical_challenge_example():
    # 3 intersections 30 + obstacle 20 + rescues 100 and 150 + safe zone 50 + 2 red turns 160
    # + left the rescue zone 35 + exit bonus 45 - 2 positioning errors * 5 = 35.
    run = {
        "intersection": 3, "obstacle": 1, "red_turn": 2, "lop": 2, "exit": True, "safe_zone": True,
        "rescue_zone_exit": True, "rescue": [{"choice": "level1"}, {"choice": "level2"}], "time": 999,
    }  # fmt: skip
    assert _score("Rescue Line Technical Challenge 2026", **run) == (580, 480)
    # The exit bonus never goes below 0 and needs the exit.
    assert _score("Rescue Line Technical Challenge 2026", lop=20, exit=True) == (0, None)
    assert _score("Rescue Line Technical Challenge 2026", obstacle=2, lop=1) == (40, None)


def test_maze_technical_challenge_example():
    # Zones capped at 2 (20), deployments capped at 3 (15), exit bonus 10, 2 misidentifications -10.
    run = {"zone": 5, "deployment": 4, "exit": True, "misid": 2}
    assert _score("Rescue Maze Technical Challenge 2026", **run) == (35, None)
    assert _score("Rescue Maze Technical Challenge 2026", misid=3) == (0, None)


def test_simulation_technical_challenge_example():
    # Area error under 10% 200 + 2 correct targets 100 + 1 wrong 25 + 3 dances 30
    # - 1 misidentification 5 - 2 lack of progress 10 = 340.
    run = {
        "area": [{"choice": "under10"}], "ct_correct": 2, "ct_wrong": 1, "dance": 3,
        "misid": 1, "lop": 2, "time": 100,
    }  # fmt: skip
    assert _score("Rescue Simulation Technical Challenge 2026", **run) == (340, 100)
    assert _score("Rescue Simulation Technical Challenge 2026", misid=2) == (0, None)
