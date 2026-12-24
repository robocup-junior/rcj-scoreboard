"""The stage's judge screen designer: who sees the tile, what Save writes where (the stage's screen,
the rule set's controls), what it refuses, and the library templates. What a screen means is tested
in test_judge_screen.py; stages that share a rule set in test_judge_shared_rules.py; what a rule does
to a score in the evaluator's tests."""

import pytest

from core.tests.factories import TournamentFactory
from rescue.elements.schema import validate_type
from rescue.judge import bundle, designer_state, screen
from rescue.judge.models import RescueJudgeScreen, RescueJudgeScreenTemplate
from rescue.models import RescueElementType
from rescue.rules.models import RescueStageRules
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory
from rescue.tests.judge_designer_helpers import (
    DATA,
    DESIGNER,
    flow_node,
    labelled,
    opened,
    post_json,
    reached,
    save_body,
    tile,
    use_template,
)
from rescue.tests.line_map_helpers import design, line_doc
from rescue.tests.maze_map_editor_helpers import _maze_map_document, _maze_stage
from rescue.tests.rules_helpers import host_client, stage_url
from rescue.tests.views_helpers import (
    _map_with_two_checkpoints,
    _rescue_league,
    _run_stage,
    _staff,
)

pytestmark = pytest.mark.django_db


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
    row.layout["blocks"] = [b for b in row.layout["blocks"] if b["id"] != "in_exit"]
    for group in row.layout["groups"]:
        group["members"] = [m for m in group["members"] if m != "in_exit"]
    row.layout["blocks"].append(
        {"id": "el_1", "kind": "checkbox", "label": "Silver strip crossed", "link": None}
    )
    row.save()
    host_client(client, stage.league.tournament)
    tile = client.get(stage_url("rescue:stage", stage)).context["judge_todos"]
    strip = client.get(stage_url("rescue:stage_rules", stage)).context["judge_todos"]
    design = client.get(stage_url(DESIGNER, stage)).context["design"]
    todo_checks = [c for c in design["checks"] if c["level"] == "todo"]
    assert tile.count == strip.count == len(todo_checks) == 2
    assert {"level": "todo", "sel": "np:in_exit"}.items() <= todo_checks[0].items()
    assert todo_checks[0]["text"] == (
        "Exit bonus reached (in_exit) is not on the judge screen → add a block linked to it."
    )
    page = client.get(stage_url("rescue:stage_rules", stage)).content.decode()
    assert f"Judge screen:</strong> {tile.sentence()}" in page


def test_an_input_a_block_reaches_but_no_page_holds_says_to_place_that_block(client):
    stage = _run_stage()
    row = screen.for_stage(stage)
    for group in row.layout["groups"]:
        group["members"] = [
            m for m in group["members"] if m != "in_exit"
        ]  # still a block, on no page
    row.save()
    host_client(client, stage.league.tournament)
    design = client.get(stage_url(DESIGNER, stage)).context["design"]
    (todo,) = [c for c in design["checks"] if c["level"] == "todo"]
    assert todo["sel"] == "pal:b:in_exit"
    assert "linked to “Exit bonus reached”, which is on no page → place it" in todo["text"]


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
        stored["version"] == 4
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
        (lambda b: b["controls"].pop("reached"), "needed by the rules"),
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


def test_choosing_a_template_and_update_available_replace_the_presentation(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    row = screen.for_stage(stage)
    template = row.template
    row.layout["blocks"][0]["label"] = "Ours"
    row.save()
    page = stage_url(DESIGNER, stage)
    assert use_template(client, stage, template).status_code == 200
    row.refresh_from_db()
    assert row.layout["blocks"][0]["label"] == "Lack of progress"

    template.layout = {
        **template.layout,
        "blocks": [{**b, "label": "Renamed"} for b in template.layout["blocks"][:1]]
        + template.layout["blocks"][1:],
    }
    template.source_hash = screen.layout_hash(template.layout)
    template.save()
    tokens = client.get(page).context["design"]["tokens"]
    posted = {"action": "update", **{f"token_{k}": v for k, v in tokens.items()}}
    client.post(page, {**posted, "token_screen": "before a colleague's save"})
    row.refresh_from_db()
    assert row.layout["blocks"][0]["label"] == "Lack of progress"  # nothing overwritten
    client.post(page, posted)
    row.refresh_from_db()
    assert row.layout["blocks"][0]["label"] == "Renamed"
    draft = {"action": "template", "template": 0, "layout": row.layout}
    assert post_json(client, stage, draft).status_code == 404


def save_as_template(client, stage, name):
    design = opened(client, stage)
    return post_json(
        client,
        stage,
        {
            "action": "save_template",
            "name": name,
            "layout": design["bundle"]["screen"],
            "controls": design["bundle"]["controls"],
        },
    )


def test_a_screen_saved_as_a_template_is_offered_to_the_tournaments_stages_of_that_league_type_only(
    client,
):
    stage = _run_stage()
    sibling = _run_stage(league=stage.league)
    elsewhere = _run_stage()
    maze = _run_stage(
        league=_rescue_league(stage.league.tournament, abbrev="RM"), stage_type="maze"
    )

    made = save_as_template(client, stage, "  Our   screen ")
    assert made.status_code == 200, made.content

    row = RescueJudgeScreenTemplate.objects.get(name="Our screen")
    assert (row.tournament, row.league_type) == (stage.league.tournament, "line")
    assert all(b["link"] is None for b in row.layout["blocks"])  # a template links nothing
    offered = {
        s.pk: set(screen.templates_for(s).values_list("pk", flat=True))
        for s in (stage, sibling, elsewhere, maze)
    }
    listed = client.get(stage_url(DESIGNER, sibling)).context[
        "template_choices"
    ]  # what the pick list shows
    assert row.pk in {pk for _group, rows in listed for pk, _name in rows}
    assert row.pk in offered[stage.pk] and row.pk in offered[sibling.pk]
    assert row.pk not in offered[elsewhere.pk] and row.pk not in offered[maze.pk]
    assert not RescueJudgeScreenTemplate.objects.filter(
        tournament__isnull=True, name="Our screen"
    ).exists()  # the site library page lists site rows only

    assert use_template(client, sibling, row).status_code == 200
    assert RescueJudgeScreen.objects.get(stage=sibling).template == row
    assert post_json(
        client, elsewhere, {"action": "template", "template": row.pk, "layout": {}}
    ).status_code in (400, 404)


def test_a_template_name_that_is_taken_or_empty_is_refused(client):
    stage = _run_stage()
    assert save_as_template(client, stage, "Mine").status_code == 200
    taken = save_as_template(client, stage, "mine")
    assert taken.status_code == 400 and "already" in taken.json()["error"]
    assert save_as_template(client, stage, "Rescue Line 2026").status_code == 400  # the site's
    assert save_as_template(client, stage, "   ").status_code == 400


def test_a_save_naming_a_template_the_stage_may_not_use_is_refused_and_changes_nothing(client):
    stage = _run_stage()
    foreign = RescueJudgeScreenTemplate.objects.create(
        tournament=_run_stage().league.tournament,
        name="Theirs",
        league_type="line",
        year=2026,
        layout=screen.empty(),
    )
    design = opened(client, stage)
    body = save_body(design, template=foreign.pk)
    body["layout"]["blocks"][0]["label"] = "Edited"
    before = RescueJudgeScreen.objects.get(stage=stage)

    refused = post_json(client, stage, body)

    after = RescueJudgeScreen.objects.get(stage=stage)
    assert refused.status_code == 404
    assert (after.layout, after.template_id) == (before.layout, before.template_id)


def test_a_tournament_keeps_a_limited_number_of_its_own_templates(client, monkeypatch):
    from rescue.judge import designer_save

    monkeypatch.setattr(designer_save, "MAX_TOURNAMENT_TEMPLATES", 1)
    stage = _run_stage()
    assert save_as_template(client, stage, "First").status_code == 200
    second = save_as_template(client, stage, "Second")
    assert second.status_code == 400 and "can keep" in second.json()["error"]


def test_choosing_the_empty_judge_screen_replaces_the_blocks_and_forgets_the_template(client):
    # an empty Line screen asks nothing, so no stretch could ever count: the Save is refused
    refused = use_template(client, _run_stage(), "empty")
    assert refused.status_code == 400 and "Checkpoint reached" in refused.json()["error"]
    stage = _maze_stage(TournamentFactory(is_public=False))
    assert use_template(client, stage, "empty").status_code == 200
    row = RescueJudgeScreen.objects.get(stage=stage)
    assert row.template is None and row.layout["blocks"] == []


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


def test_an_empty_screen_takes_a_new_group_and_a_block_in_it(client):
    stage = _maze_stage(TournamentFactory(is_public=False))
    RescueMazeMapFactory(stage=stage, definition=_maze_map_document())
    rule_set = rule_set_for(stage)
    rule_set.year = 2031  # matches no template: the screen starts empty
    rule_set.save()
    design = opened(client, stage)
    layout = design["bundle"]["screen"]
    assert layout["blocks"] == [] and layout["groups"] == []
    layout["blocks"].append(
        {"id": "blk_1", "kind": "checkbox", "label": "Silver", "enter": "checkbox", "link": None}
    )
    layout["groups"].append(
        {"id": "grp_1", "label": "Extras", "members": ["blk_1"], "repeat": "once", "show": "always"}
    )
    layout["layouts"]["scoring"]["land"].append(
        {"ref": "g:grp_1", "x": 683, "y": 400, "w": 328, "h": 120}
    )
    resp = post_json(client, stage, save_body(design, layout=layout))
    assert resp.status_code == 200
    stored = RescueJudgeScreen.objects.get(stage=stage).layout
    assert stored["groups"][0]["members"] == ["blk_1"]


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


def test_the_clock_and_the_stretches_tile_are_saved_where_and_as_big_as_they_were_placed(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    tile(body, "f:sc_clock", "phone").update(w=248)
    tile(body, "f:sc_stretches", "phone").update(x=134, y=1200, w=248, h=112)
    assert post_json(client, stage, body).status_code == 200
    stored = RescueJudgeScreen.objects.get(stage=stage).layout["layouts"]["scoring"]["phone"]
    by_ref = {t["ref"]: t for t in stored}
    assert by_ref["f:sc_clock"]["w"] == 248
    assert {k: by_ref["f:sc_stretches"][k] for k in "xywh"} == dict(x=134, y=1200, w=248, h=112)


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
    notes = [c for c in preview["checks"] if c["sel"].startswith("pal:g:sc_last")]
    assert [c["level"] for c in notes] == ["note"] and "Phone" in notes[0]["text"]
    assert (
        notes[0]["sel"] == "pal:g:sc_last@phone/scoring"
    )  # the chip to place it with, on that page and device
    assert sum(c["level"] == "todo" for c in preview["checks"]) == design_count(stage)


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
    assert design["time_inputs"] == [
        {"id": "time1", "label": "Time", "limit": 300, "default": True}
    ]
    body = save_body(design)
    body["layout"]["clock"] = {"link": {"input": "time1"}}
    assert post_json(client, stage, body).status_code == 200
    assert RescueJudgeScreen.objects.get(stage=stage).layout["clock"] == {
        "link": {"input": "time1"}
    }


def test_linking_the_clock_to_the_input_it_already_follows_is_no_change(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    body["layout"]["clock"] = {"link": {"input": "time1"}}  # the one a clock with no link fills
    assert post_json(client, stage, body).json()["scores_changed"] is False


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


def test_the_preview_is_drawn_on_the_map_asked_for_else_the_stages_first(client):
    stage = _run_stage()
    first = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    second = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    design = opened(client, stage)
    assert design["bundle"]["map"]["id"] == first.pk
    assert [m["id"] for m in design["maps"]] == [first.pk, second.pk]

    body = {**save_body(design), "action": "preview"}
    asked = post_json(client, stage, {**body, "map": second.pk}).json()
    assert asked["bundle"]["map"]["id"] == second.pk
    # the picture under the tiles is the map builder's own PNG of that map
    assert f"/rescue/maps/{second.pk}/png/?detail=2" in asked["bundle"]["map"]["png"]
    odd = post_json(client, stage, {**body, "map": "not a number"}).json()
    assert odd["bundle"]["map"]["id"] == first.pk


def test_a_placed_element_is_tapped_through_its_element_types_link_with_no_screen_config(client):
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    rule_set.year = 2031  # matches no template: nothing is configured on the screen
    rule_set.save()
    straight = design({"west": "east", "east": "west"}, links=[{"input": "in_gap", "count": 1}])
    RescueMapFactory(
        stage=stage,
        definition=line_doc(
            ["h* h gap h"], {(1, 0): {"speedbump": True}}, extra_designs={"gap": straight}
        ),
    )
    built = bundle.build(stage)
    assert built["screen"]["blocks"] == [] and "chips" not in built["screen"]
    rows = {(r["type"], r["input"], r["tile"]) for r in built["map"]["rows"]}
    # the element through its type's link; the tile graphic through the input its design links to
    assert rows == {("speedbump", "in_speedbump", "1,0,0"), (None, "in_gap", "2,0,0")}


def test_an_element_type_placed_on_the_map_that_feeds_no_rule_input_is_a_to_do_that_links_to_its_page(
    client,
):
    stage = _run_stage()
    flag = {"id": "flag", "name": "Flag", "placement": "icon", "league": "line"}
    row = RescueElementType(stage=stage, league="line")
    row.set_document(validate_type(flag))
    row.save()
    RescueMapFactory(
        stage=stage,
        definition=line_doc(["h* h h"], {(1, 0): {"flag": 1}}, extra_types=[validate_type(flag)]),
    )
    mine = [c for c in opened(client, stage)["checks"] if "Flag" in c["text"]]
    assert [(c["level"], c["text"], c["sel"]) for c in mine] == [
        ("todo", "Element type Flag on this map feeds no rule input.", None)
    ]
    assert mine[0]["href"].endswith(f"/element-types/{row.pk}/")
    assert screen.todos_for(stage).sentence() == "1 element type feeds no input"
