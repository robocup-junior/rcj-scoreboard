"""Stages that share a rule set (D108): a score rule is shared and keyed, so saving a score action in
one stage writes it through to the others; and the bundled templates round-trip unchanged."""

from functools import partial

import pytest

from rescue.judge import designer_state, screen
from rescue.judge.models import RescueJudgeScreen
from rescue.rules.models import RescueStageRules
from rescue.rules.service import rule_set_for
from rescue.tests.judge_designer_helpers import (
    flow_node,
    opened,
    post_json,
    save_body,
    tile,
    use_template,
)
from rescue.tests.views_helpers import _run_stage
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("loop_screens")]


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


def _editing_a_score_action_changes_the_one_rule_for_every_stage_on_the_rule_set(client):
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


def _the_other_stage_changing_a_shared_raise_again_changes_it_for_both(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    body = save_body(opened(client, stage))
    flow_node(body, "n5")["n"] = 2
    post_json(client, stage, body)
    assert sibling_node(other, "n5")["n"] == 2

    theirs = save_body(opened(client, other))  # the other stage raises it again: for both
    flow_node(theirs, "n5")["n"] = 5
    post_json(client, other, theirs)
    assert {v for k, o, v in rule_values(stage)} == {5}
    assert next(n for n in sibling_flow(stage)["nodes"] if n["id"] == "n5")["n"] == 5


def _a_score_action_deleted_in_one_stage_is_gone_from_the_rule_set_and_the_other_stage(client):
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
    left = {n["id"] for n in sibling_flow(other)["nodes"]}
    assert "n5" not in left and {"n4", "n6", "s1"} <= left
    assert compiled(other) == stored_rules(stage)


def _a_score_action_only_one_stage_has_appears_in_the_other_under_its_id(client):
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


def _an_action_deleted_and_added_again_keeps_its_rule_over_later_saves(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    add_score_action(body, "s1")
    post_json(client, stage, body)
    again = save_body(opened(client, stage))
    flow = again["layout"]["flows"]["sc_stretch"]
    flow["nodes"] = [n for n in flow["nodes"] if n["id"] != "s1"]
    flow["links"] = [k for k in flow["links"] if k["to"] != "s1"]
    add_score_action(again, "s2")
    assert post_json(client, stage, again).status_code == 200
    post_json(client, stage, save_body(opened(client, stage)))
    assert [k for k, o, v in rule_values(stage) if k.startswith("sc_stretch.s2")]


def _saving_again_changes_nothing_not_even_the_other_stages_screen(client):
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


def _a_score_rule_that_an_old_rule_can_express_is_mirrored_in_the_questions_old_format(client):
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


def _applying_a_template_writes_its_score_actions_through_to_the_other_stages(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    mine = save_body(opened(client, stage))
    flow_node(mine, "n5")["n"] = 5
    post_json(client, stage, mine)
    assert sibling_node(other, "n5")["n"] == 5

    template = RescueJudgeScreen.objects.get(stage=stage).template
    assert use_template(client, stage, template).status_code == 200  # back to 3

    assert {v for k, o, v in rule_values(stage)} == {3}
    assert sibling_node(other, "n5")["n"] == 3


def _a_save_that_would_give_the_rule_set_too_many_score_rules_is_refused(client, monkeypatch):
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
    with monkeypatch.context() as m:
        m.setattr(score_rules, "MAX_RULES", 3)  # the screen makes two; with theirs, four
        resp = post_json(client, stage, body)
    assert (
        resp.status_code == 400 and "With the other stages' score actions" in resp.json()["error"]
    )


A_STAGE_THAT_TAKES_A_BUNDLED_TEMPLATE_AND_SAVES_IT_UNCHANGED_MAKES_NO_NEW_RULE_VERSION_CASES = [
    ("line", "Rescue Line 2027"),
    ("line", "Rescue Line Entry 2026"),
    ("maze", "Rescue Maze 2027"),
]


def _a_stage_that_takes_a_bundled_template_and_saves_it_unchanged_makes_no_new_rule_version(
    client, league, rule_set_name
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


def _the_preview_shows_the_rules_the_rule_set_will_hold_and_notes_rules_only_other_stages_own(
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


def _a_stage_saving_keeps_the_flows_of_a_sibling_whose_screen_is_still_version_2(client):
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
    assert (
        stored["version"] == screen.VERSION
    )  # stored as it was read, before the questions lost their rules
    acts = {n["do"] for n in stored["flows"]["sc_stretch"]["nodes"] if n["type"] == "act"}
    assert acts == {"advance", "raise"}
    assert rule_set_for(stage).layout["controls"]["reached"]["when"] == []


def _a_template_whose_score_actions_the_rules_refuse_changes_nothing_and_says_why(client):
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
    screen_before = RescueJudgeScreen.objects.get(stage=stage).layout

    resp = use_template(client, stage, template)

    rules.refresh_from_db()
    assert resp.status_code == 400 and resp.json()["error"]
    assert {r["value"] for r in rules.layout["score_rules"]} == {4}  # not replaced
    assert RescueJudgeScreen.objects.get(stage=stage).layout == screen_before  # nor the screen


def _a_stage_that_joined_later_does_not_put_its_templates_values_back(client, monkeypatch):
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
    tile(moved, "f:sc_clock", "phone").update(w=300)  # a block moved, nothing about scores
    assert post_json(client, third, moved).json()["scores_changed"] is False
    assert {v for k, o, v in rule_values(stage)} == {2}
    assert sibling_node(stage, "n5")["n"] == 2 and sibling_node(late, "n5")["n"] == 2


A_SAVE_BRINGS_A_SCORE_ACTION_BACK_INTO_RULES_THAT_WERE_RESET_UNDER_IT_CASES = [None, 2]


def _a_save_brings_a_score_action_back_into_rules_that_were_reset_under_it(client, edit):
    stage = _run_stage()
    other = share_rule_set(stage)
    body = save_body(opened(client, stage))
    flow_node(body, "n5")["n"] = 4
    post_json(client, stage, body)
    rules = rule_set_for(stage)
    rules.layout = {}  # "Update from library": the starter's "at least 3" again
    rules.save()

    design = opened(client, stage)
    todo = next(c for c in design["checks"] if c["sel"] == "node:sc_stretch:n5")
    assert todo["level"] == "todo" and "says 4; the rules in force say 3" in todo["text"]
    body = save_body(design)
    if edit:
        flow_node(body, "n5")["n"] = edit
    assert post_json(client, stage, body).json()["scores_changed"] is True

    value = edit or 4
    assert {v for k, o, v in rule_values(stage)} == {value}  # not beside the starter's 3
    assert sibling_node(other, "n5")["n"] == value
    assert not [c for c in opened(client, stage)["checks"] if "rules in force" in c["text"]]


def _an_action_deleted_after_the_rules_were_reset_takes_the_starters_rule_with_it(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    flow_node(body, "n5")["n"] = 4
    post_json(client, stage, body)
    rules = rule_set_for(stage)
    rules.layout = {}  # "Update from library": the starter's "at least 3" again
    rules.save()

    body = save_body(opened(client, stage))
    flow = body["layout"]["flows"]["sc_stretch"]
    flow["nodes"] = [n for n in flow["nodes"] if n["id"] != "n5"]
    flow["links"] = [k for k in flow["links"] if "n5" not in (k["from"], k["to"])]
    assert post_json(client, stage, body).status_code == 200
    assert rule_values(stage) == []


def _deleting_an_action_in_force_keeps_the_other_rule_beside_it(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    flow_node(body, "n5")["n"] = 5
    post_json(client, stage, body)
    rules = rule_set_for(stage)
    kept = rules.effective_layout()["score_rules"]
    mine = next(r for r in kept if r["id"].startswith("sc_stretch.n5"))
    other = {**mine, "id": "x", "value" if "value" in mine else "n": 3}
    rules.layout = {**rules.effective_layout(), "score_rules": [*kept, other]}
    rules.save()

    body = save_body(opened(client, stage))
    flow = body["layout"]["flows"]["sc_stretch"]
    flow["nodes"] = [n for n in flow["nodes"] if n["id"] != "n5"]
    flow["links"] = [k for k in flow["links"] if "n5" not in (k["from"], k["to"])]
    assert post_json(client, stage, body).status_code == 200
    assert [(k, v) for k, _o, v in rule_values(stage)] == [("x", 3)]


A_DELETED_SCORE_ACTION_STAYS_DELETED_WHEN_A_LATER_STAGE_SAVES_SOMETHING_ELSE_CASES = [False, True]


def _a_deleted_score_action_stays_deleted_when_a_later_stage_saves_something_else(
    client, had_screen
):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    before = RescueJudgeScreen.objects.get(stage=stage).layout
    flow = body["layout"]["flows"]["sc_stretch"]
    flow["nodes"] = [n for n in flow["nodes"] if n["id"] != "n5"]
    flow["links"] = [k for k in flow["links"] if "n5" not in (k["from"], k["to"])]
    assert post_json(client, stage, body).status_code == 200
    assert rule_values(stage) == []

    late = share_rule_set(stage)
    opened(client, late)
    if had_screen:  # a screen from elsewhere that still has the action
        row = RescueJudgeScreen.objects.get(stage=late)
        row.layout = before
        row.save()
    moved = save_body(opened(client, late))
    tile(moved, "f:sc_clock", "phone").update(w=300)
    assert post_json(client, late, moved).json()["scores_changed"] is False

    assert rule_values(stage) == []
    assert "n5" not in [n["id"] for n in sibling_flow(stage)["nodes"]]
    assert ("n5" in [n["id"] for n in sibling_flow(late)["nodes"]]) is had_screen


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


def _an_action_that_reads_a_yes_no_question_the_other_stage_lacks_brings_the_question_along(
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
        {"id": "sq2", "type": "cond", "x": 235, "y": 500, "val": "yes"},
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


def _an_action_on_a_block_the_other_stage_lacks_refuses_the_save_and_names_the_stage(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    opened(client, other)
    body = save_body(opened(client, stage))
    add_question(body, "cnt1", "counter", {"input": "in_stretches", "field": "lop"})
    add_score_action(body, "sc1", 2)
    next(n for n in body["layout"]["flows"]["sc_stretch"]["nodes"] if n["id"] == "sc1")["tgt"] = (
        "b:cnt1"
    )
    label = f"{other.league.abbrev} · {other.name}"
    sentence = (
        f"Stage “{label}” cannot take this score action: it has no block “Asked”. "
        "Only a template's block or a Yes/No question is shared between stages (a block of the same "
        "name made on that stage is another block): use a block that both stages have from the "
        "template, or remove the action."
    )
    preview = post_json(client, stage, {**body, "action": "preview"})
    assert preview.status_code == 200, preview.json()
    musts = [c for c in preview.json()["checks"] if c["level"] == "must"]
    assert {"level": "must", "text": sentence, "sel": "node:sc_stretch:sc1"} in musts

    before = (rule_set_for(stage).layout, RescueJudgeScreen.objects.get(stage=other).layout)
    refused = post_json(client, stage, body)
    assert refused.status_code == 400 and refused.json()["error"] == sentence
    assert (rule_set_for(stage).layout, RescueJudgeScreen.objects.get(stage=other).layout) == before
    assert all(
        b["id"] != "cnt1" for b in RescueJudgeScreen.objects.get(stage=stage).layout["blocks"]
    )


def _a_flow_that_would_get_too_big_is_not_written_through():
    from rescue.judge import flow_share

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
                    {"id": "a2", "type": "cond", "x": 0, "y": 0, "val": "yes"},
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


def _transfer_world(monkeypatch):
    """Two screens of stages on one rule set, as plain dicts: what ``flow_share.transfer`` reads."""
    from rescue.judge import flow_share

    monkeypatch.setattr(
        flow_share.screen, "read", lambda layout: layout
    )  # the nodes are all it needs

    def block(block_id, label, kind="yesno"):
        link = {"control": block_id} if kind == "yesno" else None
        return {"id": block_id, "kind": kind, "label": label, "link": link, "origin": "stage"}

    def group(group_id, label, members=()):
        return {"id": group_id, "label": label, "members": list(members), "origin": "stage"}

    def flow(block_id, with_action=True):
        nodes = [{"id": "s1", "type": "src", "x": 0, "y": 0, "key": "answer", "block": block_id}]
        nodes.append({"id": "a1", "type": "act", "x": 0, "y": 0, "do": "add", "tgt": None, "n": 1})
        return {"nodes": nodes if with_action else [], "links": [{"from": "s1", "to": "a1"}]}

    return flow_share, block, group, flow


def _blocks_and_groups_made_on_two_stages_never_match_by_label_or_position(monkeypatch):
    """Blocks and groups made on a stage have random ids, so a write-through goes by id alone: a block
    of another stage that is called the same is another block, a renamed group is still the group."""
    flow_share, block, group, flow = _transfer_world(monkeypatch)
    # stage A asks "Ramp done" in its group "Penalties"; stage B made a question of the same name
    a_ask, b_ask = block("blk_aaaaaaaa", "Ramp done"), block("blk_bbbbbbbb", "Ramp done")
    src = {
        "blocks": [a_ask],
        "groups": [group("grp_aaaaaaaa", "Penalties", ["blk_aaaaaaaa"])],
        "flows": {"grp_aaaaaaaa": flow("blk_aaaaaaaa")},
    }
    dst = {
        "blocks": [b_ask],
        "groups": [group("grp_bbbbbbbb", "Penalties", ["blk_bbbbbbbb"])],
        "flows": {"grp_bbbbbbbb": flow("blk_bbbbbbbb", with_action=False)},
    }

    # a question B lacks is brought along under its own id; B's same-named question is not the one used
    dst["flows"]["grp_aaaaaaaa"] = {"nodes": [], "links": []}
    changed, why = flow_share.transfer(src, dst, "grp_aaaaaaaa", "a1")
    assert why == ""
    assert [b["id"] for b in changed["blocks"]] == ["blk_bbbbbbbb", "blk_aaaaaaaa"]
    assert changed["flows"]["grp_aaaaaaaa"]["nodes"][0]["block"] == "blk_aaaaaaaa"
    assert changed["groups"][0]["members"] == ["blk_bbbbbbbb"]  # A's group is not B's group

    # a question that is no Yes/No cannot be brought: it is refused, never swapped for B's
    src["blocks"] = [block("blk_cccccccc", "Ramp done", "counter")]
    src["flows"] = {"grp_aaaaaaaa": flow("blk_cccccccc")}
    changed, why = flow_share.transfer(src, dst, "grp_aaaaaaaa", "a1")
    assert changed is None and "Ramp done" in why

    # an old stage's counter id (blk1) that is another kind of block on B is refused, never used
    old = {**src, "blocks": [block("blk1", "Ramp done")], "flows": {"grp_aaaaaaaa": flow("blk1")}}
    dst["blocks"].append(block("blk1", "Something else", "checkbox"))
    changed, why = flow_share.transfer(old, dst, "grp_aaaaaaaa", "a1")
    assert changed is None and "Ramp done" in why
    dst["blocks"].pop()

    # B renamed the shared group (same id): the question joins it; a question from another group does not
    src["blocks"] = [a_ask]
    src["groups"] = [group("grp_aaaaaaaa", "Penalties", ["blk_aaaaaaaa"])]
    src["flows"] = {"grp_aaaaaaaa": flow("blk_aaaaaaaa")}
    dst["groups"] = [group("grp_aaaaaaaa", "Bonus area")]
    changed, why = flow_share.transfer(src, dst, "grp_aaaaaaaa", "a1")
    assert why == "" and changed["groups"][0]["members"] == ["blk_aaaaaaaa"]
    src["groups"] = [group("grp_dddddddd", "Elsewhere", ["blk_aaaaaaaa"])]
    changed, why = flow_share.transfer(src, dst, "grp_aaaaaaaa", "a1")
    assert why == "" and changed["groups"][0]["members"] == []


def _a_save_over_one_that_changed_the_shared_rules_is_refused_and_loses_nothing(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    mine = save_body(opened(client, stage))  # both stages open the designer ...
    theirs = save_body(opened(client, other))
    flow_node(mine, "n5")["n"] = 4
    assert post_json(client, stage, mine).status_code == 200  # ... this one saves first
    flow_node(theirs, "n5")["n"] = 5

    late = post_json(client, other, theirs)  # the other one's tokens are older than the rule set

    assert late.status_code == 409 and "Nothing was saved." in late.json()["error"]
    assert {v for k, o, v in rule_values(stage)} == {4}
    assert sibling_node(other, "n5")["n"] == 4 and compiled(other) == stored_rules(stage)
    again = post_json(client, other, save_body(opened(client, other)))  # reopened: it sees the 4
    assert again.status_code == 200 and {v for k, o, v in rule_values(stage)} == {4}
    assert sibling_node(stage, "n5")["n"] == sibling_node(other, "n5")["n"] == 4


def _a_counter_the_other_stage_made_under_another_id_is_not_the_one_the_action_uses(client):
    """Stages that each added a counter of the same name made two blocks: the action cannot use theirs."""
    stage = _run_stage()
    other = share_rule_set(stage)
    theirs = save_body(opened(client, other))
    add_question(theirs, "blk_theirs01", "counter", {"input": "in_stretches", "field": "lop"})
    assert post_json(client, other, theirs).status_code == 200
    body = save_body(opened(client, stage))
    add_question(body, "blk_mine0001", "counter", {"input": "in_stretches", "field": "lop"})
    add_score_action(body, "sc1", 2)
    next(n for n in body["layout"]["flows"]["sc_stretch"]["nodes"] if n["id"] == "sc1")["tgt"] = (
        "b:blk_mine0001"
    )

    resp = post_json(client, stage, body)

    assert resp.status_code == 400 and "no block" in resp.json()["error"]
    assert not any(n["id"] == "sc1" for n in sibling_flow(other, "sc_stretch")["nodes"])


def _a_score_action_in_a_group_only_this_stage_has_is_saved_and_left_off_the_others(client):
    stage = _run_stage()
    other = share_rule_set(stage)
    opened(client, other)
    stored_before = RescueJudgeScreen.objects.get(stage=other).layout
    body = save_body(opened(client, stage))
    layout = body["layout"]
    layout["blocks"].append(
        {
            "id": "cnt1",
            "kind": "counter",
            "label": "Extra",
            "enter": "stepper",
            "link": {"input": "in_stretches", "field": "lop"},
            "origin": "stage",
        }
    )
    layout["groups"].append({"id": "grp_x1", "label": "Extras", "members": ["cnt1"]})
    for tiles_ in layout["layouts"]["scoring"].values():  # in the place of "last stretch"
        placed = next(t for t in tiles_ if t["ref"] == "g:sc_last")
        placed["ref"] = "g:grp_x1"
    for node in layout["flows"]["run"]["nodes"]:  # the Run flow shows it where it showed that one
        if node.get("tgt") == "g:sc_last":
            node["tgt"] = "g:grp_x1"
    layout["flows"]["grp_x1"] = {
        "nodes": [
            {
                "id": "sx1",
                "type": "act",
                "x": 0,
                "y": 0,
                "do": "add",
                "tgt": "b:cnt1",
                "scope": "stretch",
                "n": 1,
            }
        ],
        "links": [],
    }

    resp = post_json(client, stage, body)

    assert resp.status_code == 200, resp.json()
    assert [r["id"] for r in rule_set_for(stage).layout["score_rules"] if "grp_x1" in r["id"]]
    row = RescueJudgeScreen.objects.get(stage=other)
    assert row.layout == stored_before  # the other stage has no such group: nothing written
    screen.read(row.layout)
    preview = post_json(
        client, other, {**save_body(opened(client, other)), "action": "preview"}
    ).json()
    assert [c["text"] for c in preview["checks"] if "Another stage" in c["text"]] == [
        "Another stage on these rules adds 1 score action; they apply to this stage too."
    ]


def test_a_score_action_saved_in_one_stage_is_written_through_to_the_others(client):
    """Several two-stage worlds in turn, each saved through the designer."""
    run_facets(
        locals(),
        _editing_a_score_action_changes_the_one_rule_for_every_stage_on_the_rule_set,
        _the_other_stage_changing_a_shared_raise_again_changes_it_for_both,
        _a_score_action_deleted_in_one_stage_is_gone_from_the_rule_set_and_the_other_stage,
        _a_score_action_only_one_stage_has_appears_in_the_other_under_its_id,
        _an_action_deleted_and_added_again_keeps_its_rule_over_later_saves,
        _saving_again_changes_nothing_not_even_the_other_stages_screen,
        _a_score_rule_that_an_old_rule_can_express_is_mirrored_in_the_questions_old_format,
        _applying_a_template_writes_its_score_actions_through_to_the_other_stages,
        _the_preview_shows_the_rules_the_rule_set_will_hold_and_notes_rules_only_other_stages_own,
        _a_stage_saving_keeps_the_flows_of_a_sibling_whose_screen_is_still_version_2,
        _an_action_that_reads_a_yes_no_question_the_other_stage_lacks_brings_the_question_along,
    )


def test_a_save_the_shared_rules_cannot_take_changes_nothing(client, monkeypatch):
    """Several two-stage worlds in turn, each saved through the designer."""
    run_facets(
        locals(),
        _a_save_that_would_give_the_rule_set_too_many_score_rules_is_refused,
        _a_template_whose_score_actions_the_rules_refuse_changes_nothing_and_says_why,
        _an_action_on_a_block_the_other_stage_lacks_refuses_the_save_and_names_the_stage,
        _a_save_over_one_that_changed_the_shared_rules_is_refused_and_loses_nothing,
        _a_counter_the_other_stage_made_under_another_id_is_not_the_one_the_action_uses,
        _a_score_action_in_a_group_only_this_stage_has_is_saved_and_left_off_the_others,
    )


def test_a_late_joiner_or_reset_rules_never_bring_old_values_back(client, monkeypatch):
    """Several two-stage worlds in turn, each saved through the designer."""
    run_facets(
        locals(),
        _a_stage_that_joined_later_does_not_put_its_templates_values_back,
        *[
            partial(_a_save_brings_a_score_action_back_into_rules_that_were_reset_under_it, edit=e)
            for e in A_SAVE_BRINGS_A_SCORE_ACTION_BACK_INTO_RULES_THAT_WERE_RESET_UNDER_IT_CASES
        ],
        _an_action_deleted_after_the_rules_were_reset_takes_the_starters_rule_with_it,
        _deleting_an_action_in_force_keeps_the_other_rule_beside_it,
        *[
            partial(
                _a_deleted_score_action_stays_deleted_when_a_later_stage_saves_something_else,
                had_screen=had,
            )
            for had in A_DELETED_SCORE_ACTION_STAYS_DELETED_WHEN_A_LATER_STAGE_SAVES_SOMETHING_ELSE_CASES
        ],
    )


def test_a_bundled_template_saved_unchanged_makes_no_new_rule_version(client):
    """One stage of each bundled template, saved through the designer."""
    run_facets(
        locals(),
        *[
            partial(
                _a_stage_that_takes_a_bundled_template_and_saves_it_unchanged_makes_no_new_rule_version,
                league=league,
                rule_set_name=name,
            )
            for league, name in A_STAGE_THAT_TAKES_A_BUNDLED_TEMPLATE_AND_SAVES_IT_UNCHANGED_MAKES_NO_NEW_RULE_VERSION_CASES
        ],
    )


def test_a_write_through_matches_blocks_by_id_and_keeps_the_limits(monkeypatch):
    _a_flow_that_would_get_too_big_is_not_written_through()
    _blocks_and_groups_made_on_two_stages_never_match_by_label_or_position(monkeypatch)
