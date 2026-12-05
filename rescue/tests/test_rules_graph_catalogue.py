import pytest

from rescue.rules.graph import model
from rescue.rules.graph.catalogue import NODE_TYPES, can_connect, new_node, port_of, ports_of
from rescue.rules.graph.units import from_milli, to_milli

INPUTS = {"tick", "tickMap", "count", "capped", "list", "time"}
CALCS = {
    "fixed", "pointsPer", "table", "rowCount", "sum", "bonus", "deduction", "compare", "condition",
    "floor", "ceiling", "rounding", "factorConst", "factorCount", "factorList", "multiply",
}  # fmt: skip


def _end(text):
    node, port = text.split(".")
    return {"node": node, "port": port}


def _graph(*nodes, links=()):
    return {
        "format": model.FORMAT, "version": 1, "nodes": list(nodes),
        "links": [
            {"id": f"l{i}", "from": _end(a),
             "to": _end(b)}
            for i, (a, b) in enumerate(links)
        ],
    }  # fmt: skip


def test_the_catalogue_has_exactly_the_spec_node_types():
    assert set(NODE_TYPES) == INPUTS | CALCS | {"final"}
    assert {t for t, s in NODE_TYPES.items() if s.kind == "input"} == INPUTS
    assert {t for t, s in NODE_TYPES.items() if s.kind == "calc"} == CALCS


def test_final_has_score_raw_time_ports_with_the_spec_cardinality():
    ports = {p.id: p for p in ports_of(new_node("final", "f"))}
    assert {k: (p.min, p.max, p.dir) for k, p in ports.items()} == {
        "score": (1, 1, "in"), "raw": (0, 1, "in"), "time": (0, 1, "in"),
    }  # fmt: skip


def test_ports_follow_the_settings_that_retype_them():
    s = new_node("sum", "s")
    assert port_of(s, "terms").type == "points"
    s["settings"]["carries"] = "count"
    assert port_of(s, "terms").type == "count" and port_of(s, "out").type == "count"
    f = new_node("factorList", "f")
    assert port_of(f, "less").min == 0 and port_of(f, "needed").min == 0
    f["settings"]["lessMilli"] = 50
    f["settings"]["deadAfterLive"] = True
    assert port_of(f, "less").min == 1 and port_of(f, "needed").min == 1


def test_can_connect_refuses_each_wrong_wiring_with_a_sentence():
    g = _graph(
        new_node("tickMap", "a"), new_node("pointsPer", "p"), new_node("pointsPer", "q"),
        new_node("final", "f"), new_node("tick", "t"), new_node("rounding", "r1"), new_node("rounding", "r2"),
        links=[("a.ticked", "p.count"), ("p.points", "f.score"), ("r1.out", "r2.in")],
    )  # fmt: skip
    assert can_connect(g, "q", "points", "f", "raw") == (True, "")
    assert "does not exist" in can_connect(g, "q", "nope", "f", "raw")[1]
    assert "output" in can_connect(g, "f", "score", "q", "points")[1]
    assert "itself" in can_connect(g, "p", "points", "p", "count")[1]
    assert "matching types" in can_connect(g, "t", "value", "q", "count")[1]
    assert "takes at most" in can_connect(g, "q", "points", "f", "score")[1]
    assert can_connect(g, "q", "points", "f", "score", ignore_link="l1") == (True, "")
    assert "Already wired" in can_connect(g, "a", "ticked", "p", "count")[1]
    assert "loop" in can_connect(g, "r2", "out", "r1", "in")[1]


def test_read_refuses_a_higher_version_and_keeps_unknown_settings():
    g = model.empty_graph("line", "x")
    g["nodes"][0]["settings"] = {"future": 1}
    assert model.read(g)["nodes"][0]["settings"] == {"future": 1}
    g["version"] = 2
    with pytest.raises(model.GraphFormatError, match="version 2"):
        model.read(g)


@pytest.mark.parametrize(
    "bad",
    [None, [], {"format": "x"}, {"format": model.FORMAT, "version": 1, "nodes": "n", "links": []}],
)
def test_read_refuses_garbage(bad):
    with pytest.raises(model.GraphFormatError):
        model.read(bad)


def test_canonical_drops_pos_only():
    g = model.empty_graph("line", "x")
    c = model.canonical(g)
    assert "pos" in g["nodes"][0] and "pos" not in c["nodes"][0]
    assert {k: v for k, v in g["nodes"][0].items() if k != "pos"} == c["nodes"][0]


def test_to_milli_takes_three_decimals_and_refuses_four():
    assert to_milli("1.25") == 1250 and to_milli("1,5") == 1500
    assert from_milli(1250) == "1.25" and from_milli(2000) == "2"
    with pytest.raises(ValueError, match="3 decimals"):
        to_milli("1.2345")
    with pytest.raises(ValueError):
        to_milli("abc")


def test_normalize_binds_clears_a_bind_on_a_calculation_node():
    g = model.empty_graph("line", "x")
    g["nodes"].append(new_node("fixed", "n"))
    g["nodes"][-1]["binds"] = "line.exit"
    assert len(model.normalize_binds(g)) == 1 and g["nodes"][-1]["binds"] == ""
