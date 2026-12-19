"""The stage's judge screen designer: who sees the tile, what Save writes where (the stage's screen,
the rule set's controls), what it refuses, and the library templates. What a screen means is tested
in test_judge_screen.py; what a rule does to a score in the evaluator's tests."""

import copy
import json

import pytest

from rescue.judge import bundle, designer_state, screen
from rescue.judge.models import RescueJudgeScreen
from rescue.rules.models import RescueStageRules
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory
from rescue.tests.rules_helpers import host_client, messages, stage_url
from rescue.tests.views_helpers import _map_with_two_checkpoints, _run_stage, _staff

pytestmark = pytest.mark.django_db

DESIGNER = "rescue:stage_judge_screen"
DATA = "rescue:stage_judge_screen_data"


def post_json(client, stage, body):
    return client.post(stage_url(DATA, stage), json.dumps(body), content_type="application/json")


def opened(client, stage):
    """What the page hands the script (``#jd-data``), as a host's browser would read it."""
    host_client(client, stage.league.tournament)
    return client.get(stage_url(DESIGNER, stage)).context["design"]


def save_body(design, **changes):
    """The body of a Save of the page as opened, with ``changes`` (layout, controls) applied."""
    body = {
        "action": "save",
        "layout": copy.deepcopy(design["bundle"]["screen"]),
        "controls": copy.deepcopy(design["bundle"]["controls"]),
        "tokens": design["tokens"],
    }
    return {**body, **changes}


def reached(body):
    return body["controls"]["reached"]


def labelled(body, ident):
    return next(b for b in body["layout"]["blocks"] if b["id"] == ident)


def tile(body, ref, device="land", page="scoring"):
    return next(t for t in body["layout"]["layouts"][page][device] if t["ref"] == ref)


# --- who sees the tile ----------------------------------------------------------------------------


def test_the_judge_screen_tile_shows_to_whoever_sees_rules_for_line_and_maze_with_rules(client):
    line, maze, sim = (_run_stage(stage_type=t) for t in ("line", "maze", "simulation"))
    tile = "judge-screen/"
    host_client(client, line.league.tournament)
    assert tile in client.get(stage_url("rescue:stage", line)).content.decode()
    client.force_login(_staff(line.league.tournament, "rescue.judge"))
    assert tile not in client.get(stage_url("rescue:stage", line)).content.decode()
    for stage in (maze, sim):
        host_client(client, stage.league.tournament)
        shown = tile in client.get(stage_url("rescue:stage", stage)).content.decode()
        assert shown == (stage is maze)
    RescueStageRules.objects.filter(stage=line).delete()
    host_client(client, line.league.tournament)
    assert tile not in client.get(stage_url("rescue:stage", line)).content.decode()


def test_the_to_do_count_is_the_same_on_the_tile_the_rules_strip_and_the_designer(client):
    stage = _run_stage()
    row = screen.for_stage(stage)
    row.layout["blocks"].append(
        {"id": "el_1", "kind": "checkbox", "label": "Silver strip crossed", "link": None}
    )
    row.save()
    host_client(client, stage.league.tournament)
    tile = client.get(stage_url("rescue:stage", stage)).context["judge_todos"]
    strip = client.get(stage_url("rescue:stage_rules", stage)).context["judge_todos"]
    design = client.get(stage_url(DESIGNER, stage)).context["design"]
    todo_checks = [c for c in design["checks"] if c["level"] == "todo"]
    assert tile.count == strip.count == design["todos"]["count"] == len(todo_checks) > 0
    page = client.get(stage_url("rescue:stage_rules", stage)).content.decode()
    assert f"Judge screen:</strong> {tile.sentence()}" in page


# --- Save: the stage's screen, and the rule set's controls ----------------------------------------


def test_a_presentation_save_stores_the_screen_and_makes_no_new_rule_version(client):
    stage = _run_stage()
    design = opened(client, stage)
    rules = rule_set_for(stage)
    version = rules.current_version()
    body = save_body(design)
    labelled(body, "in_exit")["label"] = "Exit reached"
    resp = post_json(client, stage, body)
    assert resp.status_code == 200 and resp.json()["scores_changed"] is False
    stored = RescueJudgeScreen.objects.get(stage=stage).layout
    assert stored == screen.link(screen.read(body["layout"]), screen.targets_for(stage))
    assert next(b for b in stored["blocks"] if b["id"] == "in_exit")["label"] == "Exit reached"
    rules.refresh_from_db()
    assert rules.layout == {} and rules.current_version() == version


def flow_node(body, node, key="sc_stretch"):
    return next(n for n in body["layout"]["flows"][key]["nodes"] if n["id"] == node)


def test_a_score_action_in_a_flow_goes_to_the_rule_set_and_asks_for_a_re_score(client):
    stage = _run_stage()
    other = _run_stage(league=stage.league)
    rules = rule_set_for(stage)
    RescueStageRules.objects.filter(stage=other).update(rule_set=rules)
    design = opened(client, stage)
    version = rules.current_version()
    body = save_body(design)
    flow_node(body, "n5")["n"] = 4  # No raises the stretch's lack of progress to at least 4, not 3
    resp = post_json(client, stage, body).json()
    assert resp["scores_changed"] is True
    assert {s["name"] for s in resp["rescore"]} == {
        f"{s.league.abbrev} · {s.name}" for s in (stage, other)
    }
    assert all("/rules/rescore/" in s["url"] for s in resp["rescore"])
    rules.refresh_from_db()
    assert {r["value"] for r in rules.layout["score_rules"]} == {
        4
    }  # a rule is shared: the other stage's raise is this one
    assert rules.layout["controls"]["reached"]["when"] == []  # the rules live in the flows now
    assert rules.current_version() != version
    stored = RescueJudgeScreen.objects.get(stage=stage).layout
    assert (
        stored["version"] == 3
        and stored["flows"]["sc_stretch"] == body["layout"]["flows"]["sc_stretch"]
    )


def test_a_screen_action_or_a_label_is_cosmetic_and_makes_no_new_rule_version(client):
    stage = _run_stage()
    rules = rule_set_for(stage)
    design = opened(client, stage)
    version = rules.current_version()
    body = save_body(design)
    flow = body["layout"]["flows"]["sc_stretch"]  # Yes no longer advances
    flow["nodes"] = [n for n in flow["nodes"] if n["id"] != "n4"]
    flow["links"] = [link for link in flow["links"] if link["to"] != "n4"]
    reached(body)["label"] = "Checkpoint passed"
    resp = post_json(client, stage, body).json()
    assert resp["scores_changed"] is False and resp["rescore"] == []
    rules.refresh_from_db()
    assert rules.layout["controls"]["reached"]["label"] == "Checkpoint passed"
    assert rules.current_version() == version


def test_a_question_that_fills_nothing_is_a_control_and_goes_when_its_element_does(client):
    stage = _run_stage()
    design = opened(client, stage)
    body = save_body(design)
    body["layout"]["blocks"].append(
        {
            "id": "ctl_1",
            "kind": "yesno",
            "label": "Robot lifted",
            "enter": "buttons",
            "link": {"control": "ctl_1"},
            "origin": "stage",
        }
    )
    body["controls"]["ctl_1"] = {
        "label": "Robot lifted",
        "kind": "yesno",
        "per": "round",
        "when": [],
    }
    preview = post_json(client, stage, {**body, "action": "preview"}).json()
    assert "ctl_1" in preview["bundle"]["controls"]
    assert post_json(client, stage, body).json()["scores_changed"] is False
    assert (
        rule_set_for(stage).layout["controls"]["ctl_1"]["per"] == "run"
    )  # a block outside a group

    again = save_body(opened(client, stage))
    again["layout"]["blocks"] = [b for b in again["layout"]["blocks"] if b["id"] != "ctl_1"]
    del again["controls"]["ctl_1"]
    assert post_json(client, stage, again).status_code == 200
    assert "ctl_1" not in rule_set_for(stage).layout["controls"]


def test_a_save_over_a_newer_one_is_refused(client):
    stage = _run_stage()
    design = opened(client, stage)
    RescueJudgeScreen.objects.get(stage=stage).save()  # someone saved after the page was opened
    resp = post_json(client, stage, save_body(design))
    assert resp.status_code == 409 and "Someone saved after you opened it" in resp.json()["error"]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda b: labelled(b, "in_exit").update(kind="bogus"), "kind we do not know"),
        (lambda b: labelled(b, "in_exit").update(label=" "), "no label"),
        (
            lambda b: labelled(b, "in_exit").update(link={"input": "in_stretches", "field": "lop"}),
            "cannot be linked",
        ),
        (lambda b: labelled(b, "reached").update(enter="checkbox"), "Yes and No buttons"),
        (lambda b: flow_node(b, "n5").update(n="many"), "whole number"),
        (lambda b: flow_node(b, "n5").update(tgt=None), "needs a target"),
        (lambda b: flow_node(b, "n5").update(tgt="i:nope"), "needs a target"),
        (
            lambda b: flow_node(b, "n5").update(tgt="b:reached"),
            "linked to no rule input",
        ),
        (lambda b: flow_node(b, "n1").update(block="in_stretches.lop"), "has no answer to read"),
        (lambda b: flow_node(b, "n1").update(block=None), "Pick a block"),
        (lambda b: flow_node(b, "r1", "run").update(until="never"), "no exit"),
        (lambda b: b["layout"]["flows"].update(sc_stretch={"nodes": 5}), "malformed"),
        (lambda b: b["controls"].pop("ended"), "needed by the rules"),
        (lambda b: b["layout"].update(version=1), "reload the page"),
    ],
)
def test_a_malformed_or_wrongly_linked_layout_is_refused_and_stores_nothing(client, change, said):
    stage = _run_stage()
    design = opened(client, stage)
    body = save_body(design)
    change(body)
    before = RescueJudgeScreen.objects.get(stage=stage).layout
    resp = post_json(client, stage, body)
    assert resp.status_code == 400 and said in resp.json()["error"]
    assert RescueJudgeScreen.objects.get(stage=stage).layout == before
    assert rule_set_for(stage).layout == {}


# --- templates ------------------------------------------------------------------------------------


def test_start_again_and_update_available_replace_the_presentation(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    row = screen.for_stage(stage)
    template = row.template
    row.layout["blocks"][0]["label"] = "Ours"
    row.save()
    page = stage_url(DESIGNER, stage)
    resp = client.post(page, {"action": "apply", "template": template.pk}, follow=True)
    assert "now follows" in messages(resp)
    row.refresh_from_db()
    assert row.layout["blocks"][0]["label"] == "Lack of progress"

    template.layout = {**template.layout, "chips": []}
    template.source_hash = screen.layout_hash(template.layout)
    template.save()
    assert client.get(page).context["update_available"] is True
    client.post(page, {"action": "update"})
    row.refresh_from_db()
    assert row.layout["chips"] == [] and client.get(page).context["update_available"] is False
    assert client.post(page, {"action": "apply", "template": 0}).status_code == 404


# --- what the page offers -------------------------------------------------------------------------


def test_a_field_every_stretch_has_is_one_target_for_a_rule_and_a_rule_is_written_for_each_list():
    stage = _run_stage()
    targets = screen.targets_for(stage)
    rounds = [t for t in designer_state.rule_targets(targets) if t["round"]]
    assert [t["field"] for t in rounds] == ["lop"]
    assert rounds[0]["inputs"] == targets.rounds() and len(rounds[0]["inputs"]) == 2
    assert {c["what"] for c in designer_state.link_choices(targets) if c["group"] == "types"} == {
        "type"
    }


def test_an_empty_screen_takes_a_new_group_a_block_in_it_and_a_chip_for_an_element_type(client):
    stage = _run_stage()
    RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    rule_set = rule_set_for(stage)
    rule_set.year = 2031  # matches no template: the screen starts empty
    rule_set.save()
    design = opened(client, stage)
    layout = design["bundle"]["screen"]
    assert layout["chips"] == [] and layout["blocks"] == [] and layout["groups"] == []
    types = [c for c in design["choices"] if c["group"] == "types"]
    assert types
    layout["blocks"].append(
        {"id": "blk_1", "kind": "checkbox", "label": "Silver", "enter": "checkbox", "link": None}
    )
    layout["groups"].append(
        {"id": "grp_1", "label": "Extras", "members": ["blk_1"], "repeat": "once", "show": "always"}
    )
    layout["layouts"]["scoring"]["land"].append({"ref": "g:grp_1", "x": 8, "y": 2, "w": 4, "h": 2})
    layout["chips"] = [{"id": "chip_1", "label": types[0]["title"], "link": types[0]["link"]}]
    resp = post_json(client, stage, save_body(design, layout=layout))
    assert resp.status_code == 200
    stored = RescueJudgeScreen.objects.get(stage=stage).layout
    assert stored["groups"][0]["members"] == ["blk_1"]
    assert stored["chips"][0]["link"] == types[0]["link"]
    assert bundle.build(stage)["map"]["chips"]


def test_a_new_question_is_per_round_when_its_block_is_in_a_group_repeated_per_stretch(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    body["layout"]["blocks"].append(
        {
            "id": "asked",
            "kind": "yesno",
            "label": "Asked",
            "enter": "buttons",
            "link": {"control": "asked"},
        }
    )
    body["layout"]["groups"].append({"id": "every", "label": "Every stretch", "members": ["asked"]})
    run = body["layout"]["flows"]["run"]
    run["nodes"] += [
        {"id": "x1", "type": "loop", "x": 0, "y": 500, "over": "stretches", "until": "end"},
        {"id": "x2", "type": "act", "x": 235, "y": 500, "do": "show", "tgt": "g:every"},
    ]
    run["links"].append({"from": "x1", "to": "x2"})
    body["controls"]["asked"] = {"label": "Asked", "kind": "yesno", "per": "run"}
    body["controls"]["reached"]["per"] = "run"  # an existing question keeps what it has
    resp = post_json(client, stage, body)
    assert resp.status_code == 200, resp.json()
    controls = rule_set_for(stage).layout["controls"]
    assert controls["asked"]["per"] == "round" and controls["reached"]["per"] == "round"


# --- the arrangement of a page ----------------------------------------------------------------------


def test_a_moved_tile_is_saved_and_one_on_top_of_another_is_refused(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    tile(body, "f:sc_clock", "phone").update(x=3, w=9)  # the free part of the phone's top row
    assert post_json(client, stage, body).status_code == 200
    stored = RescueJudgeScreen.objects.get(stage=stage).layout
    assert stored["layouts"]["scoring"] == body["layout"]["layouts"]["scoring"]

    again = save_body(opened(client, stage))
    tile(again, "f:sc_clock").update(x=0, y=0)  # on top of the map
    resp = post_json(client, stage, again)
    assert resp.status_code == 400 and "overlap" in resp.json()["error"]


@pytest.mark.parametrize(
    "layout", [[], "text", None, {"format": "rcj-judge-screen", "version": 2, "layouts": 5}]
)
def test_a_layout_that_is_not_a_screen_is_a_refusal_not_a_crash(client, layout):
    stage = _run_stage()
    body = save_body(opened(client, stage), layout=layout)
    assert post_json(client, stage, body).status_code == 400
    assert post_json(client, stage, {**body, "action": "preview"}).status_code == 400


def test_a_block_placed_on_some_devices_only_is_a_note_in_the_checks(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    body["layout"]["layouts"]["scoring"]["phone"] = [
        t for t in body["layout"]["layouts"]["scoring"]["phone"] if t["ref"] != "g:sc_last"
    ]
    preview = post_json(client, stage, {**body, "action": "preview"}).json()
    notes = [c for c in preview["checks"] if c["sel"] == "grp:sc_last"]
    assert [c["level"] for c in notes] == ["note"] and "Phone" in notes[0]["text"]
    assert preview["todos"]["count"] == design_count(stage)


def design_count(stage):
    """The To dos of the stored screen: a Note is not one."""
    return screen.todos_for(stage).count


def test_a_request_nested_too_deep_to_read_is_a_refusal_not_a_crash(client):
    stage = _run_stage()
    opened(client, stage)
    resp = client.post(stage_url(DATA, stage), "[" * 100000, content_type="application/json")
    assert resp.status_code == 400


def test_the_designer_offers_the_time_inputs_and_round_trips_the_clock_link(client):
    stage = _run_stage()
    design = opened(client, stage)
    assert design["time_inputs"] == [{"id": "time1", "label": "Time", "limit": 300}]
    body = save_body(design)
    body["layout"]["clock"] = {"link": {"input": "time1"}}
    assert post_json(client, stage, body).status_code == 200
    assert RescueJudgeScreen.objects.get(stage=stage).layout["clock"] == {
        "link": {"input": "time1"}
    }
    body["layout"]["clock"] = {
        "link": {"input": "in_exit"}
    }  # not a Time input: dropped, not stored
    previewed = post_json(client, stage, {**body, "action": "preview"}).json()["bundle"]
    assert "clock" not in previewed["screen"]  # a tick is no clock: the link is gone
    assert previewed["clock"] == {"input": "time1", "label": "Time"}  # the default Time input


def test_a_changed_clock_link_asks_for_a_re_score_of_this_stage_only(client):
    stage = _run_stage()
    other = _run_stage(league=stage.league)
    rules = rule_set_for(stage)
    rules.definition["nodes"].append(
        {
            "id": "time2",
            "type": "time",
            "label": "Short",
            "settings": {"limit": 120},
            "pos": {"x": 0, "y": 0},
        }
    )
    rules.save()
    RescueStageRules.objects.filter(stage=other).update(rule_set=rules)
    body = save_body(opened(client, stage))
    assert post_json(client, stage, body).json()["scores_changed"] is False
    body = save_body(opened(client, stage))
    body["layout"]["clock"] = {"link": {"input": "time2"}}
    answer = post_json(client, stage, body).json()
    assert answer["scores_changed"] is True
    assert [s["name"] for s in answer["rescore"]] == [f"{stage.league.abbrev} · {stage.name}"]
    assert answer["rescore"][0]["url"].endswith("/rescore/?judged=1")
    body = save_body(opened(client, stage))
    body["layout"]["clock"] = {"link": {"input": "time1"}}  # the first one is the default again
    assert post_json(client, stage, body).json()["scores_changed"] is True
    again = save_body(opened(client, stage))
    assert post_json(client, stage, again).json()["scores_changed"] is False


# --- stages that share a rule set; the bundled templates --------------------------------------


def share_rule_set(stage):
    other = _run_stage(league=stage.league)
    RescueStageRules.objects.filter(stage=other).update(rule_set=rule_set_for(stage))
    return other


def raise_to(body, n):
    flow_node(body, "n5")["n"] = n


def rule_values(stage):
    return sorted(
        (r["id"], r["op"], r.get("value", r.get("n")))
        for r in rule_set_for(stage).layout["score_rules"]
    )


def sibling_flow(other, key="sc_stretch"):
    return RescueJudgeScreen.objects.get(stage=other).layout["flows"][key]


def sibling_node(other, node_id, key="sc_stretch"):
    return next(n for n in sibling_flow(other, key)["nodes"] if n["id"] == node_id)


def add_score_action(body, node_id="s1", n=1):
    """An ``Add n`` to Lack of progress of this stretch when Checkpoint reached is No (as n3 says)."""
    flow = body["layout"]["flows"]["sc_stretch"]
    flow["nodes"].append(
        {
            "id": node_id,
            "type": "act",
            "x": 480,
            "y": 400,
            "do": "add",
            "tgt": "b:in_stretches.lop",
            "scope": "stretch",
            "n": n,
        }
    )
    flow["links"].append({"from": "n3", "to": node_id})


def compiled(stage):
    """What the stored screen of ``stage`` compiles to, without ids: it must be the rule set's rules."""
    from rescue.judge import flow_rules

    targets = screen.targets_for(stage)
    layout = screen.link(RescueJudgeScreen.objects.get(stage=stage).layout, targets)
    return designer_state.bare_rules(flow_rules.compile(layout, targets))


def stored_rules(stage):
    return designer_state.bare_rules(rule_set_for(stage).layout["score_rules"])


def test_editing_a_score_action_changes_the_one_rule_for_every_stage_on_the_rule_set(client):
    stage = _run_stage()
    other = share_rule_set(stage)  # never opened its screen
    body = save_body(opened(client, stage))
    add_score_action(body, "s1", 1)
    assert post_json(client, stage, body).json()["scores_changed"] is True
    assert sibling_node(other, "s1")["n"] == 1  # made from its template, then given the action
    assert [v for k, o, v in rule_values(stage) if k.startswith("sc_stretch.s1")] == [1, 1]

    again = save_body(opened(client, stage))
    next(n for n in again["layout"]["flows"]["sc_stretch"]["nodes"] if n["id"] == "s1")["n"] = 2
    answer = post_json(client, stage, again).json()

    assert answer["scores_changed"] is True
    assert [v for k, o, v in rule_values(stage) if k.startswith("sc_stretch.s1")] == [
        2,
        2,
    ]  # not +3
    assert sibling_node(other, "s1")["n"] == 2
    assert compiled(other) == compiled(stage) == stored_rules(stage)  # both screens make the rules
    assert {s["name"] for s in answer["rescore"]} == {
        f"{s.league.abbrev} · {s.name}" for s in (stage, other)
    }


def test_lowering_a_raise_in_one_stage_lowers_it_in_the_other_too(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    body = save_body(opened(client, stage))
    flow_node(body, "n5")["n"] = 2
    post_json(client, stage, body)
    assert {v for k, o, v in rule_values(stage)} == {2}  # the starter's 3 is replaced, not kept
    assert sibling_node(other, "n5")["n"] == 2
    assert compiled(other) == stored_rules(stage)

    theirs = save_body(opened(client, other))  # the other stage raises it again: for both
    flow_node(theirs, "n5")["n"] = 5
    post_json(client, other, theirs)
    assert {v for k, o, v in rule_values(stage)} == {5}
    assert next(n for n in sibling_flow(stage)["nodes"] if n["id"] == "n5")["n"] == 5


def test_a_score_action_deleted_in_one_stage_is_gone_from_the_rule_set_and_the_other_stage(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    body = save_body(opened(client, stage))
    add_score_action(body)
    post_json(client, stage, body)
    gone = save_body(opened(client, stage))
    flow = gone["layout"]["flows"]["sc_stretch"]
    flow["nodes"] = [n for n in flow["nodes"] if n["id"] != "n5"]  # the raise
    flow["links"] = [k for k in flow["links"] if k["to"] != "n5"]
    assert post_json(client, stage, gone).json()["scores_changed"] is True
    assert {k.rsplit(".", 1)[0] for k, o, v in rule_values(stage)} <= {
        "sc_stretch.s1",
        "sc_stretch",
    }
    assert not any(k.startswith("sc_stretch.n5") for k, o, v in rule_values(stage))
    assert {n["id"] for n in sibling_flow(other)["nodes"]} == {"n1", "n2", "n3", "n4", "n6", "s1"}
    assert compiled(other) == stored_rules(stage)


def test_a_score_action_only_one_stage_has_appears_in_the_other_under_its_id(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    opened(client, other)  # both have opened their screens
    body = save_body(opened(client, stage))
    add_score_action(body, "sk3f9a", 4)
    post_json(client, stage, body)
    node = sibling_node(other, "sk3f9a")
    assert (node["do"], node["n"], node["scope"]) == ("add", 4, "stretch")
    assert {"from": "n3", "to": "sk3f9a"} in sibling_flow(other)["links"]  # with what feeds it
    assert node["y"] > max(n["y"] for n in sibling_flow(other)["nodes"] if n["id"] != "sk3f9a")
    assert compiled(other) == stored_rules(stage)

    # the other stage saves what it now shows: nothing is deleted, nothing changes
    answer = post_json(client, other, save_body(opened(client, other))).json()
    assert answer["scores_changed"] is False
    assert sibling_node(stage, "sk3f9a")["n"] == 4


def test_saving_again_changes_nothing_not_even_the_other_stages_screen(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    body = save_body(opened(client, stage))
    add_score_action(body)
    post_json(client, stage, body)
    seen = RescueJudgeScreen.objects.get(stage=other).updated_at
    version = rule_set_for(stage).current_version()

    answer = post_json(client, stage, save_body(opened(client, stage))).json()

    assert answer["scores_changed"] is False
    assert RescueJudgeScreen.objects.get(stage=other).updated_at == seen
    assert rule_set_for(stage).current_version() == version


def test_a_score_rule_that_an_old_rule_can_express_is_mirrored_in_the_questions_old_format(client):
    from rescue.rules.models import version_hash

    stage = _run_stage()
    body = save_body(opened(client, stage))
    add_score_action(body)  # Add 1 to the stretch's Lack of progress when Checkpoint reached is No
    post_json(client, stage, body)
    rules = rule_set_for(stage)
    when = rules.layout["controls"]["reached"]["when"]
    assert [(w["is"], w["mirror"], [a["op"] for a in w["do"]]) for w in when] == [
        (False, True, ["add"]),  # one per stretch list
        (False, True, ["add"]),
    ]  # the raise has no old form: no mirror
    assert version_hash(rules.definition, rules.layout) == version_hash(
        rules.definition,
        {
            **rules.layout,
            "controls": {c: {**v, "when": []} for c, v in rules.layout["controls"].items()},
        },
    )  # a mirror is not part of the version
    again = post_json(client, stage, save_body(opened(client, stage))).json()
    assert again["scores_changed"] is False
    rules.refresh_from_db()
    assert rules.layout["controls"]["reached"]["when"] == when  # saved twice: the same mirrors


def test_applying_a_template_writes_its_score_actions_through_to_the_other_stages(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    mine = save_body(opened(client, stage))
    flow_node(mine, "n5")["n"] = 5
    post_json(client, stage, mine)
    assert sibling_node(other, "n5")["n"] == 5

    template = RescueJudgeScreen.objects.get(stage=stage).template
    client.post(
        stage_url(DESIGNER, stage), {"action": "apply", "template": template.pk}
    )  # back to 3

    assert {v for k, o, v in rule_values(stage)} == {3}
    assert sibling_node(other, "n5")["n"] == 3


def test_a_save_that_would_give_the_rule_set_too_many_score_rules_is_refused(client, monkeypatch):
    from rescue.rules.layout import score_rules

    stage = _run_stage()
    rules = rule_set_for(stage)
    layout = rules.effective_layout()
    layout["score_rules"] += [  # two of an older age, which no screen owns
        {
            "id": f"old{i}",
            "if": {"all": []},
            "op": "add",
            "input": "in_exit",
            "n": i,
            "scope": "run",
        }
        for i in (1, 2)
    ]
    rules.layout = layout
    rules.save()
    body = save_body(opened(client, stage))
    monkeypatch.setattr(score_rules, "MAX_RULES", 3)  # the screen makes two; with theirs, four
    resp = post_json(client, stage, body)
    assert (
        resp.status_code == 400 and "With the other stages' score actions" in resp.json()["error"]
    )


@pytest.mark.parametrize(
    ("league", "rule_set_name", "entry"),
    [
        ("line", "Rescue Line 2026", False),
        ("line", "Rescue Line Entry 2026", True),
        ("maze", "Rescue Maze 2026", False),
        ("maze", "Rescue Maze 2027", False),
    ],
)
def test_a_stage_that_takes_a_bundled_template_and_saves_it_unchanged_makes_no_new_rule_version(
    client, league, rule_set_name, entry
):
    from rescue.tests.maze_map_editor_helpers import use_rule_set

    stage = _run_stage(stage_type=league)
    rules = use_rule_set(stage, rule_set_name)
    version = rules.current_version()
    answer = post_json(client, stage, save_body(opened(client, stage))).json()
    rules.refresh_from_db()
    assert answer["scores_changed"] is False and answer["rescore"] == []
    assert rules.current_version() == version
    assert screen.for_stage(stage).template.name == rule_set_name


def test_the_preview_shows_the_rules_the_rule_set_will_hold_and_notes_rules_only_other_stages_own(
    client,
):
    stage = _run_stage()
    other = share_rule_set(stage)
    opened(client, other)
    body = save_body(opened(client, stage))
    flow_node(body, "n5")["n"] = 4
    preview = post_json(client, stage, {**body, "action": "preview"}).json()
    assert {r["value"] for r in preview["bundle"]["score_rules"]} == {4}  # not 3 and 4
    assert preview["shared_with"]
    assert not [c for c in preview["checks"] if "Another stage" in c["text"]]

    rules = rule_set_for(stage)  # a rule older than the flows: nobody's screen owns it, no Note
    layout = rules.effective_layout()
    layout["score_rules"] += [
        {"id": "old1", "if": {"all": []}, "op": "add", "input": "in_exit", "n": 1, "scope": "run"}
    ]
    rules.layout = layout
    rules.save()
    body = save_body(opened(client, stage))
    preview = post_json(client, stage, {**body, "action": "preview"}).json()
    assert not [c for c in preview["checks"] if "Another stage" in c["text"]]

    # an action only the other stage's screen has (this one was opened before it was added)
    mine = save_body(opened(client, stage))
    theirs = RescueJudgeScreen.objects.get(stage=other)
    add_score_action({"layout": theirs.layout}, "s9", 1)
    theirs.save()
    layout["score_rules"] += [
        {
            "id": "sc_stretch.s9",
            "if": {"all": []},
            "op": "add",
            "input": "in_exit",
            "n": 1,
            "scope": "run",
        }
    ]
    rules.layout = layout
    rules.save()
    preview = post_json(client, stage, {**mine, "action": "preview"}).json()
    assert [c["text"] for c in preview["checks"] if "Another stage" in c["text"]] == [
        "Another stage on these rules adds 1 score action; they apply to this stage too."
    ]


def test_a_stage_saving_keeps_the_flows_of_a_sibling_whose_screen_is_still_version_2(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    rules = rule_set_for(stage)
    # the rule set as it was before flows: Checkpoint reached has its rules in `when`
    layout = rules.effective_layout()
    layout["controls"]["reached"]["when"] = [
        {"is": True, "do": [{"op": "advance"}]},
        {
            "is": False,
            "do": [{"op": "at_least", "input": "in_stretches", "field": "lop", "value": 3}],
        },
    ]
    layout["score_rules"] = []
    rules.layout = layout
    rules.save()
    row = screen.for_stage(other)
    old = screen.read(row.layout)
    old = {k: v for k, v in old.items() if k != "flows"} | {"version": 2}
    old["groups"] = [
        {**g, "repeat": "stretch" if g["id"] == "sc_stretch" else "once", "show": "always"}
        for g in old["groups"]
    ]
    row.layout = old
    row.save()

    assert post_json(client, stage, save_body(opened(client, stage))).status_code == 200

    row.refresh_from_db()
    stored = row.layout
    assert stored["version"] == 3  # stored as it was read, before the questions lost their rules
    acts = {n["do"] for n in stored["flows"]["sc_stretch"]["nodes"] if n["type"] == "act"}
    assert acts == {"advance", "raise"}
    assert rule_set_for(stage).layout["controls"]["reached"]["when"] == []


def test_a_template_whose_score_actions_the_rules_refuse_leaves_the_old_rules_and_says_why(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    flow_node(body, "n5")["n"] = 4
    post_json(client, stage, body)
    template = RescueJudgeScreen.objects.get(stage=stage).template
    template.layout["flows"]["sc_stretch"]["nodes"][4]["scope"] = (
        "run"  # a run-wide raise of a stretch field
    )
    template.save()
    rules = rule_set_for(stage)

    resp = client.post(
        stage_url(DESIGNER, stage), {"action": "apply", "template": template.pk}, follow=True
    )

    rules.refresh_from_db()
    assert {r["value"] for r in rules.layout["score_rules"]} == {4}  # not replaced
    assert "not changed" in messages(resp) or "were not changed" in "".join(
        str(m) for m in resp.context["messages"]
    )


def test_a_stage_that_joined_later_does_not_put_its_templates_values_back(client, monkeypatch):
    from rescue.judge import flow_share

    stage = _run_stage()
    body = save_body(opened(client, stage))
    flow_node(body, "n5")["n"] = 2
    post_json(client, stage, body)

    late = share_rule_set(stage)  # joins after: its screen is made from the template ...
    row = RescueJudgeScreen.objects.filter(stage=late).first()
    assert row is None
    opened(client, late)
    assert (
        sibling_node(late, "n5")["n"] == 2
    )  # ... and takes what the stages sharing the rules agreed on

    with (
        monkeypatch.context() as m
    ):  # even a screen that still says 3 changes nothing by being saved
        m.setattr(flow_share, "adopt_shared", lambda *a, **k: None)
        third = share_rule_set(stage)
        fresh = screen.for_stage(third)
    assert (
        next(n for n in fresh.layout["flows"]["sc_stretch"]["nodes"] if n["id"] == "n5")["n"] == 3
    )
    moved = save_body(opened(client, third))
    tile(moved, "f:sc_clock", "phone").update(w=6)  # a block moved, nothing about scores
    assert post_json(client, third, moved).json()["scores_changed"] is False
    assert {v for k, o, v in rule_values(stage)} == {2}
    assert sibling_node(stage, "n5")["n"] == 2 and sibling_node(late, "n5")["n"] == 2


def add_question(body, block_id="ask1", kind="yesno", link=None):
    body["layout"]["blocks"].append(
        {
            "id": block_id,
            "kind": kind,
            "label": "Asked",
            "enter": "buttons" if kind == "yesno" else "stepper",
            "link": link if link is not None else {"control": block_id},
            "origin": "stage",
        }
    )
    if kind == "yesno":
        body["controls"][block_id] = {"label": "Asked", "kind": "yesno", "per": "round"}


def test_an_action_that_reads_a_yes_no_question_the_other_stage_lacks_brings_the_question_along(
    client,
):
    stage = _run_stage()
    other = share_rule_set(stage)
    opened(client, other)
    body = save_body(opened(client, stage))
    add_question(body)
    flow = body["layout"]["flows"]["sc_stretch"]
    flow["nodes"] += [
        {"id": "sq1", "type": "src", "x": 0, "y": 500, "key": "answer", "block": "ask1"},
        {"id": "sq2", "type": "cond", "x": 235, "y": 500, "op": "is", "val": "yes"},
        {
            "id": "sq3",
            "type": "act",
            "x": 470,
            "y": 500,
            "do": "add",
            "tgt": "b:in_stretches.lop",
            "scope": "stretch",
            "n": 1,
        },
    ]
    flow["links"] += [{"from": "sq1", "to": "sq2"}, {"from": "sq2", "to": "sq3"}]
    resp = post_json(client, stage, body)
    assert resp.status_code == 200, resp.json()
    theirs = RescueJudgeScreen.objects.get(stage=other).layout
    block = next(b for b in theirs["blocks"] if b["id"] == "ask1")
    assert block["origin"] == "stage" and block["link"] == {"control": "ask1"}
    assert sibling_node(other, "sq3")["n"] == 1
    assert compiled(other) == stored_rules(stage)


def test_an_action_on_a_block_the_other_stage_lacks_is_not_copied_and_the_stage_is_told(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    opened(client, other)
    body = save_body(opened(client, stage))
    add_question(body, "cnt1", "counter", {"input": "in_stretches", "field": "lop"})
    add_score_action(body, "sc1", 2)
    next(n for n in body["layout"]["flows"]["sc_stretch"]["nodes"] if n["id"] == "sc1")["tgt"] = (
        "b:cnt1"
    )
    preview = post_json(client, stage, {**body, "action": "preview"})
    assert preview.status_code == 200, preview.json()
    preview = preview.json()
    assert any("lacks the block “Asked” this action uses" in c["text"] for c in preview["checks"])
    answer = post_json(client, stage, body).json()
    assert answer["notes"] and "not copied" in answer["notes"][0]
    assert all(n["id"] != "sc1" for n in sibling_flow(other)["nodes"])


def test_a_flow_that_would_get_too_big_is_not_written_through_and_the_rules_cap_stops_a_plan():
    from rescue.judge import flow_share
    from rescue.rules.layout import score_rules

    src = {
        "blocks": [],
        "groups": [],
        "flows": {
            "sc_stretch": {
                "nodes": [
                    {
                        "id": "a1",
                        "type": "act",
                        "x": 0,
                        "y": 0,
                        "do": "add",
                        "tgt": None,
                        "scope": "run",
                        "n": 1,
                    },
                    {"id": "a2", "type": "cond", "x": 0, "y": 0, "op": "is", "val": "yes"},
                ],
                "links": [{"from": "a2", "to": "a1"}],
            }
        },
    }
    full = {
        "blocks": [],
        "groups": [],
        "flows": {
            "sc_stretch": {
                "nodes": [
                    {"id": f"x{i}", "type": "loop", "x": 0, "y": 0, "over": "once", "until": "sign"}
                    for i in range(199)
                ],
                "links": [],
            }
        },
    }
    assert flow_share.transfer(src, full, "sc_stretch", "a1")[0] is None
    assert flow_share.TooManyRules(3).count == 3
    assert score_rules.MAX_RULES >= 1
