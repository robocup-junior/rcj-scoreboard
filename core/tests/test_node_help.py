"""The info boxes of the graph editor: every kind of node has its text, and every worked example
shows what the real node gives for the rows it is fed."""

import pytest

from core.rule_graph.catalogue import NODE_TYPES, describe
from core.rule_graph.node_help import HELP, run_example

EXAMPLES = [(type, i, ex) for type, h in HELP.items() for i, ex in enumerate(h.examples)]


@pytest.mark.sweep
def test_every_kind_of_node_has_its_help_and_no_help_is_for_a_kind_that_is_gone():
    assert set(HELP) == set(NODE_TYPES)
    for type, help in HELP.items():
        assert help.what and help.inputs and help.output, type


@pytest.mark.parametrize(
    ("type", "i", "example"), EXAMPLES, ids=[f"{t}-{i}" for t, i, _ in EXAMPLES]
)
def test_an_example_shows_what_the_node_gives_for_its_rows(type, i, example):
    outs, total = run_example(type, example)
    if example.total_label:
        assert outs is None and total == example.total
    else:
        assert outs == [row.out for row in example.rows]
    assert example.out in [p.id for p in NODE_TYPES[type].ports({"settings": example.settings})]


def test_the_palette_data_carries_each_kinds_help_with_its_tables():
    types = describe()["types"]
    assert all(t["help"] for t in types.values())
    table = types["normalize"]["help"]["examples"][0]
    assert table["head"] == ["Team", "Value", "Scaled"]
    assert table["rows"][1] == ["Team B", "30", "75"]
    total = types["sum"]["help"]["examples"][0]
    assert total["rows"][-1][-1] == "8" and total["rows"][0][-1] == ""
