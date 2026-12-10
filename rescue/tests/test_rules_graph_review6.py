"""Review 6: the pop-up's "more ports" note and a whole number padded with zeros."""

import pytest

from rescue.rules import editor_forms
from rescue.rules.graph import fields as graph_fields
from rescue.rules.graph import model
from rescue.rules.graph.check import check
from rescue.rules.graph.units import INT_MAX
from rescue.tests.graph_builder import GraphBuilder


def _ports_past_the_limit(wired_to_both):
    """A List of MAX_BLOCKS + 3 yes / no fields and two And nodes; the first MAX_BLOCKS fields are
    unwired, the last three are wired to the first And (and the second too if ``wired_to_both``)."""
    b = GraphBuilder("line", "Past")
    keys = [f"f{i:02}" for i in range(editor_forms.MAX_BLOCKS + 3)]
    b.add("l", "list", fields=[{"key": k, "label": k, "kind": "tick"} for k in keys])
    b.add("and0", "and")
    b.add("and1", "and")
    for k in keys[-3:]:
        b.link(f"l.{k}", "and0.inputs")
        if wired_to_both:
            b.link(f"l.{k}", "and1.inputs")
    return b.graph


@pytest.mark.parametrize(("both", "left_out"), [(True, 0), (False, 3)])
def test_the_ports_past_the_limit_are_counted_only_when_they_still_have_something_to_connect(
    both, left_out
):
    graph = _ports_past_the_limit(both)
    popup = editor_forms.node_popup(model.node(graph, "l"), graph, check(graph))
    assert len(popup["targets"]) == editor_forms.MAX_BLOCKS
    assert popup["more_target_ports"] == left_out


# --- a whole number padded with zeros --------------------------------------------------------------------


def _int_field():
    return type("F", (), {"nullable": False, "kind": "int"})()


def test_a_whole_number_padded_with_thousands_of_zeros_is_read_by_its_digits():
    assert graph_fields._read_int("0" * 5000 + "5", _int_field()) == 5
    assert graph_fields._read_int("-" + "0" * 5000 + "5", _int_field()) == -5
    assert graph_fields._read_int("0" * 5000, _int_field()) == 0


def test_a_long_number_behind_thousands_of_zeros_is_refused_with_the_size_sentence():
    with pytest.raises(ValueError, match=str(INT_MAX)):
        graph_fields._read_int("0" * 5000 + "9" * 400, _int_field())
