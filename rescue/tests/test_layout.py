"""The judge-screen layout: its starter for every bundled graph, the problems its check names, and
which part of it makes a rule version."""

import copy
import json

import pytest

from rescue.rules import library
from rescue.rules.layout import model
from rescue.rules.layout.check import MUST, NOTE, TODO, check, to_do_count
from rescue.rules.layout.element_types import in_palette
from rescue.rules.layout.starter import starter
from rescue.rules.models import RescueRuleSet
from rescue.tests.graph_builder import GraphBuilder

ENTRIES = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]


def codes(layout, graph, level=None):
    return [p.code for p in check(layout, graph) if level in (None, p.level)]


def maze():
    return next(e for e in ENTRIES if e["name"] == "Rescue Maze 2026")["definition"]


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_the_starter_of_a_bundled_graph_is_valid_and_reads_back_unchanged(entry):
    graph = entry["definition"]
    layout = starter(graph)
    assert codes(layout, graph, MUST) == []
    assert model.read(json.loads(json.dumps(layout))) == layout


def test_a_ticks_input_no_built_in_fills_becomes_a_placeable_marker():
    b = GraphBuilder("line", "New")
    b.add("in_tunnel", "ticks", "Tunnel")
    layout = starter(b.graph)
    tunnel = model.element_types(layout)["marker_in_tunnel"]
    assert in_palette(tunnel) and tunnel["scored_by"] == {"input": "in_tunnel"}
    assert layout["inputs"]["in_tunnel"] == {"enter": "map", "types": ["marker_in_tunnel"]}


def test_maze_victim_kinds_assign_their_row_values_and_the_rings_decide_a_cognitive_state():
    types = model.element_types(starter(maze()))
    assert types["psi"]["scored_by"]["values"] == {"type": "smiley", "state": "stable"}
    assert types["cognitive"]["scored_by"]["computed"] == ["state"]
    assert types["black"]["no_entry"] and not types["black"]["scored_by"]


def test_graphics_types_are_not_in_the_palette():
    graph = next(e for e in ENTRIES if e["name"] == "Rescue Line 2026")["definition"]
    types = model.element_types(starter(graph))
    assert [t for t in types if not in_palette(types[t])] == ["gap", "intersection", "seesaw"]


def broken(change):
    layout = starter(maze())
    change(layout)
    return codes(layout, maze())


@pytest.mark.parametrize(
    ("code", "change"),
    [
        ("type-input-missing", lambda ly: ly["element_types"][0]["scored_by"].update(input="gone")),
        ("type-input-kind", lambda ly: ly["element_types"][0]["scored_by"].update(input="in_lop")),
        (
            "type-value-field",
            lambda ly: ly["element_types"][6]["scored_by"]["values"].update(nope=1),
        ),
        (
            "type-values-missing",
            lambda ly: ly["element_types"][6]["scored_by"]["values"].pop("type"),
        ),
        ("input-removed", lambda ly: ly["inputs"].update(gone={"enter": "panel"})),
        ("input-enter", lambda ly: ly["inputs"]["in_lop"].update(enter="clock")),
        ("list-no-rows", lambda ly: ly["inputs"]["in_victims"].pop("rows")),
        ("list-field", lambda ly: ly["inputs"]["in_victims"]["fields"].update(nope="judge")),
        ("input-type", lambda ly: ly["inputs"]["in_victims"].update(types=["blue"])),
    ],
)
def test_each_problem_of_a_layout_is_named(code, change):
    assert code in broken(change)


def test_an_input_with_no_entry_is_a_to_do_by_what_it_needs():
    layout = starter(maze())
    for dropped in ("in_exit", "in_ramp"):
        layout["inputs"].pop(dropped, None)
    problems = {p.input: p for p in check(layout, maze())}
    assert problems["in_exit"].code == "input-not-placed" and problems["in_exit"].level == TODO
    assert problems["in_ramp"].code == "input-no-element"
    assert to_do_count(check(layout, maze())) == 2


@pytest.mark.parametrize(
    ("rule", "problem"),
    [
        ({"is": False, "do": [{"op": "add", "input": "gone", "n": 1}]}, "control-target"),
        ({"is": False, "do": [{"op": "add", "input": "in_exit", "n": 1}]}, "control-target"),
        ({"is": False, "do": [{"op": "set", "input": "in_lop", "value": -1}]}, "control-value"),
        ({"is": False, "do": [{"op": "add", "input": "in_lop", "n": "x"}]}, "control-value"),
        ({"is": True, "do": [{"op": "advance"}]}, None),
        ({"is": False, "do": [{"op": "add", "input": "in_lop", "n": 1}]}, None),
    ],
)
def test_control_rules_are_checked_against_the_graph(rule, problem):
    layout = starter(maze())
    layout["controls"] = {"reached": {"label": "Reached", "when": [rule]}}
    found = [c for c in codes(layout, maze()) if c.startswith("control")]
    assert found == ([problem] if problem else [])


def test_two_controls_setting_one_input_are_a_note():
    layout = starter(maze())
    rule = {"is": True, "do": [{"op": "set", "input": "in_lop", "value": 3}]}
    layout["controls"] = {"a": {"when": [rule]}, "b": {"when": [rule]}}
    assert codes(layout, maze(), NOTE) == ["control-set-twice"]


def test_a_newer_layout_version_is_refused():
    with pytest.raises(model.LayoutFormatError):
        model.read({**starter(maze()), "version": 3})


@pytest.mark.django_db
def test_only_the_score_affecting_part_of_a_stored_layout_makes_a_new_rule_version():
    rule_set = RescueRuleSet.objects.create(
        league_type="maze", year=2026, name="Maze", definition=maze()
    )
    first = rule_set.current_version()
    assert first.layout == starter(maze()) and rule_set.current_version() == first

    rule_set.layout = starter(maze())
    rule_set.save()
    stored = rule_set.current_version()
    assert stored != first  # a stored layout is part of the version from now on

    renamed = copy.deepcopy(rule_set.layout)
    renamed["element_types"][0]["name"] = "Check point"
    renamed["pages"] = {"scoring": {"labels": {"lop": "Lack"}}}
    rule_set.layout = renamed
    rule_set.save()
    assert rule_set.current_version() == stored

    renamed["element_types"][5]["scored_by"]["values"]["state"] = "stable"
    rule_set.layout = renamed
    rule_set.save()
    assert rule_set.current_version() not in (first, stored)


def test_a_control_that_fills_a_missing_field_is_a_must_fix():
    layout = starter(maze())
    layout["controls"] = {"c": {"fills": {"input": "in_victims"}, "when": []}}
    assert "control-fills" in codes(layout, maze(), MUST)
