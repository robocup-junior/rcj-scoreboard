import pytest

from rescue.rules.graph import model
from rescue.rules.graph.catalogue import (
    NODE_TYPES,
    can_connect,
    describe,
    new_node,
    port_of,
    ports_of,
)
from rescue.rules.graph.units import from_milli, parse_decimal, to_milli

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


def test_the_catalogue_has_exactly_the_design_node_types():
    assert set(NODE_TYPES) == INPUTS | CALCS | {"final"}
    assert {t for t, s in NODE_TYPES.items() if s.kind == "input"} == INPUTS
    assert {t for t, s in NODE_TYPES.items() if s.kind == "calc"} == CALCS


def test_every_port_is_a_number_or_a_yes_no_and_every_group_is_listed():
    groups = describe()["groups"]
    assert groups == ["Input", "Numbers", "Compare and choose", "Rows", "Final"]
    assert {s.group for s in NODE_TYPES.values()} == set(groups)
    for spec in NODE_TYPES.values():
        node = new_node(spec.type, "n")
        assert {p.type for p in ports_of(node)} <= {"number", "yesno"}
    assert set(describe()["linkTypes"]) == {"number", "yesno"}
    assert describe()["types"]["number"]["defaults"] == {"value": "0"}


def test_final_has_score_raw_time_ports_with_the_spec_cardinality():
    ports = {p.id: p for p in ports_of(new_node("final", "f"))}
    assert {k: (p.min, p.max, p.dir, p.type) for k, p in ports.items()} == {
        "score": (1, 1, "in", "number"),
        "raw": (0, 1, "in", "number"),
        "time": (0, 1, "in", "number"),
    }


def test_the_n_ary_ports_take_many_and_min_max_need_two():
    assert (
        port_of(new_node("add", "a"), "terms").min,
        port_of(new_node("add", "a"), "terms").max,
    ) == (1, None)
    assert port_of(new_node("min", "a"), "values").min == 2
    assert port_of(new_node("and", "a"), "inputs").type == "yesno"
    assert port_of(new_node("compare", "a"), "result").type == "yesno"
    assert port_of(new_node("if", "a"), "condition").type == "yesno"


def test_a_list_has_one_column_output_per_field_and_one_per_choice_option():
    node = new_node("list", "l")
    node["settings"]["fields"] = [
        {"key": "ok", "label": "Reached", "kind": "tick"},
        {"key": "tiles", "label": "Tiles", "kind": "number"},
        {"key": "lop", "kind": "capped", "max": 3},
        {"key": "kind", "label": "Kind", "kind": "choice",
         "options": [{"key": "live", "label": "Live"}, {"key": "dead", "label": "Dead"}]},
        {"key": "bad", "kind": "nonsense"},
        "junk",
    ]  # fmt: skip
    ports = {p.id: p for p in ports_of(node)}
    assert {k: (p.type, p.label, p.shape, p.dir) for k, p in ports.items()} == {
        "ok": ("yesno", "Reached", "row", "out"),
        "tiles": ("number", "Tiles", "row", "out"),
        "lop": ("number", "lop", "row", "out"),
        "kind.live": ("yesno", "Kind: Live", "row", "out"),
        "kind.dead": ("yesno", "Kind: Dead", "row", "out"),
    }
    assert (
        new_node("list", "l")["settings"]["fields"] == [] and ports_of(new_node("list", "l")) == []
    )
    assert port_of(new_node("count", "c"), "count").shape == ""


def test_ports_of_a_list_with_garbled_settings_never_raises():
    for settings in (
        None,
        5,
        {"fields": "x"},
        {"fields": [{"key": "a", "kind": "choice", "options": 3}]},
    ):
        assert ports_of({"id": "l", "type": "list", "settings": settings}) == []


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


def test_a_column_port_of_a_list_can_be_wired_by_its_dynamic_id():
    lst = new_node("list", "l")
    lst["settings"]["fields"] = [
        {"key": "k", "label": "K", "kind": "choice", "options": [{"key": "live", "label": "L"}]}
    ]
    g = _graph(lst, new_node("count_yes", "c"), new_node("add", "a"))
    assert can_connect(g, "l", "k.live", "c", "in") == (True, "")
    assert can_connect(g, "l", "k.live", "a", "terms")[0] is False
    assert can_connect(g, "l", "k.gone", "c", "in")[0] is False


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


@pytest.mark.parametrize("bad", [None, [], 5, {"nodes": "n"}, {"nodes": [1, None, {"pos": 1}]}])
def test_canonical_never_raises_on_what_is_stored(bad):
    out = model.canonical(bad)
    assert out == bad or out == {"nodes": [1, None, {}]}


def test_to_milli_takes_three_decimals_and_refuses_four():
    assert to_milli("1.25") == 1250 and to_milli("1,5") == 1500
    assert from_milli(1250) == "1.25" and from_milli(2000) == "2"
    with pytest.raises(ValueError, match="3 decimals"):
        to_milli("1.2345")
    with pytest.raises(ValueError):
        to_milli("abc")


def test_normalize_binds_clears_a_bind_on_a_calculation_node():
    g = model.empty_graph("line", "x")
    g["nodes"].append(new_node("number", "n"))
    g["nodes"][-1]["binds"] = "line.exit"
    assert len(model.normalize_binds(g)) == 1 and g["nodes"][-1]["binds"] == ""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.4", "7/5"),
        (" 2 ", "2"),
        ("1,5", "3/2"),
        (".5", "1/2"),
        ("-0.000001", "-1/1000000"),
        (7, "7"),
        ("0", "0"),
    ],
)
def test_parse_decimal_is_exact(text, expected):
    assert str(parse_decimal(text)) == expected


@pytest.mark.parametrize(
    "bad", ["", "abc", "1.2.3", "0.0000001", "1e3", "nan", None, 1.5, True, [], "--1"]
)
def test_parse_decimal_refuses_with_a_sentence(bad):
    with pytest.raises(ValueError, match=r"\w"):
        parse_decimal(bad)
