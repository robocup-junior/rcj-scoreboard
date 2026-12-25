import json
from fractions import Fraction

import pytest

from core.rule_graph import model
from core.rule_graph.check import check
from core.rule_graph.evaluate import NodeError, evaluate, evaluate_scores, from_json, to_json
from core.rule_graph.fields import read_settings
from core.rule_graph.nodes import NODE_FUNCS
from core.rule_graph.units import INT_MAX
from rescue.tests.graph_builder import GraphBuilder, one_list, set_node


def numbers(b, **values):
    """``numbers(b, a="1.4")`` adds a Number node ``a``."""
    for node_id, value in values.items():
        b.add(node_id, "number", value=value)


def scored(b, node):
    """Wire ``node.out`` into Final (through a Round) and give the score."""
    b.add("rnd", "round")
    b.link(f"{node}.out", "rnd.in")
    b.link("rnd.out", "final.score")
    return b


def binary(kind, a, c, **settings):
    b = GraphBuilder("line", "t")
    numbers(b, a=a, c=c)
    b.add("x", kind, **settings)
    first, second = ("base", "exponent") if kind == "power" else ("a", "b")
    b.link("a.value", f"x.{first}")
    b.link("c.value", f"x.{second}")
    return scored(b, "x")


def score(b, run=None):
    return evaluate(b.graph, run or {}).score


def strict_score(b, run):
    return evaluate_scores(b.graph, {"run": run}, strict=True)


def test_the_chain_stays_exact_until_rounded():
    b = GraphBuilder("line", "t")
    numbers(b, p="15", f1="1.4", f2="1.05")
    b.add("m", "multiply", "Multiplied")
    b.many(["p.value", "f1.value", "f2.value"], "m.factors")
    scored(b, "m")
    result = evaluate(b.graph, {})
    assert result.score == 22  # 22.05
    (entry,) = result.breakdown
    assert entry == {
        "node": "m",
        "label": "Multiplied",
        "kind": "number",
        "value": {"n": 441, "d": 20},
    }
    assert json.loads(json.dumps(result.breakdown)) == result.breakdown
    assert from_json(to_json(Fraction(441, 20))) == Fraction(441, 20)
    assert to_json(Fraction(4, 2)) == 2


@pytest.mark.sweep
@pytest.mark.parametrize(("points", "expected"), [("-5", -2), ("5", 3), ("-7", -3), ("7", 4)])
def test_round_is_half_up_toward_plus_infinity(points, expected):
    b = GraphBuilder("line", "t")
    numbers(b, p=points, half="0.5")
    b.add("m", "multiply")
    b.many(["p.value", "half.value"], "m.factors")
    assert score(scored(b, "m")) == expected


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("kind", "a", "c", "expected"),
    [("add", "2", "3", 5), ("subtract", "2", "5", -3), ("min", "2", "5", 2), ("max", "2", "5", 5)],
)
def test_arithmetic_of_two(kind, a, c, expected):
    b = GraphBuilder("line", "t")
    numbers(b, a=a, c=c)
    b.add("x", kind)
    port = {"add": "terms", "min": "values", "max": "values"}.get(kind)
    if port:
        b.many(["a.value", "c.value"], f"x.{port}")
    else:
        b.link("a.value", "x.a")
        b.link("c.value", "x.b")
    assert score(scored(b, "x")) == expected


@pytest.mark.sweep
def test_divide_is_exact_and_zero_gives_zero_unless_strict():
    assert score(binary("divide", "7", "2")) == 4  # 3.5
    zero = binary("divide", "7", "0")
    assert score(zero) == 0
    with pytest.raises(NodeError) as caught:
        strict_score(zero, {})
    assert caught.value.node_id == "x" and "divides by 0" in str(caught.value)


def test_strict_refuses_a_zero_divisor_from_a_run_value_in_any_row():
    b = GraphBuilder("line", "t")
    b.add("l", "list", fields=[{"key": "q", "label": "Q", "kind": "number"}])
    numbers(b, ten="10")
    b.add("d", "divide")
    b.add("s", "sum")
    b.link("ten.value", "d.a")
    b.link("l.q", "d.b")
    b.link("d.out", "s.in")
    scored(b, "s")
    run = {"l": [{"q": 5}, {"q": 0}]}
    assert score(b, run) == 2
    with pytest.raises(NodeError):
        strict_score(b, run)


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("base", "exponent", "expected"),
    [("2", "3", 8), ("2", "-3", 1), ("2", "2.9", 4), ("0", "0", 1), ("1.5", "2", 2)],
)
def test_power_floors_the_exponent_and_a_negative_one_is_zero(base, exponent, expected):
    assert score(binary("power", base, exponent)) == expected  # 1.5**2 = 2.25


@pytest.mark.sweep
def test_a_huge_exponent_is_refused_when_the_result_is_too_large_and_stays_fast():
    with pytest.raises(NodeError, match="too large"):
        score(binary("power", "2", "1000000000000000000"))
    assert score(binary("power", "2", "30")) == 2**30
    assert score(binary("power", "1", "1000000000000000000")) == 1


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("index", "expected"), [("-1", 5), ("0", 5), ("1", 3), ("1.7", 3), ("3", 0), ("99", 0)]
)
def test_lookup_floors_and_clamps_the_index(index, expected):
    b = GraphBuilder("line", "t")
    numbers(b, i=index)
    b.add("x", "lookup", values=["5", 3, "1", "0"])
    b.link("i.value", "x.index")
    assert score(scored(b, "x")) == expected


@pytest.mark.parametrize(
    ("op", "if_less", "if_equal", "if_greater"),
    [
        ("gt", False, False, True),
        ("gte", False, True, True),
        ("lt", True, False, False),
        ("lte", True, True, False),
        ("eq", False, True, False),
    ],
)
def test_compare_ops(op, if_less, if_equal, if_greater):
    # Each operator answers the three orderings differently from every other one.
    for a, expected in (("1", if_less), ("2", if_equal), ("3", if_greater)):
        assert compared(op, a, "2") == expected


def compared(op, a, c):
    b = GraphBuilder("line", "t")
    numbers(b, a=a, c=c, ten="10", zero="0")
    b.add("cmp", "compare", op=op)
    b.add("pick", "if")
    b.link("a.value", "cmp.a")
    b.link("c.value", "cmp.b")
    b.link("cmp.result", "pick.condition")
    b.link("ten.value", "pick.then")
    b.link("zero.value", "pick.else")
    return score(scored(b, "pick")) == 10


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("kind", "run", "expected"),
    [
        ("and", {"a": True, "b": True}, True),
        ("and", {"a": True, "b": False}, False),
        ("or", {"a": False, "b": True}, True),
        ("or", {"a": False, "b": False}, False),
    ],
)
def test_and_or(kind, run, expected):
    b = GraphBuilder("line", "t")
    b.add("a", "tick")
    b.add("b", "tick")
    numbers(b, ten="10", zero="0")
    b.add("g", kind)
    b.many(["a.value", "b.value"], "g.inputs")
    b.add("pick", "if")
    b.link("g.result", "pick.condition")
    b.link("ten.value", "pick.then")
    b.link("zero.value", "pick.else")
    assert score(scored(b, "pick"), run) == (10 if expected else 0)


def test_and_of_nothing_is_yes_or_of_nothing_is_no_and_not_flips():
    b = GraphBuilder("line", "t")
    numbers(b, ten="10", zero="0")
    for kind in ("and", "or"):
        b.add(kind, kind)
    b.add("not_or", "not")
    b.link("or.result", "not_or.in")
    b.add("sum_if", "add")
    for name, cond in (("p", "and.result"), ("q", "or.result"), ("r", "not_or.result")):
        b.add(name, "if")
        b.link(cond, f"{name}.condition")
        b.link("ten.value", f"{name}.then")
        b.link("zero.value", f"{name}.else")
        b.link(f"{name}.out", "sum_if.terms")
    assert score(scored(b, "sum_if")) == 20  # and: yes, or: no, not(or): yes


def _rows_graph(*, kind="number", q="q"):
    b = GraphBuilder("line", "t")
    b.add(
        "l",
        "list",
        fields=[
            {"key": "ok", "label": "Done", "kind": "tick"},
            {"key": "q", "label": "Q", "kind": "number"},
            {"key": "n", "label": "N", "kind": "count"},
            {"key": "kind", "label": "Kind", "kind": "choice",
             "options": [{"key": "live", "label": "Live"}, {"key": "dead", "label": "Dead"}]},
        ],
    )  # fmt: skip
    return b


RUN = {
    "l": [
        {"ok": True, "q": 3, "kind": "live"},
        {"ok": False, "q": 4, "kind": "dead"},
        {"ok": True, "q": 5, "kind": "live"},
        {"ok": True, "q": 6, "kind": "live"},
    ]
}


@pytest.mark.sweep
def test_sum_product_and_count_yes_reduce_a_column():
    b = _rows_graph()
    b.add("s", "sum")
    b.add("p", "product")
    b.add("c", "count_yes")
    b.add("live", "count_yes")
    b.link("l.q", "s.in")
    b.link("l.q", "p.in")
    b.link("l.ok", "c.in")
    b.link("l.kind.live", "live.in")
    b.add("all", "add")
    b.many(["s.out", "p.out", "c.out", "live.out"], "all.terms")
    result = evaluate(scored(b, "all").graph, RUN)
    assert result.score == 18 + 360 + 3 + 3


@pytest.mark.sweep
def test_running_count_and_running_sum_count_only_the_earlier_rows():
    b = _rows_graph()
    b.add("rc", "running_count")
    b.add("rs", "running_sum")
    b.link("l.ok", "rc.in")
    b.link("l.q", "rs.in")
    b.add("srun", "sum")
    b.add("sq", "sum")
    b.link("rc.out", "srun.in")
    b.link("rs.out", "sq.in")
    b.add("both", "add")
    b.many(["srun.out", "sq.out"], "both.terms")
    # running count of ok = 0, 1, 1, 2; running sum of q = 0, 3, 7, 12
    assert score(scored(b, "both"), RUN) == 4 + 22


@pytest.mark.sweep
def test_a_scalar_broadcasts_over_a_column():
    b = _rows_graph()
    numbers(b, ten="10")
    b.add("plus", "add")
    b.many(["l.q", "ten.value"], "plus.terms")
    b.add("s", "sum")
    b.link("plus.out", "s.in")
    assert score(scored(b, "s"), RUN) == 18 + 40


def test_two_columns_of_different_lists_are_an_error_naming_the_node():
    b = _rows_graph()
    b.add("m", "list", fields=[{"key": "q", "label": "Q", "kind": "number"}])
    b.add("plus", "add", "Mixed")
    b.many(["l.q", "m.q"], "plus.terms")
    b.add("s", "sum")
    b.link("plus.out", "s.in")
    with pytest.raises(NodeError, match="Mixed") as caught:
        score(scored(b, "s"), {"l": [{"q": 1}], "m": [{"q": 1}]})
    assert caught.value.node_id == "plus"


@pytest.mark.sweep
def test_a_reducer_fed_one_value_names_itself():
    b = GraphBuilder("line", "t")
    numbers(b, a="1")
    b.add("s", "sum", "Total")
    b.link("a.value", "s.in")
    with pytest.raises(NodeError, match="Total") as caught:
        score(scored(b, "s"))
    assert caught.value.node_id == "s"


def test_a_column_reaching_final_is_a_node_error():
    b = _rows_graph()
    b.link("l.q", "final.score")
    with pytest.raises(NodeError) as caught:
        score(b, RUN)
    assert caught.value.node_id == "final"


@pytest.mark.sweep
def test_an_empty_list_has_no_rows():
    b = _rows_graph()
    numbers(b, one="1")
    b.add("s", "sum")
    b.add("p", "product")
    b.link("l.q", "s.in")
    b.link("l.q", "p.in")
    b.add("t", "add")
    b.many(["s.out", "p.out"], "t.terms")
    assert score(scored(b, "t"), {"l": []}) == 1  # sum 0 + product 1
    assert score(scored(b, "t"), {}) == 1


@pytest.mark.sweep
def test_unbound_inputs_use_their_defaults():
    b = GraphBuilder("line", "t")
    b.add("t", "tick")
    b.add("c", "count")
    b.add("ts", "ticks")
    b.add("cp", "capped")
    numbers(b, ten="10", zero="0")
    b.add("pick", "if")
    b.link("t.value", "pick.condition")
    b.link("ten.value", "pick.then")
    b.link("zero.value", "pick.else")
    b.add("all", "add")
    b.many(["pick.out", "c.count", "ts.ticked", "cp.count"], "all.terms")
    assert score(scored(b, "all")) == 0


@pytest.mark.sweep
def test_an_unrecorded_time_is_none_at_final_and_zero_elsewhere():
    b = GraphBuilder("line", "t")
    b.add("tm", "time")
    b.link("tm.time", "final.time")
    numbers(b, five="5")
    b.add("plus", "add")
    b.many(["tm.time", "five.value"], "plus.terms")
    scored(b, "plus")
    assert evaluate(b.graph, {}).time_seconds is None
    assert evaluate(b.graph, {}).score == 5
    ran = evaluate(b.graph, {"tm": 90})
    assert (ran.time_seconds, ran.score) == (90, 95)


@pytest.mark.sweep
def test_time_limit_and_input_settings():
    b = GraphBuilder("line", "t")
    b.add("tm", "time", limit=60)
    b.add("c", "count", min=2, max=5)
    b.add("ts", "ticks")
    b.add("cp", "capped", max=2)
    b.link("tm.time", "final.time")
    b.add("all", "add")
    b.many(["c.count", "ts.ticked", "cp.count"], "all.terms")
    scored(b, "all")
    run = {"tm": 100, "c": 9, "ts": [{"done": True}, {"done": True}, {"done": False}], "cp": 7}
    result = evaluate(b.graph, run)
    assert (result.time_seconds, result.score) == (60, 5 + 2 + 2)
    assert evaluate(b.graph, {"c": 0}).score == 2


@pytest.mark.sweep
def test_final_raw_defaults_to_the_score():
    b = GraphBuilder("line", "t")
    numbers(b, a="4", c="9")
    b.link("a.value", "final.score")
    assert evaluate(b.graph, {}).raw_score == 4
    b.link("c.value", "final.raw")
    assert evaluate(b.graph, {}).raw_score == 9


@pytest.mark.sweep
def test_list_columns_follow_the_fields_and_a_missing_cell_is_zero_or_no():
    b = _rows_graph()
    b.add("s", "sum")
    b.add("c", "count_yes")
    b.link("l.n", "s.in")
    b.link("l.kind.dead", "c.in")
    b.add("t", "add")
    b.many(["s.out", "c.out"], "t.terms")
    run = {"l": [{"n": 2}, {"kind": "dead", "n": 3}, "junk", None]}
    assert score(scored(b, "t"), run) == 5 + 1


@pytest.mark.parametrize(
    "junk",
    [None, "x", 5, 1.5, float("inf"), [], {}, [None, 3, "a"], {"l": 5}, [{"q": "zz", "ok": "no"}]],
)
def test_junk_run_values_never_raise(junk):
    b = _rows_graph()
    b.add("t", "tick")
    b.add("c", "count")
    b.add("ts", "ticks")
    b.add("tm", "time")
    b.add("s", "sum")
    b.link("l.q", "s.in")
    b.add("all", "add")
    b.many(["s.out", "c.count", "ts.ticked"], "all.terms")
    b.link("tm.time", "final.time")
    scored(b, "all")
    evaluate(b.graph, {"l": junk, "t": junk, "c": junk, "ts": junk, "tm": junk})


@pytest.mark.sweep
def test_the_breakdown_lists_scalar_non_zero_calculations_in_order():
    b = _rows_graph()
    numbers(b, two="2", zero="0")
    b.add("s", "sum", "Total")
    b.link("l.q", "s.in")
    b.add("rc", "running_count")
    b.link("l.ok", "rc.in")
    b.add("big", "compare", op="gt")
    b.link("s.out", "big.a")
    b.link("two.value", "big.b")
    b.add("none", "add", "Nothing")
    b.many(["zero.value", "zero.value"], "none.terms")
    b.add("t", "add", "All")
    b.many(["s.out", "none.out"], "t.terms")
    result = evaluate(scored(b, "t").graph, RUN)
    assert [(e["node"], e["value"], e["kind"]) for e in result.breakdown] == [
        ("s", 18, "number"),
        ("t", 18, "number"),
    ]


def test_a_node_of_an_unknown_type_is_skipped_and_a_loop_is_an_error():
    g = GraphBuilder("line", "t").graph
    g["nodes"].append({"id": "m", "type": "magic", "settings": {}})
    assert evaluate(g, {}).score == 0
    b = GraphBuilder("line", "t")
    b.add("a", "add")
    b.add("c", "add")
    b.link("a.out", "c.terms")
    b.link("c.out", "a.terms")
    with pytest.raises(NodeError, match="loop"):
        evaluate(b.graph, {})


@pytest.mark.sweep
def test_a_graph_of_another_version_is_refused():
    g = GraphBuilder("line", "t").graph
    g["version"] = model.VERSION - 1
    with pytest.raises(model.GraphFormatError):
        evaluate(g, {})


HUGE = 10**400


def _score(b, *rows):
    return evaluate(b.graph, {"l": list(rows)}).score


@pytest.mark.sweep
def test_a_count_field_is_held_between_its_lowest_and_highest():
    b = one_list({"key": "f", "kind": "count", "min": 2, "max": 5})
    # one row per value: 0 -> 2 (lowest), 3 stays, 9 -> 5 (highest), -4 -> 2 : 2 + 3 + 5 + 2
    assert _score(b, {"f": 0}, {"f": 3}, {"f": 9}, {"f": -4}) == 12


@pytest.mark.sweep
def test_a_count_field_with_an_empty_bound_is_open_on_that_side():
    b = one_list({"key": "f", "kind": "count", "max": 5})
    assert _score(b, {"f": -7}, {"f": 9}) == -7 + 5
    b = one_list({"key": "f", "kind": "count", "min": 1})
    assert _score(b, {"f": 0}, {"f": 9}) == 1 + 9


@pytest.mark.sweep
def test_a_number_field_with_a_lowest_is_raised_to_it():
    b = one_list({"key": "f", "kind": "number", "min": 1})
    assert _score(b, {"f": 0}, {"f": 4}) == 1 + 4


@pytest.mark.sweep
def test_a_capped_field_keeps_its_floor_of_0_and_its_highest():
    b = one_list({"key": "f", "kind": "capped", "min": -3, "max": 4})
    assert _score(b, {"f": -2}, {"f": 2}, {"f": 9}) == 0 + 2 + 4


@pytest.mark.sweep
@pytest.mark.parametrize("bound", [{"field": "allowed"}, 2.5, "3", [3], True])
def test_a_stored_bound_that_is_not_a_whole_number_is_open_when_scoring(bound):
    b = one_list(
        {"key": "f", "kind": "capped", "max": bound, "min": bound},
        {"key": "allowed", "kind": "count"},
    )
    assert _score(b, {"f": 5, "allowed": 2}, {"f": 4}) == 5 + 4


@pytest.mark.sweep
def test_a_bound_above_int_max_is_held_to_it_when_scoring():
    b = one_list({"key": "f", "kind": "count", "min": -HUGE, "max": HUGE})
    assert _score(b, {"f": 7}) == 7


@pytest.mark.sweep
def test_a_forged_bound_clamps_when_scoring():
    b = GraphBuilder("line", "Clamp")
    b.add("c", "count", max=HUGE, min=-HUGE)
    b.add("t", "time", limit=HUGE)
    b.link("c.count", "final.score")
    b.link("t.time", "final.time")
    result = evaluate(b.graph, {"c": 7, "t": 12})
    assert (result.score, result.time_seconds) == (7, 12)
    set_node(b.graph, "c", max=-HUGE, min=None)
    assert evaluate(b.graph, {"c": 7}).score == -INT_MAX


@pytest.mark.sweep
def test_a_number_of_zero_is_zero_not_missing_and_makes_the_score_zero():
    assert NODE_FUNCS["number"]({"value": "0"}, {}, None)["value"] == 0
    b = GraphBuilder("line", "Zero")
    b.add("five", "number", value="5")
    b.add("zero", "number", value="0")
    b.add("times", "multiply")
    b.add("round", "round")
    b.link("five.value", "times.factors")
    b.link("zero.value", "times.factors")
    b.link("times.out", "round.in")
    b.link("round.out", "final.score")
    assert check(b.graph) == [] and evaluate(b.graph, {}).score == 0
    changed, found = read_settings(model.node(b.graph, "zero"), {"value": "0.0"})
    assert found == {} and changed["settings"]["value"] == "0"


@pytest.mark.sweep
def test_a_time_limit_of_zero_is_a_limit():
    assert NODE_FUNCS["time"]({"limit": 0}, {}, 50)["time"] == 0
    assert NODE_FUNCS["time"]({"limit": None}, {}, 50)["time"] == 50


@pytest.mark.sweep
def test_an_empty_lowest_on_a_count_is_no_lowest():
    from core.rule_graph.evaluate import evaluate

    b = GraphBuilder("line", "Count")
    b.add("n", "count", "N", min=None, max=None)
    b.link("n.count", "final.score")
    assert evaluate(b.graph, {"n": -50}).score == -50
    b.add("m", "count", "M", min=-1000, max=None)
    set_node(b.graph, "n", min=0)
    assert evaluate(b.graph, {"n": -50}).score == 0
