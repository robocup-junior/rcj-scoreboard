"""The flows of a judge screen: what a group is drawn as (repeat), the Checks every flow gets, and the
facts of the map the flows read. What a flow does to a score is the score rules' (test_judge_flow_rules)."""

import copy
import json
import time

import pytest

from rescue.judge import bundle, designer_state, flow_checks, flows, screen, stretch_checks
from rescue.rules import library
from rescue.rules.layout.starter import starter
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory
from rescue.tests.judge_designer_helpers import LOOP_SCREENS
from rescue.tests.line_map_helpers import design, line_doc
from rescue.tests.maze_map_editor_helpers import _maze_map_document, _maze_stage
from rescue.tests.views_helpers import _map_with_two_checkpoints, _run_stage
from tests.facets import run_facets

pytestmark = pytest.mark.usefixtures("loop_screens")

RULES = {
    e["name"]: e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
}
TEMPLATES = {
    e["name"]: e["layout"]
    for e in json.loads(LOOP_SCREENS.read_text(encoding="utf-8"))["templates"]
}

BUNDLED = {
    e["name"]: e["layout"]
    for e in json.loads(library.BUNDLED_TEMPLATES.read_text(encoding="utf-8"))["templates"]
}


def line(linked=True):
    graph = RULES["Rescue Line 2027"]
    targets = screen.Targets.of(graph, starter(graph), {})
    doc = screen.read(TEMPLATES["Rescue Line 2027"])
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


def _the_run_flow_says_how_often_a_group_is_drawn_and_whether_it_is_at_all():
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


def _a_group_reached_by_a_switch_is_drawn_as_the_group_whose_tile_it_takes():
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


def _a_questions_answers_are_kept_per_stretch_per_tile_or_per_run_as_its_group_is_drawn():
    doc, _ = line()
    assert flows.per_of(doc, "reached") == "round"
    assert flows.per_of(doc, "in_exit") == "run"
    node(doc, "run", "r1")["over"] = "tiles"
    assert flows.per_of(doc, "reached") == "tile"


# --- the Checks ---------------------------------------------------------------------------------


def _a_bundled_template_has_no_problem_in_its_flows(name):
    doc = screen.read(BUNDLED[name])
    league = "maze" if "Maze" in name else "line"
    assert checks_of(doc, league=league, linked=False) == []


def _the_stage_copy_of_the_line_template_needs_nothing_either():
    doc, targets = line()
    assert checks_of(doc, targets) == []


A_FLOW_THAT_DOES_NOT_HOLD_TOGETHER_GETS_THE_CHECK_THE_PROTOTYPE_GIVES_CASES = [
    (lambda d: node(d, "run", "r1").update(until="never"), "must", "has no exit"),
    (lambda d: node(d, "run", "r1").update(over="tiles"), "note", "cannot ask about a stretch"),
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
        lambda d: add_node(d, "sc_stretch", id="c9", type="cond", val="yes"),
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
]


def _a_flow_that_does_not_hold_together_gets_the_check_the_prototype_gives(change, level, said):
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


def _a_score_action_in_a_group_the_run_flow_never_shows_cannot_run():
    doc, targets = line()
    run = doc["flows"]["run"]
    run["links"] = [link for link in run["links"] if link["to"] != "r2"]
    found = checks_of(doc, targets)
    assert ("must", "node:sc_stretch:n5") in levels(found)
    # and its answer is read elsewhere or scored: the fix is a step in the Run flow
    assert ("must", "flow:run") in levels(found)
    assert not any("Evacuation zone" in c["text"] for c in found)


def _a_group_nothing_shows_is_a_note_unless_something_in_it_works():
    doc, targets = line()
    doc["flows"]["run"]["links"] = [
        link for link in doc["flows"]["run"]["links"] if link["to"] != "r5"
    ]
    assert [c for c in checks_of(doc, targets) if c["sel"] == "flow:run"] == [
        {
            "level": "note",
            "text": "The Run flow does not show group Evacuation zone, so the judge never sees it.",
            "sel": "flow:run",
        }
    ]


def _an_answer_read_by_a_score_action_must_be_a_question_with_rules():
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


def _an_answer_from_a_group_that_is_not_on_the_page_of_the_reading_group_cannot_have_been_given():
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


def _a_loop_over_stretches_on_a_maze_is_a_must_fix():
    doc = screen.read(TEMPLATES["Rescue Maze 2027"])
    node(doc, "run", "r1").update(over="stretches")
    assert any(
        "no stretches to loop over" in c["text"]
        for c in checks_of(doc, league="maze", linked=False)
    )
    add_node(doc, "sc_run", id="a1", type="act", do="raise", tgt="i:in_lop", scope="stretch", n=2)
    assert any("has no stretches" in c["text"] for c in checks_of(doc, league="maze", linked=False))


def _a_hidden_block_no_flow_shows_is_a_note():
    doc = screen.read(TEMPLATES["Rescue Maze 2027"])
    doc["flows"]["sc_tile"]["nodes"] = [
        n for n in doc["flows"]["sc_tile"]["nodes"] if n["id"] != "t3"
    ]
    assert [c["sel"] for c in checks_of(doc, league="maze", linked=False)] == [
        "blk:in_blue.visits#hidden"
    ]


def _a_hidden_block_that_scores_and_no_flow_shows_is_a_must_fix():
    doc, targets = line()
    next(b for b in doc["blocks"] if b["id"] == "in_exit")["start_hidden"] = True
    assert [c for c in checks_of(doc, targets) if c["sel"] == "blk:in_exit#hidden"] == [
        {
            "level": "must",
            "text": "Exit bonus reached scores but is hidden at the start and no flow shows it, "
            "so the judge can never enter it.",
            "sel": "blk:in_exit#hidden",
        }
    ]


def _a_hidden_block_a_score_action_fills_is_only_a_note():
    doc, targets = line()
    next(b for b in doc["blocks"] if b["id"] == "in_stretches.lop")["start_hidden"] = True
    found = [c for c in checks_of(doc, targets) if c["sel"] == "blk:in_stretches.lop#hidden"]
    assert [c["level"] for c in found] == ["note"]


# --- where a click on a Check goes -----------------------------------------------------------------


def _a_block_problem_names_the_field_to_fix_and_a_check_reads_as_a_sentence():
    doc, targets = line()
    doc["blocks"].append(
        {"id": "zz_c", "kind": "checkbox", "label": " ", "enter": "checkbox", "link": None}
    )
    doc["blocks"].append(
        {"id": "zz_t", "kind": "text", "label": "", "enter": "buttons", "link": None}
    )
    doc["groups"].append({"id": "zz_g", "label": "Empty", "members": []})
    doc["flows"]["zz_g"] = flows.empty_flow()
    found = {c["sel"]: c["text"] for c in designer_state.checks(doc, targets, "line")}
    assert found["blk:zz_c#label"] == "A block has no label."
    assert found["blk:zz_t#label"] == "An instruction has no text."
    assert "blk:zz_c#link" in found  # linked to nothing: the To do points at the link field
    assert "grp:zz_g#members" in found


# --- the document the designer is given ---------------------------------------------------------


def _the_designer_data_names_what_the_flows_can_read_and_what_the_map_has():
    stage = _run_stage()
    RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    state = designer_state.state(stage)
    assert state["flow_sources"]["m_zone"] == {
        "label": "This stretch holds the evacuation zone",
        "type": "enum",
        "options": [["yes", "Yes"], ["no", "No"]],
        "cat": "Map fact (from the map)",
        "leagues": ["line"],
    }
    assert set(state["flow_sources"]) == set(
        flows.sources_for("line")
    )  # a Line stage: no tile facts
    assert "options" not in state["flow_sources"]["r_left"]
    assert state["facts_info"] == {"kind": False, "stretches": 3, "tiles": False}
    assert state["bundle"]["score_rules"] == starter(RULES["Rescue Line 2027"])["score_rules"]
    assert [c for c in state["checks"] if c["level"] == "must"] == []


def _the_map_rows_are_the_elements_and_tile_graphics_that_link_to_an_input():
    stage = _run_stage()
    straight = design({"west": "east", "east": "west"}, links=[{"input": "in_gap", "count": 1}])
    RescueMapFactory(
        stage=stage,
        definition=line_doc(
            ["h* h gap h"], {(1, 0): {"speedbump": True}}, extra_designs={"gap": straight}
        ),
    )
    rows = {(r["type"], r["input"], r["tile"]) for r in bundle.build(stage)["map"]["rows"]}
    assert rows == {("speedbump", "in_speedbump", "1,0,0"), (None, "in_gap", "2,0,0")}


def _a_line_map_gives_the_flows_its_stretches_with_the_zone_and_the_last_and_its_victims():
    stage = _run_stage()
    RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    part = bundle.build(stage)["map"]
    assert [r["id"] for r in part["rounds"]] == ["cp:1", "cp:2", "last"]
    assert [r["last"] for r in part["rounds"]] == [False, False, True]
    assert [r["zone"] for r in part["rounds"]].count(True) == 1
    assert next(r for r in part["rounds"] if r["zone"])["id"] == "cp:1"  # its entrance is on tile 0
    assert part["facts"] == {"victims": 0} and part["tiles"] == {}


def _a_maze_map_gives_the_flows_the_kind_and_the_linearity_of_each_tile():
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


def _flows_are_copied_not_shared_by_a_read():
    doc, _ = line()
    again = screen.read(copy.deepcopy(doc))
    again["flows"]["run"]["nodes"].clear()
    assert doc["flows"]["run"]["nodes"]


# --- what the compiled rules would be refused for -----------------------------------------------


def _a_score_action_whose_scope_does_not_fit_its_input_is_a_must_fix_on_that_action():
    doc, targets = line()
    node(doc, "sc_stretch", "n5")["scope"] = "run"  # the whole run, on the rows of a stretch list
    found = checks_of(doc, targets) + designer_state._rule_problems(doc, targets, "line")
    assert any(
        c["level"] == "must"
        and c["sel"] == "node:sc_stretch:n5"
        and "The rows of this list are stretches" in c["text"]
        and c["text"].startswith("“Raise ")
        for c in found
    )


def _a_score_action_on_a_maze_number_in_this_stretch_is_a_must_fix():
    graph = RULES["Rescue Maze 2027"]
    targets = screen.Targets.of(graph, starter(graph), {})
    doc = screen.link(screen.read(TEMPLATES["Rescue Maze 2027"]), targets)
    src = add_node(doc, "sc_run", id="q1", type="src", key="r_clock")
    cond = add_node(doc, "sc_run", id="q2", type="cond", val="yes")
    act = add_node(
        doc, "sc_run", id="q3", type="act", do="raise", tgt="i:in_lop", scope="stretch", n=2
    )
    wire(doc, "sc_run", src, cond)
    wire(doc, "sc_run", cond, act)
    found = designer_state._rule_problems(doc, targets, "maze")
    assert [c["sel"] for c in found] == ["node:sc_run:q3"]
    assert "belongs to a tile or to the run" in found[0]["text"]


A_SOURCE_OF_THE_OTHER_LEAGUE_IS_A_MUST_FIX_ON_ITS_NODE_CASES = [
    ("line", "m_kind"),
    ("maze", "m_zone"),
    ("maze", "r_last"),
]


def _a_source_of_the_other_league_is_a_must_fix_on_its_node(league, key):
    doc, _ = line()
    add_node(doc, "run", id="q1", type="src", key=key)
    found = [c for c in checks_of(doc, league=league, linked=False) if c["sel"] == "node:run:q1"]
    assert [c["level"] for c in found] == ["must"] and "is not a fact of a" in found[0]["text"]


# --- how much a flow may hold ---------------------------------------------------------------


def _a_digit_that_is_not_an_ascii_digit_is_no_number_and_no_crash():
    doc, _ = line()
    flow = doc["flows"]["sc_stretch"]
    flow["nodes"][4]["n"] = "²"
    assert flows.problem(doc["flows"], ["sc_stretch"]) is None
    assert flows.canonical(doc["flows"], ["sc_stretch"])["sc_stretch"]["nodes"][4]["n"] is None
    flow["nodes"][4]["n"] = "9" * 5000  # more digits than any number we keep
    assert flows.canonical(doc["flows"], ["sc_stretch"])["sc_stretch"]["nodes"][4]["n"] is None
    flow["nodes"][4]["n"] = " 12 "
    assert flows.canonical(doc["flows"], ["sc_stretch"])["sc_stretch"]["nodes"][4]["n"] == 12
    flow["nodes"][4]["x"] = "²"
    assert "position" in flows.problem(doc["flows"], ["sc_stretch"])


def _flows_that_are_too_big_are_refused_and_the_most_the_limits_allow_is_kept():
    def big(nodes, links):
        pairs = [(a, b) for a in range(nodes) for b in range(nodes) if a != b][:links]
        return {
            "nodes": [{"id": f"n{i}", "type": "cond", "val": "yes"} for i in range(nodes)],
            "links": [{"from": f"n{a}", "to": f"n{b}"} for a, b in pairs],
        }

    assert "too big" in flows.problem({"run": big(201, 0)}, [])
    assert "too big" in flows.problem({"run": big(30, 401)}, [])
    groups = [f"g{i}" for i in range(61)]
    assert "too big" in flows.problem({g: big(1, 0) for g in groups}, groups)
    spread = [f"g{i}" for i in range(20)]
    assert "too big" in flows.problem({g: big(150, 0) for g in spread}, spread)  # 3000 nodes in all
    # the most the limits allow: 60 flows of 33 nodes and 400 links (a chain with cross links)
    ok = [f"g{i}" for i in range(59)]
    body = {g: big(33, 400) for g in ok}
    body["run"] = big(33, 400)
    assert len(json.dumps(body)) > 400_000
    assert flows.problem(body, ok) is None


def _the_checks_and_derivations_index_each_flow_once_not_once_per_node(monkeypatch):
    doc, targets = line()
    calls = []
    real = flows.in_index
    monkeypatch.setattr(flows, "in_index", lambda flow: calls.append(1) or real(flow))
    flows.repeats(doc)
    assert len(calls) == 1  # the Run flow, for every group
    calls.clear()
    checks_of(doc, targets)
    assert len(calls) <= 3 * len(
        doc["flows"]
    )  # per flow: its checks, its hidden blocks, its groups


def _an_id_a_flow_node_or_a_group_cannot_have_is_refused():
    doc, _ = line()
    doc["flows"]["run"]["nodes"][0]["id"] = '"><img src=x>'
    assert "not one we can use" in flows.problem(doc["flows"], ["sc_stretch"])
    doc, _ = line()
    assert "not one a flow can use" in flows.problem(doc["flows"], ["sc stretch"])
    with pytest.raises(screen.ScreenFormatError, match="not one we can use"):
        bad, _ = line()
        bad["flows"]["sc_stretch"]["nodes"][0]["id"] = "a b"
        screen.read(bad)


def _a_maze_stage_links_the_blue_tile_visits_to_the_visits_of_the_blue_tile_rows():
    from rescue.tests.maze_map_editor_helpers import use_rule_set

    stage = _maze_stage()
    use_rule_set(stage, "Rescue Maze 2027")
    RescueMazeMapFactory(stage=stage, definition=_maze_map_document())
    blocks = {b["id"]: b for b in bundle.build(stage)["screen"]["blocks"]}
    assert blocks["in_blue.visits"]["link"] == {"input": "in_blue", "field": "visits"}
    assert blocks["in_blue.visits"]["start_hidden"] is True
    found = screen.todos_for(stage)
    assert found.count == 0, found.sentence()


def _switched_zone(placed):
    """The Line screen with the evacuation zone switched into the Stretch tile on a No, shown by no Run
    flow step of its own; ``placed``: whether it keeps a tile."""
    doc, targets = line()
    run = doc["flows"]["run"]
    run["nodes"] = [n for n in run["nodes"] if n["id"] != "r5"]
    run["links"] = [link for link in run["links"] if link["to"] != "r5"]
    add_node(doc, "sc_stretch", id="s1", type="act", do="switch", tgt="g:sc_last", scope="run")
    wire(doc, "sc_stretch", "n3", "s1")
    if not placed:
        for devices in doc["layouts"].values():
            for arr in devices.values():
                arr[:] = [t for t in arr if t["ref"] != "g:sc_last"]
    return screen.read(doc), targets


def _a_group_only_a_switch_reaches_needs_no_tile_and_no_check():
    doc, targets = _switched_zone(placed=False)
    assert screen.todos(doc, targets).inputs == []
    assert checks_of(doc, targets) == []


def _a_placed_group_that_a_switch_also_draws_is_a_to_do_naming_both():
    doc, targets = _switched_zone(placed=True)
    [found] = checks_of(doc, targets)
    assert (found["level"], found["sel"]) == ("todo", "tile:g:sc_last@land/scoring")
    assert "Evacuation zone is placed and also replaces Stretch" in found["text"]


def _two_placed_groups_that_switch_to_each_other_get_one_to_do():
    doc, targets = line()
    add_node(doc, "sc_stretch", id="s1", type="act", do="switch", tgt="g:sc_last", scope="run")
    wire(doc, "sc_stretch", "n3", "s1")
    doc["flows"]["sc_last"]["nodes"] = [
        {"id": "b1", "type": "src", "x": 0, "y": 0, "key": "answer", "block": "in_exit"},
        {"id": "b2", "type": "cond", "x": 0, "y": 0, "val": "yes"},
        {
            "id": "b3",
            "type": "act",
            "x": 0,
            "y": 0,
            "do": "switch",
            "tgt": "g:sc_stretch",
            "scope": "run",
        },
    ]
    doc["flows"]["sc_last"]["links"] = [{"from": "b1", "to": "b2"}, {"from": "b2", "to": "b3"}]
    [found] = checks_of(screen.read(doc), targets)
    assert "Remove the switch" in found["text"]


def _a_group_the_map_switches_in_counts_its_blocks_as_reached():
    doc, _ = _switched_zone(placed=False)
    add_node(doc, "sc_stretch", id="z", type="src", key="m_zone")
    add_node(doc, "sc_stretch", id="zy", type="cond", val="yes")
    wire(doc, "sc_stretch", "z", "zy")
    flow = doc["flows"]["sc_stretch"]
    flow["links"] = [link for link in flow["links"] if link["to"] != "s1"]
    wire(doc, "sc_stretch", "zy", "s1")
    assert {"in_order", "in_exit"} <= screen.placed_blocks(screen.read(doc))


def _a_run_flow_switch_on_a_map_fact_takes_the_tile_of_the_group_the_run_flow_shows():
    doc, _ = _switched_zone(placed=False)
    doc["flows"]["sc_stretch"]["links"] = [
        link for link in doc["flows"]["sc_stretch"]["links"] if link["to"] != "s1"
    ]
    add_node(doc, "run", id="z", type="src", key="m_zone")
    add_node(doc, "run", id="zy", type="cond", val="yes")
    add_node(doc, "run", id="s2", type="act", do="switch", tgt="g:sc_last", scope="tile")
    wire(doc, "run", "z", "zy")
    wire(doc, "run", "zy", "s2")
    doc = screen.read(doc)
    assert flows.root_slot(doc, "sc_last") == "sc_stretch"
    assert flows.repeat_of(doc, "sc_last") == "stretch" and "sc_last" in flows.shown_groups(doc)
    assert {"in_order", "in_exit"} <= screen.placed_blocks(doc)


# --- stretches nobody can answer ----------------------------------------------------------------

#: A course that goes on after its last checkpoint, without a zone and with one before the first
#: checkpoint (so the zone stretch ends in a checkpoint).
FLAT = line_doc(["h* h h h"], {(1, 0): {"checkpoint": True}})
ZONED = line_doc(["h* h h h"], {(0, 0): {"zone_entrance": "south"}, (1, 0): {"checkpoint": True}})


def _without(doc, block):
    doc["blocks"] = [b for b in doc["blocks"] if b["id"] != block]
    for group in doc["groups"]:
        group["members"] = [m for m in group["members"] if m != block]
    for flow in doc["flows"].values():
        gone = {n["id"] for n in flow["nodes"] if n.get("tgt") == f"b:{block}"}
        flow["nodes"] = [n for n in flow["nodes"] if n["id"] not in gone]
        flow["links"] = [x for x in flow["links"] if x["to"] not in gone]


def _switch_the_zone_stretch(doc):
    add_node(doc, "run", id="z", type="src", key="m_zone")
    add_node(doc, "run", id="zy", type="cond", val="yes")
    add_node(doc, "run", id="s2", type="act", do="switch", tgt="g:sc_last", scope="tile")
    wire(doc, "run", "z", "zy")
    wire(doc, "run", "zy", "s2")


def _disable_reached(doc, *, enabled_by_the_clock):
    add_node(doc, "run", id="d", type="act", do="disable", tgt="b:reached")
    wire(doc, "run", "r1", "d")
    if enabled_by_the_clock:
        add_node(doc, "run", id="c", type="src", key="r_clock")
        add_node(doc, "run", id="cy", type="cond", val="yes")
        add_node(doc, "run", id="e", type="act", do="enable", tgt="b:reached")
        wire(doc, "run", "c", "cy")
        wire(doc, "run", "cy", "e")


def _switch_by_the_clock_first(doc):
    add_node(doc, "run", id="c", type="src", key="r_clock")
    add_node(doc, "run", id="cy", type="cond", val="yes")
    add_node(doc, "run", id="s1", type="act", do="switch", tgt="g:sc_stretch", scope="tile")
    wire(doc, "run", "c", "cy")
    wire(doc, "run", "cy", "s1")
    _switch_the_zone_stretch(doc)


def _stretch_group_on_start(doc):
    for device, placed in doc["layouts"]["scoring"].items():
        doc["layouts"]["start"].setdefault(device, []).extend(
            t for t in placed if t["ref"] == "g:sc_stretch"
        )
        placed[:] = [t for t in placed if t["ref"] != "g:sc_stretch"]


A_STRETCH_WHOSE_QUESTION_CANNOT_BE_ANSWERED_IS_A_MUST_FIX_CASES = [
    (lambda d: None, [], []),
    (
        lambda d: _without(d, "finished"),
        [("without an evacuation zone", "Reached the end", "grp:sc_stretch#members")],
        [],
    ),
    (
        lambda d: _without(d, "reached"),
        [("ending in a checkpoint", "Checkpoint reached", "grp:sc_stretch#members")],
        [("evacuation zone stretch", "Checkpoint reached", "grp:sc_stretch#members")],
    ),
    (
        _switch_the_zone_stretch,
        [],
        [("evacuation zone stretch", "a switch draws another group", "node:run:s2")],
    ),
    (_switch_by_the_clock_first, [], []),
    (lambda d: _disable_reached(d, enabled_by_the_clock=True), [], []),
    (
        lambda d: _disable_reached(d, enabled_by_the_clock=False),
        [("ending in a checkpoint", "it is disabled there", "node:run:d")],
        [("evacuation zone stretch", "it is disabled there", "node:run:d")],
    ),
    (
        lambda d: node(d, "run", "r1").update(over="tiles"),
        [
            ("ending in a checkpoint", "repeats for each tile", "flow:run"),
            ("without an evacuation zone", "repeats for each tile", "flow:run"),
        ],
        [("evacuation zone stretch", "repeats for each tile", "flow:run")],
    ),
    (
        _stretch_group_on_start,
        [
            ("ending in a checkpoint", "Scoring page", "pal:g:sc_stretch@land/scoring"),
            ("without an evacuation zone", "Scoring page", "pal:g:sc_stretch@land/scoring"),
        ],
        [("evacuation zone stretch", "Scoring page", "pal:g:sc_stretch@land/scoring")],
    ),
    (
        lambda d: next(b for b in d["blocks"] if b["id"] == "in_exit").update(start_hidden=True),
        [],
        [("The last stretch", "Exit bonus reached", "blk:in_exit#hidden")],
    ),
]


def _a_stretch_whose_question_cannot_be_answered_is_a_must_fix(change, flat, zoned):
    doc, targets = line()
    change(doc)
    for course, expected in ((FLAT, flat), (ZONED, zoned)):
        found = stretch_checks.checks(doc, targets, [course])
        assert [c["sel"] for c in found] == [sel for _, _, sel in expected], found
        for check, (kind, question, _) in zip(found, expected, strict=True):
            assert check["level"] == "must"
            assert kind in check["text"] and question in check["text"], check["text"]


def _the_exit_tick_is_read_from_the_types_each_map_embeds():
    doc, targets = line()
    targets.nodes["in_exit"] = {**targets.nodes["in_exit"], "binds": ""}
    course = line_doc(
        ["h* h h h"],
        {(0, 0): {"zone_entrance": "south"}, (2, 0): {"zone_exit": "south"}},
    )
    linked = copy.deepcopy(course)
    exit_type = next(t for t in linked["types"] if t["id"] == "zone_exit")
    exit_type["link"] = {"input": "in_exit", "values": {}}
    targets.types = {t["id"]: t for t in linked["types"]}
    assert not stretch_checks.checks(doc, targets, [linked])
    [check] = stretch_checks.checks(doc, targets, [course])
    assert "update the map's element types" in check["text"]


def _the_bundled_line_screen_guards_a_checkpoint_after_the_evacuation_zone():
    """It draws the zone's own group in the zone stretch and never asks *Checkpoint reached* there,
    so a map with a checkpoint after the zone gets the Must fix; maps without one need nothing."""
    graph = RULES["Rescue Line 2027"]
    targets = screen.Targets.of(graph, starter(graph), {})
    doc = screen.link(screen.read(BUNDLED["Rescue Line 2027"]), targets)

    assert stretch_checks.checks(doc, targets, [FLAT]) == []
    (found,) = stretch_checks.checks(doc, targets, [ZONED])
    assert found["level"] == "must" and "Checkpoint reached" in found["text"]


def test_how_a_group_is_drawn():
    _the_run_flow_says_how_often_a_group_is_drawn_and_whether_it_is_at_all()
    _a_group_reached_by_a_switch_is_drawn_as_the_group_whose_tile_it_takes()
    _a_questions_answers_are_kept_per_stretch_per_tile_or_per_run_as_its_group_is_drawn()


def test_a_flow_that_does_not_hold_together_gets_the_check_the_prototype_gives():
    for name in BUNDLED:
        _a_bundled_template_has_no_problem_in_its_flows(name)
    _the_stage_copy_of_the_line_template_needs_nothing_either()
    for case in A_FLOW_THAT_DOES_NOT_HOLD_TOGETHER_GETS_THE_CHECK_THE_PROTOTYPE_GIVES_CASES:
        _a_flow_that_does_not_hold_together_gets_the_check_the_prototype_gives(*case)


def test_what_a_flow_shows_reads_and_scores_is_checked():
    _a_score_action_in_a_group_the_run_flow_never_shows_cannot_run()
    _a_group_nothing_shows_is_a_note_unless_something_in_it_works()
    _an_answer_read_by_a_score_action_must_be_a_question_with_rules()
    _an_answer_from_a_group_that_is_not_on_the_page_of_the_reading_group_cannot_have_been_given()
    _a_loop_over_stretches_on_a_maze_is_a_must_fix()
    _a_hidden_block_no_flow_shows_is_a_note()
    _a_hidden_block_that_scores_and_no_flow_shows_is_a_must_fix()
    _a_hidden_block_a_score_action_fills_is_only_a_note()
    _a_block_problem_names_the_field_to_fix_and_a_check_reads_as_a_sentence()
    _a_score_action_whose_scope_does_not_fit_its_input_is_a_must_fix_on_that_action()
    _a_score_action_on_a_maze_number_in_this_stretch_is_a_must_fix()
    for league, key in A_SOURCE_OF_THE_OTHER_LEAGUE_IS_A_MUST_FIX_ON_ITS_NODE_CASES:
        _a_source_of_the_other_league_is_a_must_fix_on_its_node(league, key)


def test_the_limits_and_ids_of_a_posted_flow(monkeypatch):
    _flows_are_copied_not_shared_by_a_read()
    _a_digit_that_is_not_an_ascii_digit_is_no_number_and_no_crash()
    _flows_that_are_too_big_are_refused_and_the_most_the_limits_allow_is_kept()
    _an_id_a_flow_node_or_a_group_cannot_have_is_refused()
    _the_checks_and_derivations_index_each_flow_once_not_once_per_node(monkeypatch)


@pytest.mark.django_db
def test_the_designer_and_the_bundle_give_the_flows_what_the_map_has():
    run_facets(
        {},
        _the_designer_data_names_what_the_flows_can_read_and_what_the_map_has,
        _the_map_rows_are_the_elements_and_tile_graphics_that_link_to_an_input,
        _a_line_map_gives_the_flows_its_stretches_with_the_zone_and_the_last_and_its_victims,
        _a_maze_map_gives_the_flows_the_kind_and_the_linearity_of_each_tile,
        _a_maze_stage_links_the_blue_tile_visits_to_the_visits_of_the_blue_tile_rows,
    )


def test_a_switch_draws_a_group_in_the_tile_of_another():
    _a_group_only_a_switch_reaches_needs_no_tile_and_no_check()
    _a_placed_group_that_a_switch_also_draws_is_a_to_do_naming_both()
    _two_placed_groups_that_switch_to_each_other_get_one_to_do()
    _a_group_the_map_switches_in_counts_its_blocks_as_reached()
    _a_run_flow_switch_on_a_map_fact_takes_the_tile_of_the_group_the_run_flow_shows()


def test_a_stretch_whose_question_cannot_be_answered_is_a_must_fix():
    for case in A_STRETCH_WHOSE_QUESTION_CANNOT_BE_ANSWERED_IS_A_MUST_FIX_CASES:
        _a_stretch_whose_question_cannot_be_answered_is_a_must_fix(*case)
    _the_exit_tick_is_read_from_the_types_each_map_embeds()
    _the_bundled_line_screen_guards_a_checkpoint_after_the_evacuation_zone()


def test_a_group_with_a_block_kept_per_stretch_is_per_stretch_without_a_loop():
    """The shipped Line 2027 Run flow has no stretch loop; a question added to its Stretch group, or to
    the Evaczone group switched into that group's tile, is still asked per stretch."""
    targets = screen.Targets.of(RULES["Rescue Line 2027"], starter(RULES["Rescue Line 2027"]), {})
    doc = screen.link(screen.read(BUNDLED["Rescue Line 2027"]), targets)
    stretch = targets.per_stretch(doc["blocks"])
    assert {flows.per_of(doc, block, stretch) for block in ("finished", "in_exit")} == {"round"}
    assert flows.repeat_of(doc, "sc_stretch") == "once"  # the Run flow alone says no more


def test_the_stretch_checks_work_each_node_out_once():
    """A lattice of `and` nodes 4 wide and 11 deep has 4^11 paths: worked out per path it took half a
    minute."""
    doc, targets = line()
    run = doc["flows"]["run"]
    below = [f"s{i}" for i in range(4)]
    run["nodes"] += [{"id": i, "type": "src", "key": "m_has_zone"} for i in below]
    for depth in range(11):
        row = [f"a{depth}_{i}" for i in range(4)]
        run["nodes"] += [{"id": i, "type": "and"} for i in row]
        run["links"] += [{"from": a, "to": b} for a in below for b in row]
        below = row
    run["nodes"].append({"id": "z", "type": "act", "do": "hide", "tgt": "b:reached"})
    run["links"] += [{"from": a, "to": "z"} for a in below]
    started = time.monotonic()
    stretch_checks.checks(doc, targets)
    assert time.monotonic() - started < 2
