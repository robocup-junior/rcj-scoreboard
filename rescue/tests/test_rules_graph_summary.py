"""The one-line setting summary on a node's face."""

import pytest

from rescue.rules.graph.catalogue import NODE_TYPES, new_node
from rescue.rules.graph.summary import summaries_json, summary_of


def _line(type_, **settings):
    node = new_node(type_, "n")
    node["settings"].update(settings)
    return summary_of(node)


@pytest.mark.parametrize(
    ("type_", "settings", "line"),
    [
        ("number", {"value": "1.4"}, "1.4"),
        ("number", {"value": "1.40"}, "1.4"),
        ("number", {"value": 5}, "5"),
        ("number", {"value": "-0.05"}, "-0.05"),
        ("add", {}, "adds"),
        ("subtract", {}, "a \u2212 b"),
        ("multiply", {}, "\u00d7 all"),
        ("divide", {}, "a \u00f7 b"),
        ("power", {}, "base ^ exponent"),
        ("min", {}, "lowest"),
        ("max", {}, "highest"),
        ("round", {}, "half up"),
        ("and", {}, "all yes"),
        ("or", {}, "any yes"),
        ("not", {}, "not"),
        ("if", {}, "if / then / else"),
        ("compare", {"op": "gt"}, "a > b"),
        ("compare", {"op": "gte"}, "a \u2265 b"),
        ("compare", {"op": "lt"}, "a < b"),
        ("compare", {"op": "lte"}, "a \u2264 b"),
        ("compare", {"op": "eq"}, "a = b"),
        ("lookup", {"values": [5, 3, 1, 0]}, "[5, 3, 1, 0]"),
        ("lookup", {"values": [5, "3", "1.50", 0, 7]}, "[5, 3, 1.5, 0, \u2026]"),
        ("lookup", {"values": []}, "[]"),
        ("sum", {}, "sum of rows"),
        ("product", {}, "product of rows"),
        ("count_yes", {}, "yes count"),
        ("running_count", {}, "yes before"),
        ("running_sum", {}, "sum before"),
        ("ticks", {"countAs": "number"}, "weighted"),
        ("ticks", {"countAs": "one"}, "one each"),
        ("count", {"min": 0, "max": 3}, "0\u20133"),
        ("count", {"min": 0, "max": None}, "\u2265 0"),
        ("count", {"min": None, "max": None}, ""),
        ("capped", {"max": 3}, "0\u20133"),
        ("time", {"limit": 540}, "\u2264 540 s"),
        ("time", {"limit": None}, ""),
        ("list", {"fields": [{}, {}, {}]}, "3 fields"),
        ("tick", {}, ""),
        ("final", {}, ""),
    ],
)
def test_the_summary_names_the_main_setting(type_, settings, line):
    assert _line(type_, **settings) == line


@pytest.mark.parametrize(
    "settings",
    [
        None,
        [],
        "x",
        {"value": [1]},
        {"op": []},
        {"values": "x"},
        {"values": [None, [], "x"]},
        {"fields": 3},
        {"max": "3"},
        {"limit": True},
    ],
)
def test_a_garbled_setting_gives_a_line_or_nothing_instead_of_an_error(settings):
    for type_ in NODE_TYPES:
        summary_of({"id": "n", "type": type_, "settings": settings})
    assert summary_of({"id": "n", "type": "number", "settings": {"value": "ten"}}) == ""
    assert summary_of({"id": "n", "type": "compare", "settings": {"op": "sideways"}}) == ""
    assert (
        summary_of({"id": "n", "type": "lookup", "settings": {"values": [None, "x"]}}) == "[?, ?]"
    )
    assert summary_of({"id": "n", "type": "nothing"}) == ""


def test_summaries_json_names_the_nodes_that_have_a_line_and_skips_final_tick_and_unknown_types():
    graph = {"nodes": [new_node(t, t) for t in NODE_TYPES] + [{"id": "x", "type": "gone"}]}
    found = summaries_json(graph)
    assert "final" not in found and "tick" not in found and "x" not in found
    assert found["round"] == "half up" and found["number"] == "0" and found["lookup"] == "[0]"
