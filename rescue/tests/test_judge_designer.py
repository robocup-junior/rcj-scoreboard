"""The stage's judge screen designer: who sees the tile, what Save writes where (the stage's screen,
the rule set's controls), what it refuses, and the library templates. What a screen means is tested
in test_judge_screen.py; stages that share a rule set in test_judge_shared_rules.py; what a rule does
to a score in the evaluator's tests."""

import json
from unittest import mock

import pytest

from core import archive
from core.concurrency import token_for
from core.tests.factories import TournamentFactory
from rescue.elements.schema import validate_type
from rescue.judge import designer_save, designer_state, screen
from rescue.judge.models import RescueJudgeScreen, RescueJudgeScreenTemplate
from rescue.models import RescueElementType
from rescue.rules.models import RescueStageRules
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMapFactory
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
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.maze_map_editor_helpers import _maze_stage
from rescue.tests.rules_helpers import host_client, stage_url
from rescue.tests.views_helpers import (
    _map_with_two_checkpoints,
    _rescue_league,
    _run_stage,
    _staff,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("loop_screens")]


def test_the_judge_screen_tile_shows_to_whoever_sees_rules_for_line_and_maze_with_rules(client):
    line, maze, sim = (_run_stage(stage_type=t) for t in ("line", "maze", "simulation"))
    link = "judge-screen/"
    host_client(client, line.league.tournament)
    assert link in client.get(stage_url("rescue:stage", line)).content.decode()
    client.force_login(_staff(line.league.tournament, "rescue.judge"))
    assert link not in client.get(stage_url("rescue:stage", line)).content.decode()
    for stage in (maze, sim):
        host_client(client, stage.league.tournament)
        shown = link in client.get(stage_url("rescue:stage", stage)).content.decode()
        assert shown == (stage is maze)
    RescueStageRules.objects.filter(stage=line).delete()
    host_client(client, line.league.tournament)
    assert link not in client.get(stage_url("rescue:stage", line)).content.decode()


def test_the_to_dos_on_the_tile_the_rules_strip_and_the_designer(client):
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
    strip = client.get(stage_url("rescue:stage_rules", stage), follow=True).context["judge_todos"]
    design = client.get(stage_url(DESIGNER, stage)).context["design"]
    todo_checks = [c for c in design["checks"] if c["level"] == "todo"]
    assert tile.count == strip.count == len(todo_checks) == 2
    assert {"level": "todo", "sel": "np:in_exit"}.items() <= todo_checks[0].items()
    assert todo_checks[0]["text"] == (
        "Exit bonus reached (in_exit) is not on the judge screen → add a block linked to it."
    )
    page = client.get(stage_url("rescue:stage_rules", stage), follow=True).content.decode()
    assert f"Judge screen:</strong> {tile.sentence()}" in page

    # an input a block reaches but no page holds says to place that block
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

    # an element type on the map that feeds no rule input links to its page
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


# --- Save: the stage's screen, and the rule set's controls ----------------------------------------


def test_a_save_that_changes_no_score_stores_the_screen_and_makes_no_new_rule_version(client):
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

    # a screen action or a question's label is cosmetic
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

    # the clock and the stretches tile are saved where and as big as they were placed
    body = save_body(opened(client, stage))
    tile(body, "f:sc_clock", "phone").update(w=248)
    tile(body, "f:sc_stretches", "phone").update(x=134, y=1200, w=248, h=112)
    assert post_json(client, stage, body).status_code == 200
    stored = RescueJudgeScreen.objects.get(stage=stage).layout["layouts"]["scoring"]["phone"]
    by_ref = {t["ref"]: t for t in stored}
    assert by_ref["f:sc_clock"]["w"] == 248
    assert {k: by_ref["f:sc_stretches"][k] for k in "xywh"} == dict(x=134, y=1200, w=248, h=112)

    assert design["time_inputs"] == [
        {"id": "time1", "label": "Time", "limit": 480, "default": True}
    ]

    # a save over a newer one is refused
    design = opened(client, stage)
    RescueJudgeScreen.objects.get(stage=stage).save()  # someone saved after the page was opened
    resp = post_json(client, stage, save_body(design))
    assert resp.status_code == 409 and "Nothing was saved." in resp.json()["error"]


def test_a_score_action_or_a_new_clock_link_asks_for_a_re_score(client):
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

    # a changed clock link re-scores this stage only; back on the default it does again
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
    body = save_body(opened(client, stage))
    assert post_json(client, stage, body).json()["scores_changed"] is False
    body = save_body(opened(client, stage))
    body["layout"]["clock"] = {"link": {"input": "time1"}}  # what it follows already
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


def test_a_question_that_fills_nothing_is_a_control_per_run_or_per_round(client):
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

    # a new question in a group repeated per stretch is per round; an old one keeps what it has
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


def test_a_refused_save_says_why_and_stores_nothing(client):
    stage = _run_stage()
    design = opened(client, stage)
    before = RescueJudgeScreen.objects.get(stage=stage).layout
    refusals = [
        (lambda b: labelled(b, "in_exit").update(label=" "), "no label"),
        (
            lambda b: labelled(b, "in_exit").update(link={"input": "in_stretches", "field": "lop"}),
            "cannot be linked",
        ),
        (lambda b: labelled(b, "reached").update(enter="checkbox"), "Yes and No buttons"),
        (lambda b: flow_node(b, "n5").update(n="many"), "whole number"),
        (lambda b: flow_node(b, "n5").update(tgt=None), "needs a target"),
        (lambda b: b["layout"]["flows"].update(sc_stretch={"nodes": 5}), "malformed"),
        (lambda b: b["controls"].pop("reached"), "needed by the rules"),
        (lambda b: b["layout"].update(version=1), "reload the page"),
    ]
    for change, said in refusals:
        body = save_body(design)
        change(body)
        resp = post_json(client, stage, body)
        assert resp.status_code == 400 and said in resp.json()["error"], said
    # not a screen at all: a refusal, not a crash
    for layout in [[], {"format": "rcj-judge-screen", "version": 2, "layouts": 5}]:
        body = save_body(design, layout=layout)
        assert post_json(client, stage, body).status_code == 400, layout
        assert post_json(client, stage, {**body, "action": "preview"}).status_code == 400
    resp = client.post(stage_url(DATA, stage), "[" * 100000, content_type="application/json")
    assert resp.status_code == 400  # nested too deep to read
    assert RescueJudgeScreen.objects.get(stage=stage).layout == before
    assert rule_set_for(stage).layout == {}

    # a template the stage may not use
    foreign = RescueJudgeScreenTemplate.objects.create(
        tournament=_run_stage().league.tournament,
        name="Theirs",
        league_type="line",
        year=2026,
        layout=screen.empty(),
    )
    body = save_body(design, template=foreign.pk)
    body["layout"]["blocks"][0]["label"] = "Edited"
    before = RescueJudgeScreen.objects.get(stage=stage)

    refused = post_json(client, stage, body)

    after = RescueJudgeScreen.objects.get(stage=stage)
    assert refused.status_code == 404
    assert (after.layout, after.template_id) == (before.layout, before.template_id)


# --- templates ------------------------------------------------------------------------------------


def test_choosing_a_template_or_the_empty_screen_replaces_the_presentation(client):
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

    # an empty Line screen asks nothing, so no stretch could ever count: the Save is refused
    refused = use_template(client, stage, "empty")
    assert refused.status_code == 400 and "Checkpoint reached" in refused.json()["error"]
    maze = _maze_stage(TournamentFactory(is_public=False))
    assert use_template(client, maze, "empty").status_code == 200
    row = RescueJudgeScreen.objects.get(stage=maze)
    assert row.template is None and row.layout["blocks"] == []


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
    client, monkeypatch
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

    # a name that is taken (the site's too) or empty is refused
    taken = save_as_template(client, stage, "our screen")
    assert taken.status_code == 400 and "already" in taken.json()["error"]
    assert save_as_template(client, stage, "Rescue Line 2027").status_code == 400  # the site's
    assert save_as_template(client, stage, "   ").status_code == 400

    # a tournament keeps a limited number of its own templates
    monkeypatch.setattr(designer_save, "MAX_TOURNAMENT_TEMPLATES", 1)
    second = save_as_template(client, stage, "Second")
    assert second.status_code == 400 and "can keep" in second.json()["error"]


# --- what the page offers -------------------------------------------------------------------------


def test_what_the_page_offers_rule_targets_placement_notes_and_the_preview_map(client):
    stage = _run_stage()
    targets = screen.targets_for(stage)
    rounds = [t for t in designer_state.rule_targets(targets) if t["round"]]
    assert [t["field"] for t in rounds] == ["lop"]
    assert rounds[0]["inputs"] == targets.rounds() and len(rounds[0]["inputs"]) == 2
    assert {c["what"] for c in designer_state.link_choices(targets) if c["group"] == "types"} == {
        "type"
    }

    # a block placed on some devices only is a Note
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
    assert (
        sum(c["level"] == "todo" for c in preview["checks"]) == screen.todos_for(stage).count
    )  # a Note is not a To do

    # the preview is drawn on the map asked for, else the stage's first
    first = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    second = RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    design = opened(client, stage)
    assert design["bundle"]["map"]["id"] == first.pk
    assert [m["id"] for m in design["maps"]] == [first.pk, second.pk]

    body = {**save_body(design), "action": "preview"}
    asked = post_json(client, stage, {**body, "map": second.pk}).json()
    assert asked["bundle"]["map"]["id"] == second.pk
    odd = post_json(client, stage, {**body, "map": "not a number"}).json()
    assert odd["bundle"]["map"]["id"] == first.pk


def test_only_a_write_takes_the_tournament_lock(client):
    stage = _run_stage()
    body = save_body(opened(client, stage))
    with mock.patch("core.mixins.lock_tournament", wraps=archive.lock_tournament) as lock:
        assert post_json(client, stage, {**body, "action": "preview"}).status_code == 200
        assert not lock.called
        assert post_json(client, stage, body).status_code == 200
    assert lock.called


def test_a_post_nested_too_deep_or_with_a_very_long_number_is_not_a_server_error(client):
    stage = _run_stage()
    body = {**save_body(opened(client, stage)), "action": "preview"}
    assert post_json(client, stage, {**body, "map": "9" * 5000}).status_code == 200
    deep = json.loads("[" * 500 + "]" * 500)
    assert post_json(client, stage, {**body, "map": deep}).status_code == 400


def test_a_tournaments_own_template_is_renamed_and_deleted_and_screens_keep_their_layout(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    for name in ("Ours", "Other"):
        assert save_as_template(client, stage, name).status_code == 200
    ours = RescueJudgeScreenTemplate.objects.get(name="Ours")
    assert use_template(client, stage, ours).status_code == 200
    kept = screen.for_stage(stage).layout
    url = stage_url(DESIGNER, stage)

    def post(action, **data):
        row = RescueJudgeScreenTemplate.objects.get(pk=ours.pk)
        data = {"action": action, "template": ours.pk, "token": token_for(row), **data}
        return client.post(url, data)

    taken = post("rename_template", name="other")
    assert taken.status_code == 400 and "already" in taken.content.decode()
    stale = post("delete_template", token="2000-01-01T00:00:00+00:00")
    assert stale.status_code == 409
    assert post("rename_template", name="Hall B").status_code == 302
    ours.refresh_from_db()
    assert ours.name == "Hall B"
    assert post("delete_template").status_code == 302
    assert not RescueJudgeScreenTemplate.objects.filter(pk=ours.pk).exists()
    row = screen.for_stage(stage)
    assert row.template is None and row.layout == kept


def test_an_archived_tournament_opens_the_designer_read_only_and_refuses_a_save(client):
    stage = _run_stage()
    stage.league.tournament.is_archived = True
    stage.league.tournament.save()
    assert opened(client, stage)["readonly"] is True
    refused = post_json(client, stage, {"action": "save"})
    assert refused.status_code == 423
