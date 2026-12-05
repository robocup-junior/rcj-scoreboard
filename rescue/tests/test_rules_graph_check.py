import random
import time

import pytest

from rescue.rules.graph import model
from rescue.rules.graph.check import check, errors
from rescue.tests.graph_builder import GraphBuilder


def valid():
    b = GraphBuilder("line", "T")
    b.add("exit", "tick", "Exit", binds="line.exit")
    b.add("five", "fixed", "Five", points=5)
    b.add("if_exit", "condition", "Only if exit")
    b.link("five.points", "if_exit.value")
    b.link("exit.value", "if_exit.if")
    b.link("if_exit.out", "final.score")
    return b


def problems(graph, code):
    return [p for p in check(graph) if p.code == code]


def one(graph, code):
    found = problems(graph, code)
    assert len(found) == 1, [p.as_json() for p in check(graph)]
    return found[0]


def test_a_valid_graph_has_no_problems():
    assert check(valid().graph) == []


@pytest.mark.parametrize(
    "garbage",
    [
        None,
        5,
        [],
        {},
        {"format": model.FORMAT, "version": 2, "nodes": [], "links": []},
        {"format": model.FORMAT, "version": 1, "nodes": {}, "links": []},
        {"format": model.FORMAT, "version": 1, "nodes": [{}, {"id": "a"}, {"id": ["x"], "type": []}], "links": [{}]},
        {
            "format": model.FORMAT, "version": 1,
            "nodes": [{"id": "final", "type": "final", "settings": None}, {"id": "t", "type": "table", "settings": 5, "label": 3}],
            "links": [
                {"id": "x", "from": {"node": "nope", "port": "p"}, "to": {"node": "final", "port": "score"}},
                {"id": "y", "from": None, "to": 7},
                {"id": "z", "from": {"node": "t", "port": 1}, "to": {"node": "final", "port": "score"}},
                {"id": "w", "from": {"node": "t", "port": "points"}, "to": {"node": "final", "port": "score"}},
            ],
        },
    ],
)  # fmt: skip
def test_the_check_never_raises_on_garbage(garbage):
    assert all(p.as_json()["message"] for p in check(garbage))


def test_the_check_never_raises_on_a_5000_node_random_graph():
    rng = random.Random(1)
    types = ["fixed", "sum", "multiply", "floor", "tick", "table", "pointsPer", "final"]
    nodes = [{"id": f"n{i}", "type": rng.choice(types), "settings": {}} for i in range(5000)]
    ports = ["points", "out", "in", "terms", "score", "value", "count", "factors"]
    links = [
        {
            "id": f"l{i}",
            "from": {"node": f"n{rng.randrange(5000)}", "port": rng.choice(ports)},
            "to": {"node": f"n{rng.randrange(5000)}", "port": rng.choice(ports)},
        }
        for i in range(5000)
    ]
    graph = {"format": model.FORMAT, "version": 1, "nodes": nodes, "links": links}
    started = time.perf_counter()
    assert errors(check(graph))
    assert time.perf_counter() - started < 1


def test_a_deep_chain_does_not_overflow_the_stack():
    b = GraphBuilder("line", "T")
    b.add("n0", "fixed")
    for i in range(1, 3000):
        b.add(f"n{i}", "floor")
        b.link(f"n{i - 1}.points" if i == 1 else f"n{i - 1}.out", f"n{i}.in")
    b.link("n2999.out", "final.score")
    assert errors(check(b.graph)) == []


def test_format_error_is_one_problem():
    (p,) = check({"format": "other"})
    assert (p.level, p.code) == ("error", "format")


def test_unknown_type_and_duplicate_id():
    g = valid().graph
    g["nodes"].append({"id": "mystery", "type": "magic", "settings": {}})
    g["nodes"].append({"id": "five", "type": "fixed", "settings": {}})
    assert one(g, "unknown-type").nodes == ["mystery"]
    assert one(g, "duplicate-id").nodes == ["five"]


@pytest.mark.parametrize("count", [0, 2])
def test_exactly_one_final(count):
    g = valid().graph
    g["nodes"] = [n for n in g["nodes"] if n["type"] != "final"]
    g["nodes"] += [{"id": f"f{i}", "type": "final", "settings": {}} for i in range(count)]
    assert one(g, "final-count").nodes == [f"f{i}" for i in range(count)]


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
            "to": {"node": "five", "port": "points"},
        }
    )
    assert one(g, "port-missing").links == ["gone"]
    p = one(g, "direction")
    assert p.links == ["back"] and set(p.nodes) == {"final", "five"}


def test_type_mismatch_names_both_nodes_the_link_and_the_in_port():
    b = valid()
    b.add("f", "factorConst", "Factor")
    b.link("f.factor", "final.raw")
    p = one(b.graph, "type-mismatch")
    assert set(p.nodes) == {"f", "final"}
    assert p.links == [b.graph["links"][-1]["id"]]
    assert p.field == "port:raw"
    assert "Factor" in p.message and "Final score" in p.message


def test_every_problem_with_a_field_names_node_and_field():
    b = GraphBuilder("line", "T")
    b.add("c", "pointsPer", "Per")
    b.link("c.points", "final.score")
    p = one(b.graph, "needs-input")
    assert p.nodes == ["c"] and p.field == "port:count"


def test_too_many_links_into_one_port():
    b = valid()
    b.add("six", "fixed", points=6)
    b.link("six.points", "if_exit.value")
    p = one(b.graph, "too-many")
    assert p.nodes == ["if_exit"] and p.field == "port:value" and len(p.links) == 2


def test_cycle():
    b = GraphBuilder("line", "T")
    b.add("a", "floor", "A")
    b.add("b", "floor", "B")
    b.link("a.out", "b.in")
    b.link("b.out", "a.in")
    b.link("b.out", "final.score")
    assert {"a", "b"} <= set(one(b.graph, "cycle").nodes)


def test_dangling_calculation_is_an_error():
    b = valid()
    b.add("lonely", "fixed", "Lonely")
    p = one(b.graph, "dangling")
    assert p.nodes == ["lonely"]


def test_an_input_nothing_scores_is_a_note_not_an_error():
    b = valid()
    b.add("spare", "tick", "Spare", binds="line.showed_up")
    p = one(b.graph, "unused-input")
    assert (p.level, p.nodes) == ("note", ["spare"])
    assert errors(check(b.graph)) == []


def test_an_input_without_binds_is_a_note():
    g = valid().graph
    g["nodes"][1]["binds"] = ""
    p = one(g, "no-binds")
    assert (p.level, p.nodes) == ("note", ["exit"])


def test_a_bind_on_a_calculation_node_is_cleared_with_a_note_and_the_graph_is_untouched():
    g = valid().graph
    five = next(n for n in g["nodes"] if n["id"] == "five")
    five["binds"] = "line.exit"
    p = one(g, "bind-cleared")
    assert (p.level, p.nodes) == ("note", ["five"]) and "Five" in p.message
    assert five["binds"] == "line.exit"


def _list_graph(**settings):
    b = GraphBuilder("line", "T")
    b.add(
        "rows", "list", "Rows", binds="line.victims",
        fields=[{"key": "kind", "label": "Kind", "kind": "choice"}, {"key": "n", "label": "N", "kind": "count"}],
    )  # fmt: skip
    settings = {"lookup": "category", "by": ["kind"], "table": {"live": 1}} | settings
    b.add("t", "table", "Table", **settings)
    b.link("rows.rows", "t.rows")
    b.link("t.points", "final.score")
    return b


def test_a_table_field_that_is_missing_or_of_the_wrong_kind():
    assert errors(check(_list_graph().graph)) == []
    missing = one(_list_graph(by=["gone"]).graph, "field-missing")
    assert (set(missing.nodes), missing.field) == ({"t", "rows"}, "by0")
    wrong = one(_list_graph(by=["n"]).graph, "field-kind")
    assert (set(wrong.nodes), wrong.field) == ({"t", "rows"}, "by0")


def test_an_empty_table():
    p = one(_list_graph(table={}).graph, "table-empty")
    assert (p.nodes, p.field) == (["t"], "table")


def test_floor_without_a_number():
    b = valid()
    b.add("fl", "floor", "Floor", value=None)
    b.link("five.points", "fl.in")
    b.link("fl.out", "final.raw")
    p = one(b.graph, "no-value")
    assert (p.nodes, p.field) == (["fl"], "value")


def test_capped_needs_a_highest_value():
    b = valid()
    b.add("cap", "capped", "Attempts", max=0, binds="line.lops_total")
    b.add("pp", "pointsPer", "Per")
    b.link("cap.count", "pp.count")
    b.link("pp.points", "final.raw")
    p = one(b.graph, "capped-max")
    assert (p.nodes, p.field) == (["cap"], "max")


def _scaled(*, rounding):
    b = GraphBuilder("line", "T")
    b.add("five", "fixed", points=5)
    b.add("f", "factorConst")
    b.add("m", "multiply", "Multiply")
    b.link("five.points", "m.points")
    b.link("f.factor", "m.factors")
    if rounding:
        b.add("r", "rounding")
        b.link("m.out", "r.in")
        b.link("r.out", "final.score")
    else:
        b.link("m.out", "final.score")
    return b


def test_a_fraction_reaching_final_without_rounding_is_refused_and_a_rounding_node_fixes_it():
    p = one(_scaled(rounding=False).graph, "fraction-at-final")
    assert (set(p.nodes), p.field) == ({"final", "m"}, "port:score")
    assert "rounding" in p.message
    assert errors(check(_scaled(rounding=True).graph)) == []


def test_the_raw_port_needs_rounding_too():
    b = _scaled(rounding=True)
    b.link("m.out", "final.raw")
    assert one(b.graph, "fraction-at-final").field == "port:raw"
