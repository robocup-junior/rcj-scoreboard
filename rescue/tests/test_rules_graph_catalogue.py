import pytest

from core.rule_graph import model
from core.rule_graph.catalogue import (
    can_connect,
)
from core.rule_graph.units import parse_decimal
from rescue.tests.graph_builder import new_node

INPUTS = {"tick", "ticks", "count", "capped", "list", "time"}
CALCS = {
    "number", "add", "subtract", "multiply", "divide", "power", "min", "max", "round",
    "compare", "if", "and", "or", "not",
    "sum", "product", "count_yes", "running_count", "running_sum", "lookup",
}  # fmt: skip


def _end(text):
    node, port = text.split(".", 1)
    return {"node": node, "port": port}


def _graph(*nodes, links=()):
    return {
        "format": model.FORMAT, "version": model.VERSION, "nodes": list(nodes),
        "links": [{"id": f"l{i}", "from": _end(a), "to": _end(b)} for i, (a, b) in enumerate(links)],
    }  # fmt: skip


def test_can_connect_refuses_each_wrong_wiring_with_a_sentence():
    g = _graph(
        new_node("ticks", "a"), new_node("add", "p"), new_node("add", "q"), new_node("subtract", "q2"),
        new_node("final", "f"), new_node("tick", "t"), new_node("round", "r1"), new_node("round", "r2"),
        links=[("a.ticked", "p.terms"), ("p.out", "f.score"), ("r1.out", "r2.in")],
    )  # fmt: skip
    assert can_connect(g, "q", "out", "f", "raw") == (True, "")
    assert can_connect(g, "q", "out", "q2", "a") == (True, "")
    assert "does not exist" in can_connect(g, "q", "nope", "f", "raw")[1]
    assert "output" in can_connect(g, "f", "score", "q", "terms")[1]
    assert "itself" in can_connect(g, "p", "out", "p", "terms")[1]
    assert "matching types" in can_connect(g, "t", "value", "q", "terms")[1]
    assert "takes at most" in can_connect(g, "q", "out", "f", "score")[1]
    assert "Already wired" in can_connect(g, "a", "ticked", "p", "terms")[1]
    assert "loop" in can_connect(g, "r2", "out", "r1", "in")[1]


def test_read_refuses_any_other_version_and_keeps_unknown_settings():
    g = model.empty_graph("line", "x")
    g["nodes"][0]["settings"] = {"future": 1}
    assert model.read(g)["nodes"][0]["settings"] == {"future": 1}
    for version in (model.VERSION + 1, model.VERSION - 1):
        g["version"] = version
        with pytest.raises(model.GraphFormatError, match=r"^[A-Z].*\.$"):
            model.read(g)
    g["version"] = model.VERSION - 1
    with pytest.raises(model.GraphFormatError, match="Rebuild it in the rule builder"):
        model.read(g)


@pytest.mark.parametrize(
    "bad", ["", "abc", "1.2.3", "0.0000001", "1e3", "nan", None, 1.5, True, [], "--1"]
)
def test_parse_decimal_refuses_with_a_sentence(bad):
    with pytest.raises(ValueError, match=r"\w"):
        parse_decimal(bad)
