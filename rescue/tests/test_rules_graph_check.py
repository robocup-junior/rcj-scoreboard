from unittest import mock

import pytest

from core.rule_graph import model
from core.rule_graph.check import analyse, check, errors, port_kinds
from core.rule_graph.units import INT_MAX
from rescue.tests.graph_builder import GraphBuilder, one_list


def valid():
    b = GraphBuilder("line", "T")
    b.add("exit", "tick", "Exit", binds="line.exit")
    b.add("five", "number", "Five", value="5")
    b.add("zero", "number", "Zero", value="0")
    b.add("if_exit", "if", "Only if exit")
    b.link("exit.value", "if_exit.condition")
    b.link("five.value", "if_exit.then")
    b.link("zero.value", "if_exit.else")
    b.link("if_exit.out", "final.score")
    return b


def problems(graph, code):
    return [p for p in check(graph) if p.code == code]


def one(graph, code):
    found = problems(graph, code)
    assert len(found) == 1, [p.as_json() for p in check(graph)]
    return found[0]


def test_unknown_type_and_duplicate_id():
    g = valid().graph
    g["nodes"].append({"id": "mystery", "type": "magic", "settings": {}})
    g["nodes"].append({"id": "five", "type": "number", "settings": {}})
    assert one(g, "unknown-type").nodes == ["mystery"]
    assert one(g, "duplicate-id").nodes == ["five"]


def test_port_missing_and_direction():
    g = valid().graph
    g["links"].append(
        {
            "id": "gone",
            "from": {"node": "five", "port": "nope"},
            "to": {"node": "final", "port": "raw"},
        }
    )
    g["links"].append(
        {
            "id": "back",
            "from": {"node": "final", "port": "score"},
            "to": {"node": "five", "port": "value"},
        }
    )
    assert one(g, "port-missing").links == ["gone"]
    p = one(g, "direction")
    assert p.links == ["back"] and set(p.nodes) == {"final", "five"}


def test_type_mismatch_names_both_nodes_the_link_and_the_in_port():
    b = valid()
    b.add("t", "tick", "Switch")
    b.link("t.value", "final.raw")
    p = one(b.graph, "type-mismatch")
    assert set(p.nodes) == {"t", "final"}
    assert p.links == [b.graph["links"][-1]["id"]]
    assert p.field == "port:raw"
    assert "Switch" in p.message and "Final score" in p.message


def test_cycle():
    b = GraphBuilder("line", "T")
    b.add("a", "round", "A")
    b.add("b", "round", "B")
    b.link("a.out", "b.in")
    b.link("b.out", "a.in")
    b.link("b.out", "final.score")
    assert {"a", "b"} <= set(one(b.graph, "cycle").nodes)


def test_capped_needs_a_highest_value():
    b = GraphBuilder("line", "T")
    b.add("cap", "capped", "Attempts", max=0, binds="line.lops_total")
    b.link("cap.count", "final.score")
    p = one(b.graph, "capped-max")
    assert (p.nodes, p.field) == (["cap"], "max")


# Numbers, settings -------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [["1"], 1.5, True, {"a": 1}])
def test_a_number_of_the_wrong_kind_is_a_setting_type_error(value):
    b = GraphBuilder("line", "T")
    b.add("n", "number", value=value)
    b.link("n.value", "final.score")
    assert one(b.graph, "setting-type").field == "value"


def _lookup(values):
    b = GraphBuilder("line", "T")
    b.add("i", "count")
    b.add("x", "lookup", "Points by try", values=values)
    b.link("i.count", "x.index")
    b.link("x.out", "final.score")
    return b.graph


def test_a_lookup_needs_numbers():
    assert errors(check(_lookup(["5", 3, "0"]))) == []
    p = one(_lookup([]), "lookup-empty")
    assert (p.nodes, p.field) == (["x"], "values")
    p = one(_lookup(["5", "many"]), "setting-type")
    assert p.field == "values" and "many" in p.message
    assert one(_lookup("5"), "setting-type").field == "values"
    assert one(_lookup([1.5]), "setting-type").field == "values"


def test_list_fields_must_be_well_formed():
    def graph(fields):
        b = GraphBuilder("line", "T")
        b.add("l", "list", "Rows", fields=fields)
        b.add("c", "count_yes")
        b.link("l.ok", "c.in")
        b.link("c.out", "final.score")
        return b.graph

    good = [{"key": "ok", "label": "Ok", "kind": "tick"}]
    assert errors(check(graph(good))) == []
    for bad in (
        [*good, {"key": "ok", "kind": "tick"}],
        [*good, {"key": "", "kind": "tick"}],
        [*good, {"key": "x", "kind": "table"}],
        [*good, {"key": "k", "kind": "choice"}],
        [*good, {"key": "k", "kind": "choice", "options": [{"key": "a"}, {"key": "a"}]}],
        [*good, "text"],
    ):
        assert any(p.code == "setting-type" and p.field == "fields" for p in check(graph(bad))), bad
    broken = graph(good)
    broken["nodes"][1]["settings"]["fields"] = "x"
    assert one(broken, "setting-type").field == "fields"


# Shapes and fractions ----------------------------------------------------------------------------


def _rows(*extra_fields):
    b = GraphBuilder("line", "T")
    fields = [
        {"key": "ok", "label": "Ok", "kind": "tick"},
        {"key": "q", "label": "Q", "kind": "number"},
        *extra_fields,
    ]
    b.add("l", "list", "Rows", fields=fields)
    return b


def test_columns_of_two_lists_cannot_be_combined():
    b = _rows()
    b.add("m", "list", "Other", fields=[{"key": "q", "label": "Q", "kind": "number"}])
    b.add("plus", "add", "Mixed")
    b.many(["l.q", "m.q"], "plus.terms")
    b.add("s", "sum")
    b.link("plus.out", "s.in")
    b.link("s.out", "final.score")
    p = one(b.graph, "column-mismatch")
    assert p.nodes[0] == "plus" and {"l", "m"} <= set(p.nodes)


def _scaled(*, rounding, value="1.5"):
    b = GraphBuilder("line", "T")
    b.add("five", "number", value="5")
    b.add("f", "number", value=value)
    b.add("m", "multiply", "Multiply")
    b.many(["five.value", "f.value"], "m.factors")
    if rounding:
        b.add("r", "round")
        b.link("m.out", "r.in")
        b.link("r.out", "final.score")
    else:
        b.link("m.out", "final.score")
    return b


def test_a_whole_decimal_is_not_a_fraction_but_divide_is():
    assert errors(check(_scaled(rounding=False, value="2.0").graph)) == []
    b = GraphBuilder("line", "T")
    b.add("a", "count")
    b.add("two", "number", value="2")
    b.add("d", "divide")
    b.link("a.count", "d.a")
    b.link("two.value", "d.b")
    b.link("d.out", "final.score")
    assert one(b.graph, "fraction-at-final").nodes == ["final", "d"]


def _divide(divisor_value):
    b = GraphBuilder("line", "T")
    b.add("a", "count")
    b.add("z", "number", "Nothing", value=divisor_value)
    b.add("d", "divide", "Share")
    b.add("r", "round")
    b.link("a.count", "d.a")
    b.link("z.value", "d.b")
    b.link("d.out", "r.in")
    b.link("r.out", "final.score")
    return b.graph


def test_dividing_by_a_constant_zero_is_refused():
    p = one(_divide("0.0"), "divide-by-zero")
    assert (set(p.nodes), p.field) == ({"d", "z"}, "port:b") and "Share" in p.message
    assert errors(check(_divide("2"))) == []


def test_the_exponent_may_not_be_a_fraction():
    def power(exponent):
        b = GraphBuilder("line", "T")
        b.add("base", "number", value="2")
        b.add("e", "number", value=exponent)
        b.add("p", "power", "Growth")
        b.link("base.value", "p.base")
        b.link("e.value", "p.exponent")
        b.link("p.out", "final.score")
        return b.graph

    assert errors(check(power("3"))) == []
    p = one(power("2.5"), "exponent-fraction")
    assert (p.nodes, p.field) == (["p"], "port:exponent")
    assert "Growth" in p.message


HUGE = 10**400


def _huge_node(kind, key, value):
    b = GraphBuilder("line", "Forged")
    b.add("n", kind, **{key: value})
    return b.graph


CASES = [("count", "max"), ("count", "min"), ("capped", "max"), ("time", "limit")]


@pytest.mark.parametrize("bound", [{"field": "allowed"}, 2.5, "3", [3], True])
@pytest.mark.parametrize("which", ["min", "max"])
def test_the_check_refuses_a_field_bound_that_is_not_a_whole_number(bound, which):
    graph = one_list({"key": "f", "kind": "count", which: bound}).graph
    found = [p for p in check(graph) if p.code == "setting-type" and p.nodes == ["l"]]
    assert len(found) == 1 and found[0].field == "fields"
    assert "“List”" in found[0].message or "field “f”" in found[0].message
    assert "must be a whole number" in found[0].message


@pytest.mark.parametrize(("kind", "key"), CASES)
def test_the_check_names_the_node_and_the_setting_of_a_number_above_int_max(kind, key):
    graph = _huge_node(kind, key, HUGE)
    problems = [p for p in check(graph) if p.code == "setting-type" and p.nodes == ["n"]]
    assert len(problems) == 1 and problems[0].field == key
    assert f"must be between -{INT_MAX} and {INT_MAX}" in problems[0].message
    assert "“" in problems[0].message  # names the node and the setting


def test_the_check_refuses_a_list_field_bound_above_int_max():
    graph = one_list({"key": "f", "kind": "count", "max": HUGE}).graph
    messages = [p.message for p in check(graph) if p.code == "setting-type"]
    assert any("field “f”" in m and "Highest" in m for m in messages)


def test_a_graph_holding_infinity_that_got_past_the_parser_names_the_node_or_is_a_format_problem():
    b = GraphBuilder("line", "Inf")
    b.add("c", "count", unknown=float("inf"))
    b.add("d", "count", pos={"x": float("-inf"), "y": 0})
    named = [p for p in check(b.graph) if "not finite" in p.message]
    assert sorted(p.nodes[0] for p in named) == ["c", "d"]
    b.link("c.count", "final.score", weight=float("nan"))
    assert [p.code for p in check(b.graph)] == ["format"]


def _wide(fields, links):
    node = {
        "id": "L",
        "type": "list",
        "label": "L",
        "settings": {"fields": [{"key": f"f{i}", "kind": "number"} for i in range(fields)]},
    }
    final = {"id": "final", "type": "final", "label": "F", "settings": {}}
    wires = [
        {"id": f"w{i}", "type": "number", "from": {"node": "L", "port": f"f{i}"},
         "to": {"node": "final", "port": "score"}}
        for i in range(links)
    ]  # fmt: skip
    return {"format": model.FORMAT, "version": model.VERSION, "name": "w", "league": "line",
            "nodes": [node, final], "links": wires}  # fmt: skip


@pytest.mark.parametrize("fields, links", [(4000, 400), (30000, 1199)])
def test_the_check_computes_each_nodes_ports_once_and_refuses_a_huge_list(fields, links):
    graph = _wide(fields, links)
    with mock.patch("core.rule_graph.check.ports_of", wraps=check.__globals__["ports_of"]) as spy:
        found = check(graph)
    assert spy.call_count <= 2 * len(graph["nodes"])
    assert any(p.code == "too-many-fields" for p in found)


def _kinds(b):
    return port_kinds(b.graph, analyse(b.graph)[1])


FREE_CHAINS = {  # nodes that follow their inputs, wired between a source and a reducer or the Final score
    "add-compare-count": (
        [("p", "add"), ("c", "compare"), ("y", "count_yes")],
        ["p.out > c.a", "c.result > y.in"],
    ),
    "subtract-if-sum": (
        [("s", "subtract"), ("i", "if"), ("t", "sum")],
        ["s.out > i.then", "i.out > t.in"],
    ),
    "add-round-final": ([("p", "add"), ("r", "round")], ["p.out > r.in", "r.out > final.score"]),
    "column-running-add-sum": (
        [("rs", "running_sum"), ("p", "add"), ("t", "sum")],
        ["l.q > rs.in", "rs.out > p.terms", "p.out > t.in"],
    ),
    "compare-and-not-count": (
        [("c", "compare"), ("a", "and"), ("n", "not"), ("y", "count_yes")],
        ["c.result > a.inputs", "a.result > n.in", "n.result > y.in"],
    ),
}


def _wired(nodes, links, order):
    b = _rows()
    for node_id, kind in nodes:
        b.add(node_id, kind)
    for i in order:
        a, z = links[i].split(" > ")
        b.link(a, z)
    return b


def test_add_into_compare_into_count_yes_keeps_every_port_open_to_a_column():
    nodes, links = FREE_CHAINS["add-compare-count"]
    k = _kinds(_wired(nodes, links, range(len(links))))
    both = ["number", "number_rows"]
    assert k["p"] == {"terms": both, "out": both}
    assert k["c"] == {"a": both, "b": both, "result": ["yesno_rows"]}  # Count yes needs a column
    assert k["y"] == {"in": ["yesno_rows"], "out": ["number"]}
