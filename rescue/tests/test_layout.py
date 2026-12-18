"""The judge-screen layout: its starter for every bundled graph, the problems its check names, and
which part of it makes a rule version."""

import copy
import json

import pytest

from rescue.rules import library
from rescue.rules.layout import model
from rescue.rules.layout.check import ELEMENT_INPUTS, MUST, NOTE, TODO, check, to_do_count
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


def test_a_ticks_input_is_entered_on_the_map_whatever_the_rules_call_it_and_names_no_type():
    b = GraphBuilder("line", "New")
    b.add("in_tunnel", "ticks", "Tunnel")
    layout = starter(b.graph)
    assert layout["inputs"]["in_tunnel"] == {"enter": "map"}
    assert "element_types" not in layout


def test_a_layout_names_no_element_type_and_an_older_one_loses_them_on_read():
    layout = starter(maze())
    assert "element_types" not in layout
    assert all("types" not in entry for entry in layout["inputs"].values())
    older = {**layout, "element_types": [{"id": "phi"}]}
    assert "element_types" not in model.read(older)


def test_the_inputs_whose_copies_each_count_are_marked_weighted():
    line = next(e for e in ENTRIES if e["name"] == "Rescue Line 2026")["definition"]
    inputs = starter(line)["inputs"]
    assert {k for k, v in inputs.items() if v.get("weights")} == {
        "in_intersection",
        "in_obstacle",
        "in_seesaw",
    }
    assert not any(v.get("weights") for v in starter(maze())["inputs"].values())


def test_the_graph_of_the_one_maze_set_is_what_the_layout_was_made_from():
    assert model.graph_hash(maze()) == starter(maze())["graph_hash"]


def broken(change):
    layout = starter(maze())
    change(layout)
    return codes(layout, maze())


@pytest.mark.parametrize(
    ("code", "change"),
    [
        ("input-removed", lambda ly: ly["inputs"].update(gone={"enter": "panel"})),
        ("input-enter", lambda ly: ly["inputs"]["in_lop"].update(enter="clock")),
        ("list-no-rows", lambda ly: ly["inputs"]["in_victims"].pop("rows")),
        ("list-field", lambda ly: ly["inputs"]["in_victims"]["fields"].update(nope="judge")),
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
    assert problems["in_ramp"].input in {
        n["id"] for n in maze()["nodes"] if n["type"] in ELEMENT_INPUTS
    }
    assert to_do_count(check(layout, maze())) == 2


@pytest.mark.parametrize(
    ("rule", "problem"),
    [
        ({"is": False, "do": [{"op": "add", "input": "gone", "n": 1}]}, "control-target"),
        ({"is": False, "do": [{"op": "add", "input": "in_exit", "n": 1}]}, "control-target"),
        ({"is": False, "do": [{"op": "set", "input": "in_lop", "value": -1}]}, "control-value"),
        (
            {"is": False, "do": [{"op": "at_least", "input": "in_lop", "value": -1}]},
            "control-value",
        ),
        ({"is": False, "do": [{"op": "at_least", "input": "in_lop", "value": 3}]}, None),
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
    assert rule_set.current_version() == first  # the starter's own scoring part is the graph's

    renamed = copy.deepcopy(rule_set.layout)
    renamed["graph_hash"] = "changed"
    rule_set.layout = renamed
    rule_set.save()
    assert rule_set.current_version() == first  # what is not read by the evaluator is cosmetic

    renamed["inputs"]["in_blue"]["weights"] = True  # how an input is entered changes scores
    rule_set.layout = renamed
    rule_set.save()
    assert rule_set.current_version() != first


def test_the_hash_of_a_layout_less_rule_set_is_its_graphs():
    from rescue.rules.models import content_hash, version_hash

    assert version_hash(maze(), {}) == content_hash(maze())


def test_a_control_that_fills_a_missing_field_is_a_must_fix():
    layout = starter(maze())
    layout["controls"] = {"c": {"fills": {"input": "in_victims"}, "when": []}}
    assert "control-fills" in codes(layout, maze(), MUST)


def test_a_line_graph_is_a_rule_version_of_its_own_because_its_starter_has_scoring_controls():
    from rescue.rules.models import content_hash, version_hash

    line = next(e for e in ENTRIES if e["name"] == "Rescue Line 2026")["definition"]
    assert version_hash(line, {}) != content_hash(line)  # not the version rows written before them
    assert version_hash(line, starter(line)) == version_hash(line, {})
