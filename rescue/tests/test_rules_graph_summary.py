"""The one-line setting summary on a node's face."""

import pytest

from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.summary import summary_of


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
