"""Fixes after the first review of the rule sets: rules the engine cannot run are refused,
tournament copy and delete, re-score of corrected runs, the default rule set, deleting a rule set
that scored runs, and cards that keep their typed fields when another card moves."""

import json

import pytest
from django.urls import reverse

from core.models import Tournament
from core.setup.copy_tournament import copy_setup
from core.tests.factories import TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.rules import library, rescore
from rescue.rules.engine import Instance, Observations, evaluate
from rescue.rules.models import RescueRuleSet
from rescue.rules.schema import validate
from rescue.rules.service import rule_set_for
from rescue.tests.test_rules_editor import _editor_url, _fields
from rescue.tests.test_rules_service import (
    _definition,
    _element,
    _host_client,
    _scored_run,
)
from rescue.tests.views_helpers import _rescue_league, _run_stage

pytestmark = pytest.mark.django_db


def _item(key="victim", **extra):
    return {"key": key, "label": key, "where": "tile", "repeats": False, "attributes": [], **extra}


# --- what validate lets through, the engine can run ------------------------------------------------


def test_points_per_tile_need_the_stretches_of_a_path_as_their_source():
    el = _element(
        "a",
        {"map_items": "tile"},
        {"per_tile_by_attempt": [5, 3], "attempt_counter": "lop"},
    )
    definition = _definition(
        map_items=[_item("tile")],
        counters=[{"key": "lop", "label": "LoP", "scope": "section", "min": 0}],
        elements=[el],
    )
    assert any("stretches between checkpoints" in p for p in validate(definition))


def test_a_choice_is_made_once_per_run():
    el = _element(
        "a",
        {"map_items": "tile"},
        0,
        judge="choice",
        choices=[{"key": "x", "label": "X", "points": 1}],
    )
    definition = _definition(map_items=[_item("tile")], elements=[el])
    assert any("once per run" in p for p in validate(definition))


def test_a_table_missing_a_category_or_a_scale_row_scores_zero_points_and_scale_one():
    victim = _item(
        "victim",
        attributes=[
            {
                "key": "kind",
                "label": "Kind",
                "set_by": "map",
                "values": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}],
            }
        ],
    )
    table = _element("t", {"map_items": "victim"}, {"by_attribute": ["kind"], "table": {"a": 7}})
    scaled = _element(
        "s",
        {"map_items": "victim"},
        10,
        multiply_by_attribute={"attribute": "kind", "table": {"a": 2000}},
    )
    definition = _definition(map_items=[victim], elements=[table, scaled])
    assert validate(definition) == []
    obs = Observations(
        instances={
            "map_items:victim": [
                Instance("1", True, {"kind": "a"}),
                Instance("2", True, {"kind": "b"}),
            ]
        }
    )
    assert evaluate(definition, obs).score == 7 + 0 + 20 + 10  # "b" has no row: 0 points, scale 1


def test_a_choice_the_judge_log_does_not_name_scores_nothing_instead_of_failing():
    el = _element(
        "a", {"run": True}, 0, judge="choice", choices=[{"key": "x", "label": "X", "points": 5}]
    )
    obs = Observations(instances={"run:a": [Instance("a", "gone")]})
    assert evaluate(_definition(elements=[el]), obs).score == 0


def test_a_breakdown_holds_only_numbers_a_json_field_can_save():
    victim = _item(
        "victim",
        attributes=[
            {
                "key": "kind",
                "label": "Kind",
                "set_by": "map",
                "values": [{"key": "a", "label": "A"}],
            }
        ],
    )
    scaled = _element(
        "s",
        {"map_items": "victim"},
        5,
        multiply_by_attribute={"attribute": "kind", "table": {"a": 1500}},
    )
    bonus = {
        "key": "b",
        "label": "B",
        "when": [],
        "constant": 0,
        "terms": [{"element_points": "s", "times": 1}],
        "min": None,
        "max": None,
    }
    definition = _definition(map_items=[victim], elements=[scaled], bonuses=[bonus])
    obs = Observations(instances={"map_items:victim": [Instance("1", True, {"kind": "a"})]})
    result = evaluate(definition, obs)
    json.dumps(result.breakdown)  # a Fraction would raise TypeError here
    assert result.breakdown[-1]["points"] == 7.5
    assert result.score == 15  # 7.5 + 7.5, a whole number


def test_a_quantity_table_of_ten_or_more_rows_is_valid_and_kept_in_order():
    table = {str(i): i * 10 for i in range(1, 12)}
    definition = _definition(elements=[_element("a", {"run": True}, {"by_quantity": table})])
    assert validate(definition) == []


# --- tournament copy and delete ------------------------------------------------------------------


def test_copying_a_tournament_with_maze_and_maze_entry_copies_the_shared_rules_once():
    source, target = TournamentFactory(), TournamentFactory()
    for abbrev, kind in (("RM", "maze"), ("RME", "maze_entry")):
        provision_rescue_league(_rescue_league(source, abbrev=abbrev), kind)
    shared = {rule_set_for(s) for s in source.leagues.first().stages.all()} | {
        rule_set_for(s) for s in source.leagues.last().stages.all()
    }
    assert len(shared) == 1
    copy_setup(source, target)
    stages = [s for league in target.leagues.all() for s in league.stages.all()]
    assert len({rule_set_for(s).pk for s in stages}) == 1
    assert RescueRuleSet.objects.filter(tournament=target).count() == 1


def test_a_tournament_with_an_empty_rescue_league_can_be_deleted(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    resp = client.post(f"/t/{tournament.slug}/delete/", {"confirm_slug": tournament.slug})
    assert resp["Location"] == "/"
    assert not Tournament.objects.filter(pk=tournament.pk).exists()


def test_a_rule_set_a_stage_still_uses_cannot_be_deleted_from_under_it():
    from django.db.models import RestrictedError

    stage = _run_stage()
    with pytest.raises(RestrictedError):
        rule_set_for(stage).delete()


# --- re-score ----------------------------------------------------------------------------------------


def test_a_score_corrected_by_hand_survives_a_re_score_and_is_listed_as_corrected():
    stage = _run_stage()
    run = _scored_run(stage)
    run.score = 99  # corrected in the run form
    run.save()
    rule_set = rule_set_for(stage)
    rule_set.definition["bonuses"][1]["constant"] = 7
    rule_set.save()
    rows = rescore.plan(stage)
    assert [r.why for r in rows] == ["Score corrected by hand: kept"]
    assert rescore.stale_counts(stage) == {}
    assert rescore.apply(stage) == 0
    run.refresh_from_db()
    assert run.score == 99


def test_a_run_that_was_not_corrected_is_still_re_scored():
    stage = _run_stage()
    run = _scored_run(stage)
    rule_set = rule_set_for(stage)
    rule_set.definition["bonuses"][1]["constant"] = 7
    rule_set.save()
    assert rescore.apply(stage) == 1
    run.refresh_from_db()
    assert run.score == 27


# --- the default rule set -----------------------------------------------------------------------------


def test_a_library_rule_set_a_site_admin_makes_never_becomes_the_default():
    library.load_bundled()
    RescueRuleSet.objects.create(
        name="A first draft",
        league_type="line",
        kind="standard",
        year=2026,
        variant="",
        definition={},
    )
    stage = _run_stage()
    assert rule_set_for(stage).name == "Rescue Line 2026"
    assert rule_set_for(stage).definition["elements"]


def test_a_missing_default_is_loaded_without_resetting_edited_library_rows():
    library.load_bundled()
    edited = library.library_rows().get(name="Rescue Maze 2026")
    edited.definition = {**edited.definition, "time_limit_seconds": 1}
    edited.save()
    library.library_rows().filter(name="Rescue Line 2026").delete()
    stage = _run_stage()
    assert rule_set_for(stage).name == "Rescue Line 2026"
    edited.refresh_from_db()
    assert edited.definition["time_limit_seconds"] == 1


# --- deleting a rule set that scored runs --------------------------------------------------------------


def test_a_rule_set_that_scored_runs_is_refused_with_a_message_not_a_server_error(client):
    library.load_bundled()
    stage = _run_stage()
    tournament = stage.league.tournament
    run = _scored_run(stage)
    other = library.copy_to_tournament(
        [library.library_rows().get(name="Rescue Line 2024")], tournament
    )[0]
    old = rule_set_for(stage)
    from rescue.rules.models import RescueStageRules

    link = RescueStageRules.objects.get(stage=stage)
    link.rule_set = other
    link.save()
    _host_client(client, tournament)
    url = reverse(
        "rescue:stage_rules",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    resp = client.post(
        url + "?tab=templates", {"action": "delete", "rule_set": old.pk}, follow=True
    )
    assert resp.status_code == 200
    assert b"scored runs, so it cannot be deleted" in resp.content
    assert RescueRuleSet.objects.filter(pk=old.pk).exists()
    run.refresh_from_db()
    assert run.rule_version.rule_set == old


# --- cards keep their typed fields when another card moves ----------------------------------------------


def _unreadable_second_card(stage):
    rule_set = rule_set_for(stage)
    post = _fields(rule_set.definition, "line")
    first, second = rule_set.definition["elements"][:2]
    post["elements-1-group"] = "Typed into the second card"
    post["elements-1-max_total"] = "1.5"  # cannot be read
    return rule_set, post, first, second


@pytest.mark.parametrize("action", ["remove:elements:0", "up:elements:1", "down:elements:0"])
def test_a_typed_value_and_its_problem_move_with_their_card(client, action):
    stage = _run_stage()
    _host_client(client, stage.league.tournament)
    rule_set, post, first, second = _unreadable_second_card(stage)
    url = _editor_url(stage, rule_set)
    resp = client.post(url, {**post, "action": action})
    assert resp.status_code == 200
    draft = json.loads(resp.context["draft_json"])
    keys = [e["key"] for e in draft["elements"]]
    where = keys.index(second["key"])
    page = resp.content.decode()
    assert f'name="elements-{where}-max_total" value="1.5"' in page
    # Fix it where it now is and Save: the right item gets the value, no other item changes.
    post = _fields(draft, "line")
    post[f"elements-{where}-max_total"] = "4"
    assert client.post(url, post).status_code == 302
    rule_set.refresh_from_db()
    saved = {e["key"]: e for e in rule_set.definition["elements"]}
    assert saved[second["key"]]["max_total"] == 4
    assert all("max_total" not in e for k, e in saved.items() if k != second["key"])
    assert (action.startswith("remove")) == (first["key"] not in saved)


def test_an_engine_or_map_change_after_scoring_does_not_make_a_run_look_corrected():
    stage = _run_stage()
    run = _scored_run(stage)
    # What the old version would earn today differs from what it earned then (the map was edited or
    # the engine changed): the run still has the score it was given, so it is not "corrected".
    version = run.rule_version
    version.definition["bonuses"][1]["constant"] = 99
    version.save()
    rule_set = rule_set_for(stage)
    rule_set.definition["bonuses"][1]["constant"] = 7
    rule_set.save()
    assert rescore.stale_counts(stage) == {1: 1}
    assert rescore.apply(stage) == 1
