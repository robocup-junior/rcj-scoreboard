"""The rows of a score breakdown the judge's Review and the captain are shown."""

import json
from pathlib import Path

from core.rule_graph.evaluate import evaluate
from rescue.judge import points
from rescue.tests.graph_builder import GraphBuilder

RULES = json.loads((Path(__file__).parents[1] / "rules/library/rcj-rule-sets.json").read_text())[
    "rule_sets"
]
LINE = next(r for r in RULES if r["name"] == "Rescue Line 2026")["definition"]


def shown(**values):
    stretches = [{"tiles": 3, "lop": 1}]
    result = evaluate(
        LINE,
        {
            "in_gap": [{"done": True}],
            "in_stretches": stretches,
            "list1": [{"tiles": 2, "lop": 0}],
            **values,
        },
    )
    return {r["label"]: r["value"] for r in points.rows(LINE, result.breakdown)}


def test_only_rows_that_give_points_are_listed_and_the_stretches_are_one_row():
    rows = shown(in_exit=False)
    # no count ("Lack of progress", "Add", "Sum"), no exit bonus without the exit
    assert rows == {
        "Gap points": 10,
        "Tiles between checkpoints": 19,  # 3 tiles x 3 points + 2 tiles x 5
        "Points from elements": 29,
        "Score before the multiplier": 34,
    }


def test_a_reached_exit_lists_its_bonus_with_what_lack_of_progress_took_off():
    rows = shown(in_exit=True)
    assert (rows["Exit bonus"], rows["Minus 5 per lack of progress"]) == (55, -5)
    assert "Not below 0" not in rows and "Only with the exit" not in rows  # passed on unchanged


def test_points_that_pass_through_a_round_are_listed():
    b = GraphBuilder("line", "Round")
    b.add("a", "number", value="20")
    b.add("x", "number", value="30")
    b.add("plus", "add", "a points")
    b.add("y", "add", "rounded points")
    b.add("r", "round")
    b.add("total", "add", "Total")
    b.link("a.value", "plus.terms")
    b.link("x.value", "y.terms")
    b.link("y.out", "r.in")
    b.many(["plus.out", "r.out"], "total.terms")
    b.link("total.out", "final.score")
    rows = points.rows(b.graph, evaluate(b.graph, {}).breakdown)
    assert [r["label"] for r in rows] == ["a points", "rounded points", "Total"]


def test_a_number_times_a_sum_of_priced_rows_keeps_the_rows():
    b = GraphBuilder("line", "Factor")
    for name, value in (("c1", "2"), ("c2", "3"), ("price", "10"), ("factor", "2")):
        b.add(name, "number", value=value)
    b.add("n1", "add", "a count")
    b.add("n2", "add", "another count")
    b.add("a", "multiply", "a points")
    b.add("b", "multiply", "b points")
    b.add("all", "add", "All points")
    b.add("twice", "multiply", "Twice")
    b.link("c1.value", "n1.terms")
    b.link("c2.value", "n2.terms")
    b.many(["n1.out", "price.value"], "a.factors")
    b.many(["n2.out", "price.value"], "b.factors")
    b.many(["a.out", "b.out"], "all.terms")
    b.many(["all.out", "factor.value"], "twice.factors")
    b.link("twice.out", "final.score")
    rows = points.rows(b.graph, evaluate(b.graph, {}).breakdown)
    assert [r["label"] for r in rows] == ["a points", "b points", "All points", "Twice"]
