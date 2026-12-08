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
        ("pointsPer", {"points": 10}, "+10 each"),
        ("fixed", {"points": 5}, "+5"),
        ("bonus", {"constant": 60}, "+60"),
        ("deduction", {"pointsOff": 5}, "\u22125 each"),
        ("factorConst", {"factorMilli": 1400}, "\u00d71.4"),
        ("factorCount", {"factorMilli": 1100}, "\u00d71.1 each"),
        ("factorList", {"factorMilli": 1400, "lessMilli": 0, "floorMilli": 0}, "\u00d71.4"),
        (
            "factorList",
            {"factorMilli": 1400, "lessMilli": 50, "floorMilli": 1250},
            "\u00d71.4 (\u22120.05, \u22651.25)",
        ),
        ("floor", {"value": 0}, "\u2265 0"),
        ("ceiling", {"value": 100}, "\u2264 100"),
        ("rounding", {}, "half up"),
        ("table", {"table": [5, 3, 1, 0]}, "4 rows"),
        ("table", {"table": {"a": 1}}, "1 row"),
        ("ticks", {"countAs": "number"}, "weighted"),
        ("ticks", {"countAs": "one"}, "one each"),
        ("count", {"min": 0, "max": 3}, "0\u20133"),
        ("count", {"min": 0, "max": None}, "\u2265 0"),
        ("count", {"min": None, "max": None}, ""),
        ("capped", {"max": 3}, "0\u20133"),
        ("time", {"limit": 540}, "\u2264 540 s"),
        ("time", {"limit": None}, ""),
        ("compare", {"op": "gt", "limit": 2}, "> 2"),
        ("tick", {}, ""),
        ("final", {}, ""),
        ("multiply", {}, ""),
    ],
)
def test_the_summary_names_the_main_setting(type_, settings, line):
    assert _line(type_, **settings) == line


def test_a_garbled_setting_gives_no_line_instead_of_an_error():
    node = {"id": "n", "type": "pointsPer", "settings": {"points": "ten"}}
    assert summary_of(node) == ""
    assert summary_of({"id": "n", "type": "fixed", "settings": None}) == ""
    assert summary_of({"id": "n", "type": "nothing"}) == ""


def test_every_node_type_has_a_summary_or_none_without_failing():
    graph = {"nodes": [new_node(t, t) for t in NODE_TYPES]}
    assert "final" not in summaries_json(graph)
    assert summaries_json(graph)["rounding"] == "half up"
