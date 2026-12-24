"""The judge-screen layout: its starter for every bundled graph, the problems its check names, and
which part of it makes a rule version."""

import copy
import json

import pytest

from rescue.rules import library
from rescue.rules.layout import model
from rescue.rules.layout.check import ELEMENT_INPUTS, MUST, NOTE, TODO, check, to_do_count
from rescue.rules.layout.model import scoring_part
from rescue.rules.layout.starter import starter
from rescue.rules.models import RescueRuleSet
from rescue.tests.graph_builder import GraphBuilder

ENTRIES = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]


def codes(layout, graph, level=None):
    return [p.code for p in check(layout, graph) if level in (None, p.level)]


def maze():
    return next(e for e in ENTRIES if e["name"] == "Rescue Maze 2027")["definition"]


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_the_starter_of_a_bundled_graph_is_valid_and_reads_back_unchanged(entry):
    graph = entry["definition"]
    layout = starter(graph)
    assert codes(layout, graph, MUST) == []
    assert model.read(json.loads(json.dumps(layout))) == layout


@pytest.mark.sweep
def test_a_ticks_input_is_entered_on_the_map_whatever_the_rules_call_it_and_names_no_type():
    b = GraphBuilder("line", "New")
    b.add("in_tunnel", "ticks", "Tunnel")
    layout = starter(b.graph)
    assert layout["inputs"]["in_tunnel"] == {"enter": "map"}
    assert "element_types" not in layout


@pytest.mark.sweep
def test_a_layout_names_no_element_type_and_an_older_one_loses_them_on_read():
    layout = starter(maze())
    assert "element_types" not in layout
    assert all("types" not in entry for entry in layout["inputs"].values())
    older = {**layout, "element_types": [{"id": "phi"}]}
    assert "element_types" not in model.read(older)


@pytest.mark.sweep
def test_the_inputs_whose_copies_each_count_are_marked_weighted():
    line = next(e for e in ENTRIES if e["name"] == "Rescue Line 2027")["definition"]
    inputs = starter(line)["inputs"]
    assert {k for k, v in inputs.items() if v.get("weights")} == {
        "in_intersection",
        "in_obstacle",
        "in_seesaw",
    }
    assert not any(v.get("weights") for v in starter(maze())["inputs"].values())


@pytest.mark.sweep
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


@pytest.mark.sweep
def test_the_hash_of_a_layout_less_rule_set_is_its_graphs():
    from rescue.rules.models import content_hash, version_hash

    assert version_hash(maze(), {}) == content_hash(maze())


def test_a_control_that_fills_a_missing_field_is_a_must_fix():
    layout = starter(maze())
    layout["controls"] = {"c": {"fills": {"input": "in_victims"}, "when": []}}
    assert "control-fills" in codes(layout, maze(), MUST)


def test_a_line_graph_is_a_rule_version_of_its_own_because_its_starter_has_scoring_controls():
    from rescue.rules.models import content_hash, version_hash

    line = next(e for e in ENTRIES if e["name"] == "Rescue Line 2027")["definition"]
    assert version_hash(line, {}) != content_hash(line)  # not the version rows written before them
    assert version_hash(line, starter(line)) == version_hash(line, {})


# --- score rules (spec D108) -----------------------------------------------------------------------


def line():
    return next(e for e in ENTRIES if e["name"] == "Rescue Line 2027")["definition"]


def score_rule(**change):
    rule = {
        "id": "r1",
        "if": {"is": {"answer": "reached"}, "value": "no"},
        "op": "at_least",
        "input": "in_stretches",
        "field": "lop",
        "value": 3,
        "scope": "stretch",
    }
    return {**rule, **change}


def with_rules(graph, *rules):
    return {**starter(graph), "score_rules": list(rules)}


def nested(depth):
    expr = {"is": {"map": "zone"}, "value": "yes"}
    for _ in range(depth - 1):
        expr = {"not": expr}
    return expr


def test_the_line_starter_raises_the_lack_of_progress_with_a_score_rule_and_the_control_has_no_rule():
    layout = starter(line())
    assert [r["input"] for r in layout["score_rules"]] == ["in_stretches", "list1"]
    assert layout["score_rules"][0]["if"] == {"is": {"answer": "reached"}, "value": "no"}
    assert "when" not in layout["controls"]["reached"]
    assert starter(maze())["score_rules"] == []


@pytest.mark.parametrize(
    ("rule", "problem"),
    [
        (score_rule(), None),
        (score_rule(input="gone"), "rule-target"),
        (score_rule(input="in_exit", field=None), "rule-target"),
        (score_rule(field="tiles"), "rule-target"),  # the map fills it
        (score_rule(field="nope"), "rule-target"),
        (score_rule(op="multiply"), "rule-op"),
        (score_rule(scope="run"), "rule-scope"),
        (score_rule(scope="tile"), "rule-scope"),
        (score_rule(value=True), "rule-value"),
        (score_rule(value="3"), "rule-value"),
        (score_rule(op="add", n=-1), "rule-value"),
        (score_rule(id=""), "rule-id"),
        (score_rule(**{"if": {"is": {"answer": "gone"}, "value": "no"}}), "rule-if"),
        (score_rule(**{"if": {"is": {"answer": "reached"}, "value": "maybe"}}), "rule-if"),
        (score_rule(**{"if": {"is": {"map": "victims"}, "value": 3}}), "rule-if"),
        (score_rule(**{"if": {"cmp": {"map": "zone"}, "op": "<", "n": 3}}), "rule-if"),
        (score_rule(**{"if": {"cmp": {"map": "victims"}, "op": "<", "n": True}}), "rule-if"),
        (score_rule(**{"if": {"cmp": {"map": "victims"}, "op": "~", "n": 1}}), "rule-if"),
        (score_rule(**{"if": {"is": {"run": "nothing"}, "value": "yes"}}), "rule-if"),
        (score_rule(**{"if": {"all": "x"}}), "rule-if"),
        (score_rule(**{"if": {"all": [], "any": []}}), "rule-if"),
        (score_rule(**{"if": nested(8)}), None),
        (score_rule(**{"if": nested(9)}), "rule-if"),
        (score_rule(**{"if": {"all": [nested(1)] * 41}}), "rule-if"),
    ],
)
def test_score_rules_are_checked_against_the_graph_the_controls_and_their_scope(rule, problem):
    layout = with_rules(line(), rule)
    found = [c for c in codes(layout, line(), MUST) if c.startswith("rule")]
    assert found == ([problem] if problem else [])


@pytest.mark.parametrize(
    ("rule", "problem"),
    [
        ({"input": "in_lop", "scope": "run"}, None),
        ({"input": "in_lop", "scope": "tile"}, None),
        ({"input": "in_lop", "scope": "stretch"}, "rule-scope"),
        ({"input": "in_lop", "field": "x", "scope": "run"}, "rule-target"),
        ({"input": "in_blue", "field": "visits", "scope": "tile"}, None),
        ({"input": "in_blue", "field": "visits", "scope": "run"}, "rule-scope"),
        ({"input": "in_victims", "field": "scored", "scope": "tile"}, "rule-target"),  # a tick
    ],
)
def test_a_number_belongs_to_a_tile_or_the_run_and_a_maze_row_to_its_tile(rule, problem):
    base = {"id": "r", "if": {"all": []}, "op": "add", "n": 1, "scope": "run"}
    layout = with_rules(maze(), {**base, **rule})
    found = [c for c in codes(layout, maze(), MUST) if c.startswith("rule")]
    assert found == ([problem] if problem else [])


def test_two_score_rules_with_one_id_and_more_than_200_rules_are_refused():
    two = with_rules(line(), score_rule(), score_rule())
    assert codes(two, line(), MUST) == ["rule-id"]
    many = with_rules(line(), *[score_rule(id=f"r{i}") for i in range(201)])
    assert codes(many, line(), MUST) == ["rule-count"]


def test_a_layout_with_malformed_score_rules_is_not_read():
    with pytest.raises(model.LayoutFormatError, match="score rules"):
        model.read({**starter(maze()), "score_rules": {}})
    assert (
        model.read({k: v for k, v in starter(maze()).items() if k != "score_rules"})["score_rules"]
        == []
    )


@pytest.mark.django_db
def test_a_score_rule_makes_a_new_rule_version_but_its_id_and_a_screen_only_change_do_not():
    rule_set = RescueRuleSet.objects.create(
        league_type="line", year=2026, name="Line", definition=line()
    )
    first = rule_set.current_version()
    assert first.layout == starter(line())

    layout = copy.deepcopy(starter(line()))
    layout["score_rules"][0]["id"] = "renamed"
    layout["controls"]["reached"]["label"] = "Reached?"  # cosmetic
    rule_set.layout = layout
    rule_set.save()
    assert rule_set.current_version() == first

    layout["score_rules"].append(score_rule(id="more", op="add", n=1))
    rule_set.layout = layout
    rule_set.save()
    second = rule_set.current_version()
    assert second != first
    assert scoring_part(layout)["score_rules"][-1] == {
        k: v for k, v in score_rule(id="more", op="add", n=1).items() if k != "id"
    }

    layout["score_rules"][-1]["n"] = 2
    rule_set.layout = layout
    rule_set.save()
    assert rule_set.current_version() not in (first, second)


def test_the_hash_of_a_layout_without_score_rules_does_not_carry_the_key():
    from rescue.rules.models import version_hash

    old = copy.deepcopy(starter(line()))
    old["score_rules"] = []
    old["controls"]["reached"]["when"] = [
        {
            "is": False,
            "do": [{"op": "at_least", "input": "in_stretches", "field": "lop", "value": 3}],
        }
    ]
    assert "score_rules" not in scoring_part(old)
    assert version_hash(line(), old) != version_hash(
        line(), {}
    )  # the legacy form is its own version
