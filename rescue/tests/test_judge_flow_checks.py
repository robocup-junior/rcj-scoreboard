"""The flows of a judge screen: what a group is drawn as (repeat), the Checks every flow gets, and the
facts of the map the flows read. What a flow does to a score is the score rules' (test_judge_flow_rules)."""

import copy
import json

import pytest

from rescue.judge import bundle, designer_state, flow_checks, flows, screen
from rescue.rules import library
from rescue.rules.layout.starter import starter
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory
from rescue.tests.maze_map_editor_helpers import _maze_map_document, _maze_stage
from rescue.tests.views_helpers import _map_with_two_checkpoints, _run_stage

RULES = {
    e["name"]: e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
TEMPLATES = {
    e["name"]: e["layout"]
    for e in json.loads(library.BUNDLED_TEMPLATES.read_text(encoding="utf-8"))["templates"]
}


def line(linked=True):
    graph = RULES["Rescue Line 2026"]
    targets = screen.Targets.of(graph, starter(graph), {})
    doc = screen.read(TEMPLATES["Rescue Line 2026"])
    return (screen.link(doc, targets) if linked else doc), targets


def levels(found):
    return sorted((c["level"], c["sel"]) for c in found)


def checks_of(doc, targets=None, league="line", linked=True):
    return flow_checks.flow_checks(doc, league=league, linked=linked, targets=targets)


def add_node(doc, flow_key, **node):
    flow = doc["flows"][flow_key]
    node = {"x": 0, "y": 0, **({"tgt": None} if node["type"] == "act" else {}), **node}
    flow["nodes"].append(node)
    return node["id"]


def wire(doc, key, a, b):
    doc["flows"][key]["links"].append({"from": a, "to": b})


def node(doc, key, ident):
    return next(n for n in doc["flows"][key]["nodes"] if n["id"] == ident)


# --- what a group is drawn as -------------------------------------------------------------------


def test_the_run_flow_says_how_often_a_group_is_drawn_and_whether_it_is_at_all():
    doc, _ = line()
    assert flows.repeats(doc) == {
        "sc_stretch": "stretch",
        "sc_last": "once",
    }  # the zone: a condition
    run = doc["flows"]["run"]
    run["links"] = [link for link in run["links"] if link["to"] != "r2"]  # nothing feeds the show
    assert flows.repeat_of(doc, "sc_stretch") is None
    wire(doc, "run", "r1", "r5")  # a stretch loop reaches the zone's show as well as its condition
    assert flows.repeat_of(doc, "sc_last") == "stretch"


def test_a_group_reached_by_a_switch_is_drawn_as_the_group_whose_tile_it_takes():
    doc, _ = line()
    doc["layouts"]["scoring"] = {
        d: [t for t in ts if t["ref"] != "g:sc_last"] for d, ts in doc["layouts"]["scoring"].items()
    }
    run = doc["flows"]["run"]
    run["nodes"] = [n for n in run["nodes"] if n["id"] != "r5"]  # the zone is shown by no one
    run["links"] = [link for link in run["links"] if link["to"] != "r5"]
    assert flows.shown_groups(doc) == {"sc_stretch"} and flows.repeat_of(doc, "sc_last") is None
    add_node(doc, "sc_stretch", id="s1", type="act", do="switch", tgt="g:sc_last", scope="tile")
    wire(doc, "sc_stretch", "n2", "s1")
    assert flows.shown_groups(doc) == {"sc_stretch", "sc_last"}
    assert flows.repeat_of(doc, "sc_last") == "stretch"


def test_a_questions_answers_are_kept_per_stretch_per_tile_or_per_run_as_its_group_is_drawn():
    doc, _ = line()
    assert flows.per_of(doc, "reached") == "round"
    assert flows.per_of(doc, "in_exit") == "run"
    node(doc, "run", "r1")["over"] = "tiles"
    assert flows.per_of(doc, "reached") == "tile"


# --- the Checks ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(TEMPLATES))
def test_a_bundled_template_has_no_problem_in_its_flows(name):
    doc = screen.read(TEMPLATES[name])
    league = "maze" if "Maze" in name else "line"
    assert checks_of(doc, league=league, linked=False) == []


def test_the_stage_copy_of_the_line_template_needs_nothing_either():
    doc, targets = line()
    assert checks_of(doc, targets) == []


@pytest.mark.parametrize(
    ("change", "level", "said"),
    [
        (lambda d: node(d, "run", "r1").update(until="never"), "must", "has no exit"),
        (lambda d: node(d, "run", "r1").update(over="tiles"), "note", "no tile the judge picks"),
        (lambda d: node(d, "sc_stretch", "n4").update(do="show"), "must", "“Show” needs a target"),
        (lambda d: node(d, "sc_stretch", "n5").update(n=None), "must", "whole number"),
        (lambda d: node(d, "sc_stretch", "n5").update(n=-1), "must", "whole number"),
        (
            lambda d: node(d, "sc_stretch", "n5").update(tgt="i:in_nothing"),
            "must",
            "needs a target",
        ),
        (
            lambda d: node(d, "sc_stretch", "n5").update(tgt="b:reached"),
            "must",
            "linked to no rule input",
        ),
        (lambda d: node(d, "sc_stretch", "n2").update(val="blue"), "must", "one of the answers"),
        (
            lambda d: node(d, "sc_stretch", "n1").update(block="in_stretches.lop"),
            "must",
            "no answer to read",
        ),
        (lambda d: node(d, "sc_stretch", "n1").update(block="gone"), "must", "Pick a block"),
        (lambda d: wire(d, "sc_stretch", "n4", "n2"), "must", "nothing can follow"),
        (lambda d: wire(d, "sc_stretch", "n2", "n1"), "must", "in a circle"),
        (lambda d: wire(d, "sc_stretch", "n1", "n4"), None, None),  # an act can take a source: fine
        (
            lambda d: add_node(d, "sc_stretch", id="c9", type="cond", op="is", val="yes"),
            "todo",
            "no input",
        ),
        (lambda d: add_node(d, "sc_stretch", id="a9", type="and"), "todo", "two or more"),
        (
            lambda d: add_node(d, "sc_stretch", id="s9", type="act", do="advance"),
            "todo",
            "never runs",
        ),
        (
            lambda d: add_node(d, "sc_stretch", id="l9", type="loop", over="once", until="sign"),
            "must",
            "belong in the Run flow",
        ),
        (lambda d: wire(d, "sc_stretch", "n3", "n2"), "must", "takes one input"),
    ],
)
def test_a_flow_that_does_not_hold_together_gets_the_check_the_prototype_gives(change, level, said):
    doc, targets = line()
    change(doc)
    found = checks_of(doc, targets)
    if level is None:
        assert found == []
        return
    assert any(c["level"] == level and said in c["text"] for c in found), found
    assert all(
        c["sel"].startswith("node:") for c in found if c["level"] == level and said in c["text"]
    )


def test_a_score_action_in_a_group_the_run_flow_never_shows_cannot_run():
    doc, targets = line()
    run = doc["flows"]["run"]
    run["links"] = [link for link in run["links"] if link["to"] != "r2"]
    found = checks_of(doc, targets)
    assert ("must", "node:sc_stretch:n5") in levels(found)
    assert ("must", "grp:sc_stretch") in levels(found)  # and its answer is read elsewhere or scored
    assert not any(c["sel"] == "grp:sc_last" for c in found)


def test_a_group_nothing_shows_is_a_note_unless_something_in_it_works():
    doc, targets = line()
    doc["flows"]["run"]["links"] = [
        link for link in doc["flows"]["run"]["links"] if link["to"] != "r5"
    ]
    assert [c for c in checks_of(doc, targets) if c["sel"] == "grp:sc_last"] == [
        {
            "level": "note",
            "text": "The Run flow does not show group Evacuation zone, so the judge never sees it.",
            "sel": "grp:sc_last",
        }
    ]


def test_an_answer_read_by_a_score_action_must_be_a_question_with_rules():
    doc, targets = line()
    exit_block = next(b for b in doc["blocks"] if b["id"] == "in_exit")
    exit_block["kind"], exit_block["link"] = (
        "yesno",
        {"input": "in_exit"},
    )  # a Yes/No that fills an input
    node(doc, "sc_stretch", "n1")["block"] = "in_exit"
    found = checks_of(doc, targets)
    assert any("A score action can only read" in c["text"] for c in found)
    assert not any(
        "A score action can only read" in c["text"] for c in checks_of(doc, None, linked=False)
    )


def test_an_answer_from_a_group_that_is_not_on_the_page_of_the_reading_group_cannot_have_been_given():
    doc, targets = line()
    doc["groups"].append({"id": "side", "label": "Side", "members": ["x"]})
    doc["blocks"].append(
        {"id": "x", "kind": "button", "label": "X", "enter": "button", "link": None}
    )
    doc["flows"]["side"] = flows.empty_flow()
    add_node(doc, "sc_last", id="q1", type="src", key="answer", block="x")
    found = checks_of(doc, targets)
    assert any(
        c["level"] == "must" and "is not on the" in c["text"] and c["sel"] == "node:sc_last:q1"
        for c in found
    )


def test_a_loop_over_stretches_on_a_maze_is_a_must_fix():
    doc = screen.read(TEMPLATES["Rescue Maze 2026"])
    node(doc, "run", "r1").update(over="stretches")
    assert any(
        "no stretches to loop over" in c["text"]
        for c in checks_of(doc, league="maze", linked=False)
    )
    add_node(doc, "sc_run", id="a1", type="act", do="raise", tgt="i:in_lop", scope="stretch", n=2)
    assert any("has no stretches" in c["text"] for c in checks_of(doc, league="maze", linked=False))


def test_a_hidden_block_no_flow_shows_is_a_note():
    doc = screen.read(TEMPLATES["Rescue Maze 2026"])
    doc["flows"]["sc_tile"]["nodes"] = [
        n for n in doc["flows"]["sc_tile"]["nodes"] if n["id"] != "t3"
    ]
    assert [c["sel"] for c in checks_of(doc, league="maze", linked=False)] == ["blk:blue_visits"]


# --- the document the designer is given ---------------------------------------------------------


@pytest.mark.django_db
def test_the_designer_data_names_what_the_flows_can_read_and_what_the_map_has():
    stage = _run_stage()
    RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    state = designer_state.state(stage)
    assert state["flow_sources"]["m_zone"] == {
        "label": "This stretch holds the evacuation zone",
        "type": "enum",
        "options": [["yes", "Yes"], ["no", "No"]],
        "cat": "Map fact (from the map)",
    }
    assert (
        set(state["flow_sources"]) == set(flows.SOURCES)
        and "options" not in state["flow_sources"]["r_left"]
    )
    assert state["facts_info"] == {"kind": False, "stretches": 3, "tiles": False}
    assert state["bundle"]["score_rules"] == starter(RULES["Rescue Line 2026"])["score_rules"]
    assert [c for c in state["checks"] if c["level"] == "must"] == []


@pytest.mark.django_db
def test_a_line_map_gives_the_flows_its_stretches_with_the_zone_and_the_last_and_its_victims():
    stage = _run_stage()
    RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    part = bundle.build(stage)["map"]
    assert [r["id"] for r in part["rounds"]] == ["cp:1", "cp:2", "last"]
    assert [r["last"] for r in part["rounds"]] == [False, False, True]
    assert [r["zone"] for r in part["rounds"]].count(True) == 1
    assert next(r for r in part["rounds"] if r["zone"])["id"] == "cp:1"  # its entrance is on tile 0
    assert part["facts"] == {"victims": 0} and part["tiles"] == {}


@pytest.mark.django_db
def test_a_maze_map_gives_the_flows_the_kind_and_the_linearity_of_each_tile():
    stage = _maze_stage()
    RescueMazeMapFactory(stage=stage, definition=_maze_map_document())
    part = bundle.build(stage)["map"]
    assert part["rounds"] == [] and part["facts"] == {"victims": 1}
    assert {t: v["kind"] for t, v in part["tiles"].items()}["0,1,0"] == "black"
    assert {v["kind"] for v in part["tiles"].values()} == {"normal", "black"}
    assert set(part["tiles"]) == {"0,0,0", "1,0,0", "0,1,0", "1,1,0"}
    assert designer_state.facts_info(bundle.build(stage)) == {
        "kind": True,
        "stretches": None,
        "tiles": True,
    }


def test_flows_are_copied_not_shared_by_a_read():
    doc, _ = line()
    again = screen.read(copy.deepcopy(doc))
    again["flows"]["run"]["nodes"].clear()
    assert doc["flows"]["run"]["nodes"]
