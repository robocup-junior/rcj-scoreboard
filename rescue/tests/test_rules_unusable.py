"""A rule set whose graph fails the editor's check or dry run is never linked to a stage, never
scores a run and never re-scores one: a New rule set (a Final score node and no links) would give
every run 0."""

import json

import pytest
from django.urls import reverse

from rescue.models import RescueRun
from rescue.rules import library, rescore
from rescue.rules.graph import model
from rescue.rules.models import RescueRuleSet, RescueRuleSetVersion, RescueStageRules
from rescue.rules.service import RulesCannotScore, rule_set_for, score_run, unusable_reason
from rescue.tests.test_judging_simulation import (
    _judge_url as sim_judge_url,
)
from rescue.tests.test_judging_simulation import _simulation_run, _simulation_stage
from rescue.tests.test_rules_graph_storage import _use_definition
from rescue.tests.test_rules_service import _host_client, _scored_run
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db


def _new_rule_set(tournament, league_type="line"):
    """What the New button stores: the Final score node alone."""
    return RescueRuleSet.objects.create(
        tournament=tournament,
        name="Fresh",
        year=2026,
        league_type=league_type,
        definition=model.empty_graph(league_type, "Fresh"),
    )


def _rules_url(stage):
    return reverse(
        "rescue:stage_rules",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def test_use_refuses_a_new_rule_set_and_links_nothing(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    linked = rule_set_for(stage)
    fresh = _new_rule_set(tournament)
    resp = client.post(
        _rules_url(stage) + "?tab=templates", {"action": "use", "rule_set": fresh.pk}, follow=True
    )
    text = " ".join(str(m) for m in resp.context["messages"])
    assert "Fresh cannot score runs yet" in text and "Open it in the editor" in text
    assert "needs a link into" in text  # the first problem, by name
    assert RescueStageRules.objects.get(stage=stage).rule_set == linked


def test_use_still_links_a_rule_set_that_passes(client):
    library.load_bundled()
    stage = _run_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    other = library.copy_to_tournament(
        [library.library_rows().get(name="Rescue Line 2026")], tournament
    )[0]
    client.post(_rules_url(stage) + "?tab=templates", {"action": "use", "rule_set": other.pk})
    assert rule_set_for(stage) == other


def test_notes_never_block_and_every_bundled_rule_set_passes():
    entries = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    assert entries
    for entry in entries:
        assert unusable_reason(entry["definition"]) is None, entry["name"]


def test_judging_with_a_stored_graph_that_fails_the_check_scores_nothing(client):
    stage = _simulation_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    _use_definition(stage, model.empty_graph("simulation", "Fresh"))
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    versions = RescueRuleSetVersion.objects.count()
    resp = client.post(
        sim_judge_url(tournament, stage.league, stage, run),
        {"score": 3, "minutes": 1, "seconds": 2},
        follow=True,
    )
    text = " ".join(str(m) for m in resp.context["messages"])
    assert "The rules cannot score this run: " in text and "Run scored" not in text
    run.refresh_from_db()
    assert run.status == RescueRun.Status.PENDING
    assert RescueRuleSetVersion.objects.count() == versions  # no version taken for it
    with pytest.raises(RulesCannotScore, match="needs a link into"):
        score_run(run, {"score": 3, "minutes": 1, "seconds": 2})


def test_re_score_lists_every_run_with_the_reason_and_writes_nothing():
    stage = _run_stage()
    runs = [_scored_run(stage), _scored_run(stage)]
    scores = [run.score for run in runs]
    _use_definition(stage, model.empty_graph("line", "Fresh"))
    rows = rescore.plan(stage)
    assert len(rows) == 2 and all(row.new is None for row in rows)
    assert all(row.why.startswith("The rules cannot score this run: ") for row in rows)
    assert rescore.apply(stage) == 0
    assert rescore.stale_counts(stage) == {}
    for run, score in zip(runs, scores, strict=True):
        run.refresh_from_db()
        assert run.score == score != 0
