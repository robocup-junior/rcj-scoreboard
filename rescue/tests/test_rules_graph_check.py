import itertools
import random
from unittest import mock

import pytest

from core.rule_graph import model
from core.rule_graph.catalogue import ports_of
from core.rule_graph.check import analyse, check, errors, port_kinds
from core.rule_graph.units import INT_MAX, MAX_ROWS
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


@pytest.mark.sweep
def test_a_valid_graph_has_no_problems():
    assert check(valid().graph) == []


@pytest.mark.sweep
@pytest.mark.parametrize(
    "garbage",
    [
        None,
        5,
        [],
        {},
        {"format": model.FORMAT, "version": 9, "nodes": [], "links": []},
        {"format": model.FORMAT, "version": 1, "nodes": {}, "links": []},
        {"format": model.FORMAT, "version": 1, "nodes": [{}, {"id": "a"}, {"id": ["x"], "type": []}], "links": [{}]},
        {
            "format": model.FORMAT, "version": 1,
            "nodes": [{"id": "final", "type": "final", "settings": None}, {"id": "t", "type": "list", "settings": 5, "label": 3}],
            "links": [
                {"id": "x", "from": {"node": "nope", "port": "p"}, "to": {"node": "final", "port": "score"}},
                {"id": "y", "from": None, "to": 7},
                {"id": "z", "from": {"node": "t", "port": 1}, "to": {"node": "final", "port": "score"}},
                {"id": "w", "from": {"node": "t", "port": "rows"}, "to": {"node": "final", "port": "score"}},
            ],
        },
    ],
)  # fmt: skip
def test_the_check_never_raises_on_garbage(garbage):
    assert all(p.as_json()["message"] for p in check(garbage))


@pytest.mark.sweep
def test_the_check_never_raises_on_a_5000_node_random_graph():
    rng = random.Random(1)
    types = ["number", "add", "round", "tick", "list", "sum", "if", "lookup", "divide", "final"]
    nodes = [{"id": f"n{i}", "type": rng.choice(types), "settings": {}} for i in range(5000)]
    ports = ["value", "out", "in", "terms", "score", "result", "a", "b", "condition", "rows"]
    links = [
        {
            "id": f"l{i}",
            "from": {"node": f"n{rng.randrange(5000)}", "port": rng.choice(ports)},
            "to": {"node": f"n{rng.randrange(5000)}", "port": rng.choice(ports)},
        }
        for i in range(5000)
    ]
    graph = {"format": model.FORMAT, "version": model.VERSION, "nodes": nodes, "links": links}
    assert errors(check(graph))


@pytest.mark.sweep
def test_a_deep_chain_does_not_overflow_the_stack():
    b = GraphBuilder("line", "T")
    b.add("n0", "number", value="1")
    for i in range(1, 3000):
        b.add(f"n{i}", "round")
        b.link(f"n{i - 1}.value" if i == 1 else f"n{i - 1}.out", f"n{i}.in")
    b.link("n2999.out", "final.score")
    assert errors(check(b.graph)) == []


@pytest.mark.sweep
def test_format_error_is_one_problem():
    (p,) = check({"format": "other"})
    assert (p.level, p.code) == ("error", "format")


def test_unknown_type_and_duplicate_id():
    g = valid().graph
    g["nodes"].append({"id": "mystery", "type": "magic", "settings": {}})
    g["nodes"].append({"id": "five", "type": "number", "settings": {}})
    assert one(g, "unknown-type").nodes == ["mystery"]
    assert one(g, "duplicate-id").nodes == ["five"]


@pytest.mark.sweep
@pytest.mark.parametrize("count", [0, 2])
def test_exactly_one_final(count):
    g = valid().graph
    g["nodes"] = [n for n in g["nodes"] if n["type"] != "final"]
    g["nodes"] += [{"id": f"f{i}", "type": "final", "settings": {}} for i in range(count)]
    assert one(g, "final-count").nodes == [f"f{i}" for i in range(count)]


@pytest.mark.sweep
def test_link_ending_nowhere():
    g = valid().graph
    g["links"].append(
        {
            "id": "bad",
            "from": {"node": "ghost", "port": "p"},
            "to": {"node": "final", "port": "raw"},
        }
    )
    assert one(g, "link-end").links == ["bad"]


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


@pytest.mark.sweep
def test_a_list_column_port_that_a_field_change_removed_is_port_missing():
    b = GraphBuilder("line", "T")
    b.add("l", "list", fields=[{"key": "q", "label": "Q", "kind": "number"}])
    b.add("s", "sum")
    b.link("l.q", "s.in")
    b.link("s.out", "final.score")
    assert errors(check(b.graph)) == []
    b.graph["nodes"][1]["settings"]["fields"] = []
    assert one(b.graph, "port-missing").nodes == ["l", "s"]


def test_type_mismatch_names_both_nodes_the_link_and_the_in_port():
    b = valid()
    b.add("t", "tick", "Switch")
    b.link("t.value", "final.raw")
    p = one(b.graph, "type-mismatch")
    assert set(p.nodes) == {"t", "final"}
    assert p.links == [b.graph["links"][-1]["id"]]
    assert p.field == "port:raw"
    assert "Switch" in p.message and "Final score" in p.message


@pytest.mark.sweep
def test_every_problem_with_a_field_names_node_and_field():
    b = GraphBuilder("line", "T")
    b.add("c", "round", "Round it")
    b.link("c.out", "final.score")
    p = one(b.graph, "needs-input")
    assert p.nodes == ["c"] and p.field == "port:in"


@pytest.mark.sweep
def test_min_and_max_need_two_values():
    b = GraphBuilder("line", "T")
    b.add("one", "number", value="1")
    b.add("lowest", "min", "Lowest")
    b.link("one.value", "lowest.values")
    b.link("lowest.out", "final.score")
    p = one(b.graph, "needs-input")
    assert (p.nodes, p.field) == (["lowest"], "port:values")


@pytest.mark.sweep
def test_too_many_links_into_one_port():
    b = valid()
    b.add("six", "number", value="6")
    b.link("six.value", "if_exit.then")
    p = one(b.graph, "too-many")
    assert p.nodes == ["if_exit"] and p.field == "port:then" and len(p.links) == 2


def test_cycle():
    b = GraphBuilder("line", "T")
    b.add("a", "round", "A")
    b.add("b", "round", "B")
    b.link("a.out", "b.in")
    b.link("b.out", "a.in")
    b.link("b.out", "final.score")
    assert {"a", "b"} <= set(one(b.graph, "cycle").nodes)


@pytest.mark.sweep
def test_dangling_calculation_is_an_error():
    b = valid()
    b.add("lonely", "number", "Lonely")
    p = one(b.graph, "dangling")
    assert p.nodes == ["lonely"]


@pytest.mark.sweep
def test_an_input_nothing_scores_is_a_note_not_an_error():
    b = valid()
    b.add("spare", "tick", "Spare", binds="line.showed_up")
    p = one(b.graph, "unused-input")
    assert (p.level, p.nodes) == ("note", ["spare"])
    assert errors(check(b.graph)) == []


@pytest.mark.sweep
def test_an_input_without_binds_is_a_note():
    g = valid().graph
    g["nodes"][1]["binds"] = ""
    p = one(g, "no-binds")
    assert (p.level, p.nodes) == ("note", ["exit"])
    assert (
        "is not linked to a field of the judge screen" in p.message
    )  # also what a duplicated input shows


@pytest.mark.sweep
def test_a_bind_on_a_calculation_node_is_cleared_with_a_note_and_the_graph_is_untouched():
    g = valid().graph
    five = next(n for n in g["nodes"] if n["id"] == "five")
    five["binds"] = "line.exit"
    p = one(g, "bind-cleared")
    assert (p.level, p.nodes) == ("note", ["five"]) and "Five" in p.message
    assert five["binds"] == "line.exit"


def test_capped_needs_a_highest_value():
    b = GraphBuilder("line", "T")
    b.add("cap", "capped", "Attempts", max=0, binds="line.lops_total")
    b.link("cap.count", "final.score")
    p = one(b.graph, "capped-max")
    assert (p.nodes, p.field) == (["cap"], "max")


# Numbers, settings -------------------------------------------------------------------------------


@pytest.mark.sweep
@pytest.mark.parametrize("value", [None, "", "  ", "abc", "1.2345678", "1e3"])
def test_a_number_needs_a_valid_decimal(value):
    b = GraphBuilder("line", "T")
    b.add("n", "number", "Bonus", value=value)
    b.link("n.value", "final.score")
    p = one(b.graph, "number-value")
    assert (p.nodes, p.field) == (["n"], "value") and "Bonus" in p.message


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


@pytest.mark.sweep
def test_a_compare_op_must_be_one_of_the_five():
    b = GraphBuilder("line", "T")
    b.add("a", "count")
    b.add("c", "compare", op="gte")
    b.link("a.count", "c.a")
    b.link("a.count", "c.b")
    b.add("one", "number", value="1")
    b.add("w", "if")
    b.link("c.result", "w.condition")
    b.link("one.value", "w.then")
    b.link("one.value", "w.else")
    b.link("w.out", "final.score")
    assert errors(check(b.graph)) == []
    b.graph["nodes"][2]["settings"]["op"] = "between"
    assert one(b.graph, "setting-type").field == "op"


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


@pytest.mark.sweep
def test_a_reducer_needs_a_column():
    b = GraphBuilder("line", "T")
    b.add("c", "count")
    b.add("s", "sum", "Total")
    b.link("c.count", "s.in")
    b.link("s.out", "final.score")
    p = one(b.graph, "needs-column")
    assert (p.nodes, p.field) == (["s"], "port:in")
    for kind in ("running_sum", "product"):
        b2 = GraphBuilder("line", "T")
        b2.add("c", "count")
        b2.add("s", kind)
        b2.link("c.count", "s.in")
        b2.link("s.out", "final.score")
        assert any(p.code == "needs-column" for p in check(b2.graph))


@pytest.mark.sweep
def test_a_column_survives_arithmetic_and_a_reducer_makes_it_one_value_again():
    b = _rows()
    b.add("ten", "number", value="10")
    b.add("plus", "add")
    b.many(["l.q", "ten.value"], "plus.terms")
    b.add("run", "running_sum")
    b.link("plus.out", "run.in")
    b.add("s", "sum")
    b.link("run.out", "s.in")
    b.link("s.out", "final.score")
    assert errors(check(b.graph)) == []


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


@pytest.mark.sweep
def test_a_column_at_final_is_refused_and_a_sum_fixes_it():
    b = _rows()
    b.link("l.q", "final.score")
    p = one(b.graph, "column-at-final")
    assert (set(p.nodes), p.field) == ({"final", "l"}, "port:score") and "Sum" in p.message
    b2 = _rows()
    b2.add("s", "sum")
    b2.link("l.q", "s.in")
    b2.link("s.out", "final.score")
    assert errors(check(b2.graph)) == []


@pytest.mark.sweep
def test_analyse_names_the_row_nodes_which_are_the_nodes_whose_output_is_a_value_per_row():
    b = _rows()
    b.add("plus", "add")
    b.add("s", "sum")
    b.add("five", "number", value="5")
    b.link("l.q", "plus.terms")
    b.link("plus.out", "s.in")
    b.link("s.out", "final.score")
    # a column stays a column through a calculation; a Sum makes it one value again
    assert set(analyse(b.graph)[1]) == {"l", "plus"}
    assert analyse("not a graph") == (check("not a graph"), [])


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


@pytest.mark.sweep
def test_a_fraction_reaching_final_without_round_is_refused_and_a_round_node_fixes_it():
    p = one(_scaled(rounding=False).graph, "fraction-at-final")
    assert (set(p.nodes), p.field) == ({"final", "m"}, "port:score")
    assert "Round" in p.message
    assert errors(check(_scaled(rounding=True).graph)) == []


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


@pytest.mark.sweep
def test_the_raw_port_needs_rounding_too():
    b = _scaled(rounding=True)
    b.link("m.out", "final.raw")
    assert one(b.graph, "fraction-at-final").field == "port:raw"


@pytest.mark.sweep
def test_a_fraction_travels_through_if_min_sum_and_lookup_but_not_through_compare_or_count_yes():
    # lookup with a decimal value, summed over rows
    b = _rows()
    b.add("x", "lookup", values=["0.5", "1"])
    b.link("l.q", "x.index")
    b.add("s", "sum")
    b.link("x.out", "s.in")
    b.link("s.out", "final.score")
    assert one(b.graph, "fraction-at-final").nodes == ["final", "s"]
    # compare of a fraction and count_yes are whole
    b = _rows()
    b.add("half", "number", value="0.5")
    b.add("c", "compare", op="gt")
    b.link("l.q", "c.a")
    b.link("half.value", "c.b")
    b.add("cy", "count_yes")
    b.link("c.result", "cy.in")
    b.link("cy.out", "final.score")
    assert errors(check(b.graph)) == []
    # if(cond, 0.5, 1)
    b = GraphBuilder("line", "T")
    b.add("t", "tick")
    b.add("half", "number", value="0.5")
    b.add("one", "number", value="1")
    b.add("w", "if")
    b.link("t.value", "w.condition")
    b.link("half.value", "w.then")
    b.link("one.value", "w.else")
    b.link("w.out", "final.score")
    assert one(b.graph, "fraction-at-final").nodes == ["final", "w"]


@pytest.mark.sweep
def test_a_time_may_not_be_a_column_but_a_fraction_is_fine_there():
    b = GraphBuilder("line", "T")
    b.add("half", "number", value="0.5")
    b.add("one", "number", value="1")
    b.link("one.value", "final.score")
    b.link("half.value", "final.time")
    assert errors(check(b.graph)) == []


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


@pytest.mark.sweep
def test_a_divisor_that_is_not_a_constant_is_not_refused_by_the_check():
    g = _divide("2")
    g["nodes"][1] = {"id": "z", "type": "count", "label": "Count", "settings": {}, "binds": ""}
    assert not problems(g, "divide-by-zero")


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


@pytest.mark.sweep
def test_int_max_itself_is_fine():
    assert not [p for p in check(_huge_node("count", "max", INT_MAX)) if p.code == "setting-type"]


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


@pytest.mark.sweep
def test_a_list_of_the_largest_size_has_no_too_many_fields_problem():
    assert not any(p.code == "too-many-fields" for p in check(_wide(MAX_ROWS, 3)))


def _kinds(b):
    return port_kinds(b.graph, analyse(b.graph)[1])


@pytest.mark.sweep
def test_port_kinds_start_with_everything_a_port_can_take_or_give():
    b = _rows()
    b.add("plus", "add")
    b.add("s", "sum")
    k = _kinds(b)
    assert k["plus"] == {"terms": ["number", "number_rows"], "out": ["number", "number_rows"]}
    assert k["s"]["in"] == ["number_rows"]
    assert k["s"]["out"] == ["number"]
    assert k["l"]["q"] == ["number_rows"] and k["l"]["ok"] == ["yesno_rows"]
    assert k["final"] == {"score": ["number"], "raw": ["number"], "time": ["number"]}


@pytest.mark.sweep
def test_a_column_into_add_leaves_its_output_numbers_per_row():
    b = _rows()
    b.add("plus", "add")
    b.link("l.q", "plus.terms")
    assert _kinds(b)["plus"]["out"] == ["number_rows"]


@pytest.mark.sweep
def test_add_into_final_leaves_the_inputs_of_add_one_number_and_so_on_upstream():
    b = _rows()
    b.add("plus", "add")
    b.add("minus", "subtract")
    b.link("minus.out", "plus.terms")
    b.link("plus.out", "final.score")
    k = _kinds(b)
    assert k["plus"]["terms"] == ["number"]
    assert k["minus"]["a"] == ["number"] and k["minus"]["out"] == [
        "number"
    ]  # narrowed through the chain
    assert k["plus"]["out"] == ["number"]


@pytest.mark.sweep
def test_a_full_input_fed_one_value_leaves_the_output_one_value():
    b = _rows()
    b.add("n", "number", value="2")
    b.add("r", "round")
    b.link("n.value", "r.in")
    assert _kinds(b)["r"] == {"in": ["number"], "out": ["number"]}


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


def _per_row(b, k, node_id, direction):
    """Can any port of this node on that side carry a column?"""
    ports = ports_of(model.node(b.graph, node_id))
    return any(x.endswith("_rows") for p in ports if p.dir == direction for x in k[node_id][p.id])


@pytest.mark.sweep
@pytest.mark.parametrize("name", FREE_CHAINS)
def test_the_ports_along_a_chain_of_free_nodes_agree_and_do_not_depend_on_the_wiring_order(name):
    """Every link joins two ports that share a kind, a node can give a column exactly when one of its inputs can
    take one, and no order of wiring the same links changes any port."""
    nodes, links = FREE_CHAINS[name]
    answers = []
    for order in itertools.permutations(range(len(links))):
        b = _wired(nodes, links, order)
        k = _kinds(b)
        answers.append(k)
        for link in b.graph["links"]:
            a, z = link["from"], link["to"]
            assert set(k[a["node"]][a["port"]]) & set(k[z["node"]][z["port"]]), (link, k)
        for node_id, kind in nodes:
            if kind in ("sum", "count_yes"):  # they turn a column into one value
                continue
            assert _per_row(b, k, node_id, "in") == _per_row(b, k, node_id, "out"), (
                node_id,
                k[node_id],
            )
    assert all(answer == answers[0] for answer in answers)


def test_add_into_compare_into_count_yes_keeps_every_port_open_to_a_column():
    nodes, links = FREE_CHAINS["add-compare-count"]
    k = _kinds(_wired(nodes, links, range(len(links))))
    both = ["number", "number_rows"]
    assert k["p"] == {"terms": both, "out": both}
    assert k["c"] == {"a": both, "b": both, "result": ["yesno_rows"]}  # Count yes needs a column
    assert k["y"] == {"in": ["yesno_rows"], "out": ["number"]}


@pytest.mark.sweep
def test_a_running_sum_with_nothing_wired_in_can_give_either_and_a_column_in_makes_it_rows():
    b = _rows()
    b.add("rs", "running_sum")
    assert _kinds(b)["rs"] == {"in": ["number_rows"], "out": ["number", "number_rows"]}
    b.link("l.q", "rs.in")
    assert _kinds(b)["rs"]["out"] == ["number_rows"] and "rs" in analyse(b.graph)[1]


@pytest.mark.sweep
def test_sum_takes_rows_only_and_gives_one_value():
    b = _rows()
    b.add("s", "sum")
    b.add("c", "count_yes")
    k = _kinds(b)
    assert k["s"]["in"] == ["number_rows"]
    assert k["c"]["in"] == ["yesno_rows"] and k["c"]["out"] == ["number"]
