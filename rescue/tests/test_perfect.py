"""The maximum score of a map (:mod:`rescue.judge.perfect`): the judge log of a perfect run, scored by
the code a judge's run goes through. Each bundled rule set is checked against the same log written
out by hand."""

import copy
import json

import pytest

from core.rule_graph.evaluate import evaluate
from rescue.elements.seeds import seed_types
from rescue.judge.perfect import MaximumScoreError, maximum_score, perfect_inputs
from rescue.judge.values import build_values
from rescue.maps import format as map_format
from rescue.rules import library
from rescue.rules.models import RescueRuleSet
from rescue.tests.line_map_helpers import ZONE_MARKS, ZONE_ROWS, ZONE_WALLS, design, line_doc

ENTRIES = {
    e["name"]: e for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}


def rule_set(name, definition=None):
    entry = ENTRIES[name]
    return RescueRuleSet(
        definition=definition or entry["definition"],
        layout={},
        year=entry["year"],
        variant=entry["variant"],
        league_type=entry["league_type"],
    )


REACHED = {"reached": {"cp:1": True, "cp:2": True}}


def score_of(rules, doc, inputs):
    """What a judge entering ``inputs`` by hand, and Yes at every checkpoint, earns: ``build_values``
    and the graph."""
    entry = rules.variant == "entry"
    values = build_values(
        rules.effective_layout(),
        rules.definition,
        doc,
        inputs,
        entry=entry,
        controls=REACHED if rules.definition["league"] == "line" else None,
    )
    return evaluate(rules.definition, values).score


# out to a dead end and back: the obstacle and the ramp are driven over in both directions
LINE_ROWS = ["h* h h dead_w", ". . . ."]
LINE_ITEMS = {(1, 0): {"obstacle": 1, "checkpoint": True}, (2, 0): {"ramp": True}}


def line_map(*, zone=True):
    """The course with an evacuation zone (an entrance) or, ``zone=False``, without one."""
    # the zone is the corner cell (3, 1): walled on its west edge, the entrance on the tile above it
    marks = {(3, 0): {"zone_entrance": "south"}} if zone else {}
    return line_doc(LINE_ROWS, {**LINE_ITEMS, **marks}, walls=[(3, 1, "west")])


def maze_map(*victims):
    elements = [
        {"id": f"{t}@{x},0,0#north", "type": t, "tile": [x, 0, 0], "wall": "north", "attrs": a}
        for x, (t, a) in enumerate(victims)
    ] + [
        {"id": "blue@1,1,0#0", "type": "blue", "tile": [1, 1, 0], "attrs": {}},
        {"id": "checkpoint@2,1,0#0", "type": "checkpoint", "tile": [2, 1, 0], "attrs": {}},
    ]
    return map_format.read(
        {
            "format": map_format.FORMAT,
            "version": map_format.VERSION,
            "league": "maze",
            "size": {"width": 3, "length": 2, "floors": 1},
            "start": {"x": 0, "y": 0, "z": 0},
            "types": list(seed_types("maze").values()),
            "elements": elements,
        }
    )


LINE_BY_HAND = {
    "in_ramp": {"ramp@2,0,0#0": True, "ramp@2,0,0#1": True},
    "in_obstacle": {"obstacle@1,0,0#0": True, "obstacle@1,0,0#1": True},
    "in_order": [{"kind": "live"}, {"kind": "dead"}],
    "in_exit": True,
}


@pytest.mark.sweep
def test_a_perfect_line_run_is_the_log_a_judge_ticking_everything_enters():
    rules, doc = rule_set("Rescue Line 2027"), line_map()
    log = perfect_inputs(rules.effective_layout(), rules.definition, doc)
    assert log["v"] == 2
    assert {k: v for k, v in log["inputs"].items() if k in LINE_BY_HAND} == LINE_BY_HAND
    # nothing lacks progress
    assert log["inputs"]["in_stretches"] == {"cp:1": {"lop": 0}}
    result = maximum_score(rules, doc)
    assert result["score"] == score_of(rules, doc, log["inputs"])
    assert result["breakdown"]
    # the hand-ticked run without a mistake scores the same
    by_hand = {**LINE_BY_HAND, "in_stretches": {}, "list1": {}}
    assert result["score"] == score_of(rules, doc, by_hand)


def test_a_perfect_run_scores_a_stretch_again_when_the_route_drives_it_back_the_other_way():
    """Round a loop to a dead end and back (D93): the obstacle on the loop's corner is passed in two
    directions, the T twice (once each way through it) and the dead end once."""
    hazard = [{"input": "in_intersection", "count": 1}]
    designs = {
        "x": design({"west": "north", "north": "south"}, links=hazard),
        "dead_n": design({"north": "north"}, links=hazard),
    }
    rows = [". es ws", "h* x dead_n", ". goal ."]
    rules = rule_set("Rescue Line 2027")
    plain = line_doc(rows, extra_designs=designs)
    with_it = line_doc(rows, {(1, 0): {"obstacle": 1}}, extra_designs=designs)
    assert len(plain["route"]["passages"]) == 9  # the loop is listed twice, once each way
    # 3 intersections at 10, 9 tiles at 5, the exit bonus not reached without a zone
    assert maximum_score(rules, plain)["score"] == 75
    assert maximum_score(rules, with_it)["score"] == 75 + 2 * 20


def test_a_perfect_line_entry_run_also_reaches_every_checkpoint_and_shows_up():
    rules, doc = rule_set("Rescue Line Entry 2026"), line_map()
    log = perfect_inputs(rules.effective_layout(), rules.definition, doc, entry=True)
    assert log["inputs"]["in_stretches"] == {"cp:1": {"reached": True, "lop": 0}}
    assert log["inputs"]["in_showed"] is True and log["inputs"]["in_exit"] is True
    # Entry counts one ramp per run of ramp tiles: two directions, two rows
    assert len(log["inputs"]["in_ramp"]) == 2
    assert maximum_score(rules, doc)["score"] == score_of(rules, doc, log["inputs"])


@pytest.mark.sweep
def test_a_map_with_no_evacuation_zone_rescues_nobody_and_has_no_exit_bonus():
    """The victim counts a map lists are ignored without an entrance (D80): the same course, with and
    without a zone, differs by the victims' points and the exit bonus."""
    rules = rule_set("Rescue Line 2027")
    zoned, plain = line_map(), line_map(zone=False)
    assert zoned["victims"] == plain["victims"] == {"live": 1, "dead": 1}
    log = perfect_inputs(rules.effective_layout(), rules.definition, plain)
    assert log["inputs"]["in_order"] == [] and log["inputs"]["in_exit"] is False
    assert maximum_score(rules, zoned)["score"] == 217
    assert maximum_score(rules, plain)["score"] == 95


@pytest.mark.sweep
def test_an_entry_map_ends_in_the_zone_so_the_course_after_it_scores_nothing():
    """D104: the same map with an exit and a checkpoint after the zone: a Standard one goes on to
    its end tile, an Entry one is over at the entrance."""
    rules = rule_set("Rescue Line 2027")
    items = {(0, 0): {"checkpoint": True}, (5, 1): {"checkpoint": True}, **ZONE_MARKS}
    standard = line_doc(ZONE_ROWS, items, walls=ZONE_WALLS)
    entry = line_doc(ZONE_ROWS, items, walls=ZONE_WALLS, league_type="entry")
    assert [maximum_score(rules, doc)["score"] for doc in (standard, entry)] == [
        154,
        140,
    ]  # Entry: nothing after the zone is driven


@pytest.mark.sweep
def test_a_perfect_maze_run_identifies_every_victim_with_the_kits_its_state_pays_for():
    rules = rule_set("Rescue Maze 2027")
    doc = maze_map(("phi", {}), ("psi", {}), ("omega", {}))
    log = perfect_inputs(rules.effective_layout(), rules.definition, doc)
    by_hand = {
        "in_checkpoint": {"checkpoint@2,1,0#0": True},
        "in_blue": {"blue@1,1,0#0": {"visits": 1}},  # every blue tile once
        "in_victims": {  # harmed 2 kits, stable 1, unharmed none
            "phi@0,0,0#north": {"scored": True, "kits": 2},
            "psi@1,0,0#north": {"scored": True, "kits": 1},
            "omega@2,0,0#north": {"scored": True, "kits": 0},
        },
        "in_lop": 0,
        "in_misid": 0,
        "in_exit": True,
    }
    assert {k: v for k, v in log["inputs"].items() if k in by_hand} == by_hand
    assert maximum_score(rules, doc)["score"] == score_of(rules, doc, by_hand)


@pytest.mark.sweep
def test_a_perfect_maze_run_covers_smileys_too_in_the_same_rule_set():
    rules = rule_set("Rescue Maze 2027")
    doc = maze_map(("smiley", {}), ("smiley", {}))
    doc["elements"][1]["option"] = "stable"
    log = perfect_inputs(rules.effective_layout(), rules.definition, doc)
    kits = {k: v["kits"] for k, v in log["inputs"]["in_victims"].items()}
    assert kits == {"smiley@0,0,0#north": 2, "smiley@1,0,0#north": 1}
    assert maximum_score(rules, doc)["score"] > 0


@pytest.mark.sweep
def test_an_unharmed_smiley_scores_its_identification_and_no_kit_points():
    # The bundled state field lists harmed and stable only: unharmed matches neither, with no error
    rules = rule_set("Rescue Maze 2027")
    doc = maze_map(("smiley", {}))
    doc["elements"][0]["option"] = "unharmed"
    key = "smiley@0,0,0#north"

    def score(**row):
        return score_of(rules, doc, {"in_victims": {key: row}})

    found = score(scored=True)
    assert found > score()
    assert score(scored=True, kits=2) == found
    log = perfect_inputs(rules.effective_layout(), rules.definition, doc)
    assert log["inputs"]["in_victims"][key] == {"scored": True, "kits": 0}


def test_a_fake_target_scores_nothing_even_when_the_judge_marks_it_identified():
    rules = rule_set("Rescue Maze 2027")
    doc = maze_map(("cognitive", {"rings": ["Y"] * 4 + ["K"]}))
    doc["elements"][0]["option"] = "fake"
    key = "cognitive@0,0,0#north"
    ticked = {"in_victims": {key: {"scored": True, "kits": 0}}}  # a log from before the change
    assert score_of(rules, doc, ticked) == score_of(rules, doc, {})
    assert not perfect_inputs(rules.effective_layout(), rules.definition, doc)["inputs"].get(
        "in_victims"
    )
    assert maximum_score(rules, doc)["score"] == maximum_score(rules, maze_map())["score"]


@pytest.mark.sweep
def test_a_rule_set_with_an_extra_ticks_input_adds_its_points():
    graph = copy.deepcopy(ENTRIES["Rescue Line 2027"]["definition"])
    graph["nodes"] += [
        {"id": "in_cone", "type": "ticks", "label": "Cone", "settings": {}, "binds": ""},
        {"id": "cone_each", "type": "number", "label": "7 each", "settings": {"value": "7"}},
        {"id": "cone_out", "type": "multiply", "label": "Cone points", "settings": {}},
    ]
    graph["links"] += [
        {
            "id": "c1",
            "type": "number",
            "from": {"node": "in_cone", "port": "ticked"},
            "to": {"node": "cone_out", "port": "factors"},
        },
        {
            "id": "c2",
            "type": "number",
            "from": {"node": "cone_each", "port": "value"},
            "to": {"node": "cone_out", "port": "factors"},
        },
        {
            "id": "c3",
            "type": "number",
            "from": {"node": "cone_out", "port": "out"},
            "to": {"node": "sum_el.out", "port": "terms"},
        },
    ]
    with_cone, plain = rule_set("Rescue Line 2027", graph), rule_set("Rescue Line 2027")
    cone = {"id": "cone", "name": "Cone", "placement": "icon", "link": {"input": "in_cone"}}
    # a zone (the walled corner cell (2, 1)) is what makes the rescued live victim count
    zone = {(2, 0): {"zone_entrance": "south"}}
    doc = line_doc(
        ["h* h goal", ". . ."],
        {(1, 0): {"cone": 1}, **zone},
        walls=[(2, 1, "west")],
        extra_types=[cone],
    )
    extra = maximum_score(with_cone, doc)["score"] - maximum_score(plain, doc)["score"]
    assert extra == 10  # 7 points, times the 1.4 of the evacuated live victim


@pytest.mark.sweep
def test_the_judges_own_counts_are_the_best_case_not_the_lowest_or_highest_number():
    """Lack of progress 0; the same Maze map earns less when a victim is left unidentified."""
    rules = rule_set("Rescue Maze 2027")
    doc = maze_map(("phi", {}))
    perfect = maximum_score(rules, doc)["score"]
    inputs = perfect_inputs(rules.effective_layout(), rules.definition, doc)["inputs"]
    inputs["in_victims"]["phi@0,0,0#north"] = {"scored": False, "kits": 0}
    assert score_of(rules, doc, inputs) < perfect


def test_no_rule_set_or_a_league_without_a_map_has_no_maximum():
    assert maximum_score(None, line_map()) is None
    assert maximum_score(rule_set("Rescue Line 2027"), None) is None
    assert maximum_score(rule_set("Rescue Simulation 2027"), None) is None
    assert maximum_score(rule_set("Rescue Maze 2027"), line_map()) is None  # another league's map


def test_rules_that_cannot_score_raise_a_named_error():
    graph = copy.deepcopy(ENTRIES["Rescue Line 2027"]["definition"])
    next(n for n in graph["nodes"] if n["id"] == "pp_obstacle.each")["settings"]["value"] = (
        "99999999999"  # a score no run can hold
    )
    with pytest.raises(MaximumScoreError):
        maximum_score(rule_set("Rescue Line 2027", graph), line_map())
