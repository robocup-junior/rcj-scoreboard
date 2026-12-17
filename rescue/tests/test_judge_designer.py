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
    return next(e for e in body["layout"]["elements"] if e["id"] == ident)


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
    row.layout["elements"].append(
        {
            "id": "el_1",
            "page": "scoring",
            "section": "sc_last",
            "kind": "checkbox",
            "label": "Silver strip crossed",
            "link": None,
        }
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
    assert next(e for e in stored["elements"] if e["id"] == "in_exit")["label"] == "Exit reached"
    rules.refresh_from_db()
    assert rules.layout == {} and rules.current_version() == version


def test_a_control_rule_that_changes_scores_goes_to_the_rule_set_and_asks_for_a_re_score(client):
    stage = _run_stage()
    other = _run_stage(league=stage.league)
    rules = rule_set_for(stage)
    RescueStageRules.objects.filter(stage=other).update(rule_set=rules)
    design = opened(client, stage)
    version = rules.current_version()
    body = save_body(design)
    reached(body)["when"][1]["do"][0]["value"] = (
        4  # No sets the stretch's lack of progress to 4, not 3
    )
    resp = post_json(client, stage, body).json()
    assert resp["scores_changed"] is True
    assert {s["name"] for s in resp["rescore"]} == {
        f"{s.league.abbrev} · {s.name}" for s in (stage, other)
    }
    assert all("/rules/rescore/" in s["url"] for s in resp["rescore"])
    rules.refresh_from_db()
    assert rules.layout["controls"]["reached"]["when"][1]["do"][0]["value"] == 4
    assert rules.current_version() != version


def test_an_advance_only_rule_or_a_label_is_cosmetic_and_makes_no_new_rule_version(client):
    stage = _run_stage()
    rules = rule_set_for(stage)
    design = opened(client, stage)
    version = rules.current_version()
    body = save_body(design)
    reached(body)["when"][0]["do"] = []  # Yes no longer advances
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
    body["layout"]["elements"].append(
        {
            "id": "ctl_1",
            "page": "scoring",
            "section": "sc_last",
            "kind": "yesno",
            "label": "Robot lifted",
            "enter": "buttons",
            "link": {"control": "ctl_1"},
        }
    )
    body["controls"]["ctl_1"] = {"label": "Robot lifted", "kind": "yesno", "per": "run", "when": []}
    preview = post_json(client, stage, {**body, "action": "preview"}).json()
    assert "ctl_1" in preview["bundle"]["controls"]
    assert post_json(client, stage, body).json()["scores_changed"] is False
    assert "ctl_1" in rule_set_for(stage).layout["controls"]

    again = save_body(opened(client, stage))
    again["layout"]["elements"] = [e for e in again["layout"]["elements"] if e["id"] != "ctl_1"]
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
        (
            lambda b: reached(b)["when"][1]["do"].append({"op": "add", "input": "nope", "n": 1}),
            "not in the rules",
        ),
        (
            lambda b: reached(b)["when"][1]["do"][0].update(value="many"),
            "whole number",
        ),
        (lambda b: b["controls"].pop("ended"), "needed by the rules"),
        (lambda b: reached(b)["when"][1].update(do=5), "malformed"),
        (lambda b: reached(b)["when"][1].update(do={"op": "advance"}), "malformed"),
        (lambda b: reached(b).update(when="x"), "malformed"),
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
    row.layout["elements"][0]["label"] = "Ours"
    row.save()
    page = stage_url(DESIGNER, stage)
    resp = client.post(page, {"action": "apply", "template": template.pk}, follow=True)
    assert "now follows" in messages(resp)
    row.refresh_from_db()
    assert row.layout["elements"][0]["label"] == "Lack of progress"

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


def test_an_empty_screen_takes_a_new_section_and_a_chip_for_an_element_type_of_our_own(client):
    stage = _run_stage()
    RescueMapFactory(stage=stage, definition=_map_with_two_checkpoints())
    rule_set = rule_set_for(stage)
    rule_set.year = 2031  # matches no template: the screen starts empty
    rule_set.save()
    design = opened(client, stage)
    layout = design["bundle"]["screen"]
    assert layout["chips"] == [] and not any(p["sections"] for p in layout["pages"].values())
    types = [c for c in design["choices"] if c["group"] == "types"]
    assert types
    layout["pages"]["scoring"]["sections"].append(
        {"id": "sec_1", "name": "Section 1", "show": "always"}
    )
    layout["chips"] = [{"id": "chip_1", "label": types[0]["title"], "link": types[0]["link"]}]
    resp = post_json(client, stage, save_body(design, layout=layout))
    assert resp.status_code == 200
    stored = RescueJudgeScreen.objects.get(stage=stage).layout
    assert stored["pages"]["scoring"]["sections"][0]["id"] == "sec_1"
    assert stored["chips"][0]["link"] == types[0]["link"]
    assert bundle.build(stage)["map"]["chips"]


def test_a_rule_of_a_per_run_question_cannot_change_a_field_of_a_round(client):
    stage = _run_stage()
    design = opened(client, stage)
    body = save_body(design)
    body["controls"]["asked_once"] = {
        "label": "Asked once",
        "kind": "yesno",
        "per": "run",
        "when": [
            {"is": True, "do": [{"op": "add", "input": "in_stretches", "field": "lop", "n": 1}]}
        ],
    }
    resp = post_json(client, stage, body)
    assert resp.status_code == 400 and "once per run" in resp.json()["error"]
    assert all(t["per_round_only"] == bool(t["field"]) for t in design["rule_targets"])
