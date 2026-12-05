"""The bundled 2026 Line, Maze and Simulation rule sets are rule graphs that check and score."""

import json

import pytest

from rescue.rules import library
from rescue.rules.adapters.binds import BINDS
from rescue.rules.graph import dryrun, model
from rescue.rules.graph.catalogue import NODE_TYPES
from rescue.rules.graph.check import check
from rescue.rules.graph.evaluate import evaluate

NAMES = ["Rescue Line 2026", "Rescue Maze 2026", "Rescue Simulation 2026"]


def _graph(name):
    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    return next(e["definition"] for e in entries if e["name"] == name)


@pytest.fixture(params=NAMES)
def graph(request):
    return _graph(request.param)


def test_a_bundled_graph_has_no_check_problem_and_no_note(graph):
    assert [p.as_json() for p in check(graph)] == []


def test_a_bundled_graph_passes_the_dry_run(graph):
    assert [p.as_json() for p in dryrun.problems(graph)] == []


def test_every_input_is_bound_and_every_bind_fits_its_node_type(graph):
    binds = BINDS[graph["league"]]
    inputs = [n for n in graph["nodes"] if NODE_TYPES[n["type"]].kind == "input"]
    assert inputs
    for n in inputs:
        assert n["binds"] in binds, n["id"]
        assert binds[n["binds"]] == n["type"], n["id"]
    assert len({n["binds"] for n in inputs}) == len(inputs)


def test_the_line_graph_has_one_rounding_node_before_final_and_the_evacuation_input_feeds_only_the_factor_list():
    g = _graph("Rescue Line 2026")
    rounding = [n["id"] for n in g["nodes"] if n["type"] == "rounding"]
    assert len(rounding) == 1
    feeding_score = model.links_to(g, "final", "score")
    assert [link["from"]["node"] for link in feeding_score] == rounding
    evac = next(n["id"] for n in g["nodes"] if n.get("binds") == "line.lops_evac")
    targets = [(link["to"]["node"], link["to"]["port"]) for link in model.links_from(g, evac)]
    factor_list = next(n["id"] for n in g["nodes"] if n["type"] == "factorList")
    assert targets == [(factor_list, "less")]


def test_the_trio_keeps_the_library_metadata():
    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    by_name = {e["name"]: e for e in entries}
    for name in NAMES:
        assert by_name[name]["year"] == 2026 and by_name[name]["kind"] == "standard"
        assert by_name[name]["definition"]["name"] == name
    assert by_name["Rescue Line 2024"]["definition"]["schema"] == 1


def test_the_line_graph_scores_the_hand_computed_example():
    # Two checkpoints reached, no lack of progress, exit, showed up, one live victim in green:
    # (tile points + exit bonus 60 + showed up 5) * 1.4, half up.
    g = _graph("Rescue Line 2026")
    ids = {n["binds"]: n["id"] for n in g["nodes"] if n.get("binds")}
    stretches = [{"tiles": 4, "reached": True, "lop": 0}, {"tiles": 3, "reached": True, "lop": 0}]
    run = {
        ids["line.stretches"]: stretches,
        ids["line.last_stretch"]: [{"tiles": 2, "lop": 0}],
        ids["line.live_victims"]: 1,
        ids["line.victims"]: [{"kind": "live", "zone": "green"}],
        ids["line.exit"]: True,
        ids["line.items.gap"]: [{"done": True, "n": 1}],
    }
    tiles = (4 + 3 + 2) * 5
    base = tiles + 10 + 60 + 5
    result = evaluate(g, run)
    assert result.raw_score == base
    assert result.score == (base * 14 + 5) // 10
    assert result.time_seconds is None
