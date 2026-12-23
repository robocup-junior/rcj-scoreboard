"""The one-line setting summary on a node's face."""

import pytest

from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.summary import summaries_json, summary_of
from rescue.tests.graph_builder import new_node


def _line(type_, **settings):
    node = new_node(type_, "n")
    node["settings"].update(settings)
    return summary_of(node)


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


@pytest.mark.sweep
def test_summaries_json_names_the_nodes_that_have_a_line_and_skips_final_tick_and_unknown_types():
    graph = {"nodes": [new_node(t, t) for t in NODE_TYPES] + [{"id": "x", "type": "gone"}]}
    found = summaries_json(graph)
    assert "final" not in found and "tick" not in found and "x" not in found
    assert found["round"] == "half up" and found["number"] == "0" and found["lookup"] == "[0]"
