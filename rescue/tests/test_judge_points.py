"""The rows of a score breakdown the map builder and the judge screen list: the ticked nodes."""

import copy
import json
from pathlib import Path

from core.rule_graph import model
from core.rule_graph.evaluate import evaluate
from rescue.judge import points

RULES = json.loads((Path(__file__).parents[1] / "rules/library/rcj-rule-sets.json").read_text())[
    "rule_sets"
]
LINE = next(r for r in RULES if r["name"] == "Rescue Line 2027")["definition"]


def ticked(graph: dict, *ids: str) -> dict:
    graph = copy.deepcopy(graph)
    for node_id in ids:
        model.node(graph, node_id)[model.SHOW] = True
    return graph


def listed(*ids: str) -> dict:
    result = evaluate(
        LINE,
        {
            "in_gap": [{"done": True}],
            "in_stretches": [{"tiles": 3, "lop": 1}],
            "list1": [{"tiles": 2, "lop": 0}],
            "in_exit": False,
        },
    )
    return {r["label"]: r["value"] for r in points.rows(ticked(LINE, *ids), result.breakdown)}


def test_no_tick_lists_nothing():
    assert listed() == {}


def test_only_ticked_nodes_are_listed_and_the_stretches_are_one_row():
    # "Exit bonus" counts for nothing without the exit; ticked, its score is listed all the same
    assert listed("t_stretch.out", "sum2", "pp_gap.out", "b_exit.out") == {
        "Gap points": 10,
        "Tiles between checkpoints": 19,  # 3 tiles x 3 points + 2 tiles x 5
        "Exit bonus": 55,
    }


def test_a_tick_is_no_rule_change():
    assert model.content_hash(ticked(LINE, "pp_gap.out")) == model.content_hash(LINE)
