"""The info boxes of the graph editor: every kind of node has its text, and every worked example
shows what the real node gives for the rows it is fed."""

from fractions import Fraction

import pytest

from core.rule_graph.catalogue import NODE_TYPES, describe
from core.rule_graph.evaluate import apply_node
from core.rule_graph.node_help import HELP
from core.rule_graph.nodes import Column, best_of

EXAMPLES = [(type, i, ex) for type, h in HELP.items() for i, ex in enumerate(h.examples)]


def _number(value):
    return Fraction(value) if isinstance(value, int) and not isinstance(value, bool) else value


def run_example(type, ex):
    """``(outputs per row, total)`` from the real node: for a table node ``outputs`` is the output
    column (else ``None``) and ``total`` its single number (else ``None``)."""
    node = {"id": "n", "type": type, "settings": ex.settings, "label": ""}
    if ex.together:
        ports = [port for port in ex.together if port != "run"]
        ins = {port: [Column("rows", [_number(r.ins[port]) for r in ex.rows])] for port in ports}
        run = [r.run for r in ex.rows] if "run" in ex.together else None
        out = apply_node(node, ins, run, False)[ex.out]
        return (list(out.values), None) if isinstance(out, Column) else (None, out)
    ins_by_row = [
        {p: [_number(v) for v in (vs if isinstance(vs, list) else [vs])] for p, vs in r.ins.items()}
        for r in ex.rows
    ]
    best = best_of(ins_by_row) if type == "normalize" else None
    runs = [best if type == "normalize" else row.run for row in ex.rows]
    outs = [
        apply_node(node, ins, run, False)[ex.out] for ins, run in zip(ins_by_row, runs, strict=True)
    ]
    return outs, None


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
    types = {**describe("line")["types"], **describe("ranking")["types"]}
    assert all(t["help"] for t in types.values())
    table = types["normalize"]["help"]["examples"][0]
    assert table["head"] == ["Team", "Value", "Scaled"]
    assert table["rows"][1] == ["Team B", "30", "75"]
    total = types["sum"]["help"]["examples"][0]
    assert total["rows"][-1][-1] == "8" and total["rows"][0][-1] == ""
