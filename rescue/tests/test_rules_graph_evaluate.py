import json
from fractions import Fraction

import pytest

from rescue.rules.graph.evaluate import NodeError, evaluate, from_json, to_json
from rescue.tests.graph_builder import GraphBuilder


def _scaled(points, milli):
    b = GraphBuilder("line", "t")
    b.add("p", "fixed", points=points)
    b.add("f", "factorConst", factorMilli=milli)
    b.add("m", "multiply")
    b.add("r", "rounding")
    b.link("p.points", "m.points")
    b.link("f.factor", "m.factors")
    b.link("m.out", "r.in")
    b.link("r.out", "final.score")
    return b.graph


@pytest.mark.parametrize(("points", "expected"), [(-5, -2), (5, 3), (-7, -3)])
def test_rounding_is_half_up_toward_plus_infinity(points, expected):
    assert evaluate(_scaled(points, 500), {}).score == expected


def test_two_chained_factors_stay_exact():
    b = GraphBuilder("line", "t")
    b.add("p", "fixed", points=100)
    b.add("f1", "factorConst", factorMilli=1100)
    b.add("f2", "factorConst", factorMilli=1050)
    b.add("m", "multiply", "Multiplied")
    b.add("r", "rounding")
    b.link("p.points", "m.points")
    b.many(["f1.factor", "f2.factor"], "m.factors")
    b.link("m.out", "r.in")
    b.link("r.out", "final.score")
    result = evaluate(b.graph, {})
    assert result.score == 116
    multiplied = next(e for e in result.breakdown if e["node"] == "m")
    assert multiplied["value"] == {"n": 231, "d": 2}
    assert json.loads(json.dumps(result.breakdown)) == result.breakdown
    assert from_json(to_json(Fraction(231, 2))) == Fraction(231, 2)
    assert to_json(Fraction(4, 2)) == 2


def test_a_link_cap_limits_the_value_on_the_way():
    b = GraphBuilder("line", "t")
    b.add("c", "count")
    b.add("pp", "pointsPer", points=10)
    b.link("c.count", "pp.count", cap=3)
    b.link("pp.points", "final.score")
    assert evaluate(b.graph, {"c": 9}).score == 30
    assert evaluate(b.graph, {"c": 2}).score == 20


def test_unbound_inputs_score_with_the_defaults_and_never_raise():
    b = GraphBuilder("line", "t")
    b.add("t", "tick")
    b.add("tm", "tickMap")
    b.add("c", "count")
    b.add("cp", "capped")
    b.add("l", "list")
    b.add("ti", "time")
    b.add("pp", "pointsPer", points=10)
    b.add("s", "sum")
    b.add("bonus", "fixed", points=7)
    b.add("cond", "condition")
    b.link("c.count", "pp.count")
    b.link("pp.points", "s.terms")
    b.link("bonus.points", "cond.value")
    b.link("t.value", "cond.if")
    b.link("cond.out", "s.terms")
    b.link("s.out", "final.score")
    b.link("ti.time", "final.time")
    result = evaluate(b.graph, {})
    assert (result.score, result.raw_score, result.time_seconds) == (0, 0, None)
    junk = {"c": "x", "cp": None, "t": None, "tm": 5, "l": "no", "ti": "soon"}
    assert evaluate(b.graph, junk).time_seconds == 0


def _condition_graph(mode, carries="points", otherwise=None):
    b = GraphBuilder("line", "t")
    b.add("a", "tick")
    b.add("b", "tick")
    b.add("v", "fixed", points=10)
    extra = {} if otherwise is None else {"otherwise": otherwise}
    b.add("cond", "condition", mode=mode, **extra)
    b.link("v.points", "cond.value")
    b.many(["a.value", "b.value"], "cond.if")
    b.link("cond.out", "final.score")
    return b.graph


@pytest.mark.parametrize(
    ("mode", "run", "expected"),
    [
        ("all", {"a": True, "b": True}, 10),
        ("all", {"a": True}, 0),
        ("any", {"a": True}, 10),
        ("any", {}, 0),
    ],
)
def test_condition_all_and_any_and_otherwise(mode, run, expected):
    assert evaluate(_condition_graph(mode), run).score == expected
    assert evaluate(_condition_graph(mode, otherwise=4), {}).score == 4


def test_condition_on_a_factor_defaults_to_one():
    b = GraphBuilder("line", "t")
    b.add("t", "tick")
    b.add("p", "fixed", points=10)
    b.add("f", "factorConst", factorMilli=2000)
    b.add("cond", "condition", carries="factor", otherwise=None)
    b.add("m", "multiply")
    b.link("f.factor", "cond.value")
    b.link("t.value", "cond.if")
    b.link("p.points", "m.points")
    b.link("cond.out", "m.factors")
    b.link("m.out", "final.score")
    assert evaluate(b.graph, {}).score == 10
    assert evaluate(b.graph, {"t": True}).score == 20


@pytest.mark.parametrize(
    ("op", "limit", "points", "expected"),
    [("gt", 5, 5, 0), ("gt", 5, 6, 1), ("gte", 5, 5, 1), ("lt", 5, 4, 1), ("lt", 5, 5, 0)],
)
def test_compare_gt_gte_lt(op, limit, points, expected):
    b = GraphBuilder("line", "t")
    b.add("p", "fixed", points=points)
    b.add("cmp", "compare", op=op, limit=limit)
    b.add("one", "fixed", points=1)
    b.add("cond", "condition")
    b.link("p.points", "cmp.value")
    b.link("one.points", "cond.value")
    b.link("cmp.result", "cond.if")
    b.link("cond.out", "final.score")
    assert evaluate(b.graph, {}).score == expected


def test_floor_and_ceiling_apply_in_wiring_order():
    b = GraphBuilder("line", "t")
    b.add("p", "fixed", points=15)
    b.add("f", "factorConst", factorMilli=500)
    b.add("m", "multiply")
    b.add("r", "rounding")
    b.add("c", "count")
    b.add("d", "deduction", pointsOff=10)
    b.add("s", "sum")
    b.add("fl", "floor", value=0)
    b.add("ce", "ceiling", value=100)
    b.link("p.points", "m.points")
    b.link("f.factor", "m.factors")
    b.link("m.out", "r.in")
    b.link("c.count", "d.count")
    b.link("r.out", "s.terms")
    b.link("d.points", "s.terms")
    b.link("s.out", "fl.in")
    b.link("fl.out", "ce.in")
    b.link("ce.out", "final.score")
    # 15 * 1/2 = 7.5 -> 8 ; minus 10 per count
    assert evaluate(b.graph, {"c": 0}).score == 8
    assert evaluate(b.graph, {"c": 5}).score == 0
    b.graph["nodes"][-1]["settings"]["value"] = 5
    assert evaluate(b.graph, {"c": 0}).score == 5


def test_final_time_is_clamped_to_the_limit_and_unwired_time_is_none():
    b = GraphBuilder("line", "t")
    b.add("ti", "time", limit=480)
    b.add("p", "fixed", points=1)
    b.link("p.points", "final.score")
    assert evaluate(b.graph, {"ti": 100}).time_seconds is None
    b.link("ti.time", "final.time")
    assert evaluate(b.graph, {"ti": 100}).time_seconds == 100
    assert evaluate(b.graph, {"ti": 9999}).time_seconds == 480
    assert evaluate(b.graph, {"ti": -3}).time_seconds == 0
    assert evaluate(b.graph, {}).time_seconds is None


def test_the_breakdown_lists_only_non_neutral_nodes_in_order():
    b = GraphBuilder("line", "t")
    b.add("c", "count")
    b.add("t", "tick")
    b.add("pp", "pointsPer", "Per item", points=10)
    b.add("zero", "fixed", "Nothing", points=0)
    b.add("cmp", "compare")
    b.add("one", "factorConst", "Neutral", factorMilli=1000)
    b.add("two", "factorConst", "Double", factorMilli=2000)
    b.add("s", "sum", "Total")
    b.add("m", "multiply", "Doubled")
    b.link("c.count", "pp.count")
    b.link("pp.points", "s.terms")
    b.link("zero.points", "s.terms")
    b.link("s.out", "cmp.value")
    b.link("s.out", "m.points")
    b.many(["one.factor", "two.factor"], "m.factors")
    b.link("m.out", "final.score")
    result = evaluate(b.graph, {"c": 2})
    assert result.score == 40
    assert [(e["node"], e["kind"], e["value"]) for e in result.breakdown] == [
        ("two", "factor", 2),
        ("pp", "points", 20),
        ("s", "points", 20),
        ("m", "points", 40),
    ]
    assert result.breakdown[1]["label"] == "Per item"


def test_a_node_that_fails_names_itself():
    b = GraphBuilder("line", "t")
    b.add("p", "fixed", points=1)
    b.add("fl", "floor", value=None)
    b.link("p.points", "fl.in")
    b.link("fl.out", "final.score")
    with pytest.raises(NodeError) as caught:
        evaluate(b.graph, {})
    assert caught.value.node_id == "fl"


def test_a_tick_map_counts_ticked_items_or_their_numbers():
    b = GraphBuilder("line", "t")
    b.add("tm", "tickMap", countAs="number")
    b.add("pp", "pointsPer", points=1)
    b.link("tm.ticked", "pp.count")
    b.link("pp.points", "final.score")
    rows = [{"done": True, "n": 3}, {"done": False, "n": 9}, {"done": True, "n": 2}]
    assert evaluate(b.graph, {"tm": rows}).score == 5
    b.graph["nodes"][1]["settings"]["countAs"] = "one"
    assert evaluate(b.graph, {"tm": rows}).score == 2
