"""How a judge enters each input of a rule graph (:mod:`rescue.rules.layout.model`)."""

import json

import pytest

from core.rule_graph.model import content_hash
from rescue.rules import library
from rescue.rules.layout.model import INPUT_TYPES, inputs_of
from rescue.rules.models import RescueRuleSet
from rescue.tests.graph_builder import GraphBuilder

ENTRIES = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
GRAPHS = {entry["name"]: entry["definition"] for entry in ENTRIES}
MAZE, LINE = GRAPHS["Rescue Maze 2026"], GRAPHS["Rescue Line 2026"]


@pytest.mark.parametrize("graph", GRAPHS.values(), ids=GRAPHS)
def test_every_input_of_a_bundled_graph_can_be_entered(graph):
    wanted = [n["id"] for n in graph["nodes"] if n["type"] in INPUT_TYPES]
    assert list(inputs_of(graph)) == wanted


@pytest.mark.sweep
def test_a_ticks_input_is_entered_on_the_map_whatever_the_rules_call_it_and_names_no_type():
    b = GraphBuilder("line", "New")
    b.add("in_tunnel", "ticks", "Tunnel")
    assert inputs_of(b.graph)["in_tunnel"] == {"enter": "map"}


@pytest.mark.sweep
def test_the_inputs_whose_copies_each_count_are_marked_weighted():
    assert {k for k, v in inputs_of(LINE).items() if v.get("weights")} == {
        "in_intersection",
        "in_obstacle",
        "in_seesaw",
    }
    assert not any(v.get("weights") for v in inputs_of(MAZE).values())


@pytest.mark.sweep
@pytest.mark.django_db
def test_a_rule_version_is_its_graph():
    rule_set = RescueRuleSet.objects.create(
        league_type="maze", year=2026, name="Maze", definition=MAZE
    )
    first = rule_set.current_version()
    assert first.content_hash == content_hash(MAZE) and rule_set.current_version() == first
