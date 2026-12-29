import json
from fractions import Fraction

import pytest

from core.rule_graph.evaluate import NodeError, evaluate, from_json, to_json
from rescue.tests.graph_builder import GraphBuilder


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


def score(b, run=None, **kw):
    return evaluate(b.graph, run or {}, **kw).score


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
        score(b, run, strict=True)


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


def test_a_column_reaching_final_is_a_node_error():
    b = _rows_graph()
    b.link("l.q", "final.score")
    with pytest.raises(NodeError) as caught:
        score(b, RUN)
    assert caught.value.node_id == "final"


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


HUGE = 10**400
