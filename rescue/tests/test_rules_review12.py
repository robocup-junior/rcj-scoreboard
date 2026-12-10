"""Review 12 of the rescue rule graph: the editor looks the rule set up before it reads the action,
the site library keeps the bundled names for the bundled rule sets, and a hand-made POST on a
stage's Rules page that names a missing, non-numeric or foreign rule set is a 404."""

import logging

import pytest
from django.urls import reverse

from rescue.rules import library, service
from rescue.rules.graph import model
from rescue.rules.graph.dryrun import problems
from rescue.rules.graph.nodes import NODE_FUNCS, RuleError
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.rules.service import (
    RulesCannotScore,
    rule_set_for,
    score_run,
    unusable_reason,
)
from rescue.tests.test_rules_graph_storage import _stage_url
from rescue.tests.test_rules_service import PAYLOAD, _host_client, _scored_run
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db

BUNDLED = "Rescue Line 2026"


def _messages(resp):
    return " ".join(str(m) for m in resp.context["messages"])


def _fresh(tournament, **overrides):
    values = {
        "tournament": tournament,
        "name": "Fresh",
        "year": 2026,
        "league_type": "line",
        "definition": model.empty_graph("line", "Fresh"),
    }
    return RescueRuleSet.objects.create(**{**values, **overrides})


# ---- the editor's lookup comes before its action check ---------------------------------------


def test_the_editor_of_another_league_types_stage_is_a_404_whatever_the_action(client):
    line = _run_stage()
    maze = _run_stage(league=line.league, stage_type="maze")
    _host_client(client, line.league.tournament)
    line_rules = rule_set_for(line)
    url = _stage_url("rescue:rule_set_edit", maze, rule_set=line_rules.pk)
    assert client.post(url, {"action": "no-such-action"}).status_code == 404
    assert client.post(url, {"action": "check", "graph": "{}"}).status_code == 404


def test_an_unknown_editor_action_on_a_rule_set_of_the_stage_is_a_400(client):
    stage = _run_stage()
    _host_client(client, stage.league.tournament)
    url = _stage_url("rescue:rule_set_edit", stage, rule_set=rule_set_for(stage).pk)
    assert client.post(url, {"action": "no-such-action"}).status_code == 400


# ---- the site library --------------------------------------------------------------------------


def test_new_on_the_site_library_refuses_every_bundled_name(admin_client):
    for name in library.bundled_names():
        resp = admin_client.post(
            reverse("rescue_rules:library"),
            {"action": "create", "name": name, "league_type": "maze"},
            follow=True,
        )
        assert "bundled rule set's name" in _messages(resp), name
    assert not RescueRuleSet.objects.filter(tournament=None).exists()


def test_new_on_the_site_library_still_takes_another_name(admin_client):
    resp = admin_client.post(
        reverse("rescue_rules:library"),
        {"action": "create", "name": "Regional Line", "league_type": "line"},
    )
    assert resp.status_code == 302
    assert library.library_rows().get().name == "Regional Line"


def test_new_in_a_tournament_may_use_a_bundled_name(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    client.post(
        _stage_url("rescue:stage_rules", stage) + "?tab=templates",
        {"action": "create", "name": "Rescue Maze 2026"},
    )
    assert RescueRuleSet.objects.filter(tournament=tournament, name="Rescue Maze 2026").exists()


def test_a_library_post_without_an_action_is_a_400_not_a_missing_page(admin_client):
    assert admin_client.post(reverse("rescue_rules:library")).status_code == 400


# ---- the stage's Rules page: a posted rule_set --------------------------------------------------


@pytest.mark.parametrize("action", ["use", "copy_library", "copy", "update", "delete"])
@pytest.mark.parametrize("posted", ["abc", "", "-1", "1.5", "99999999999999999999999"])
def test_a_rule_set_that_is_not_a_row_id_is_a_404(client, action, posted):
    stage = _run_stage()
    _host_client(client, stage.league.tournament)
    resp = client.post(
        _stage_url("rescue:stage_rules", stage), {"action": action, "rule_set": posted}
    )
    assert resp.status_code == 404


@pytest.mark.parametrize("action", ["use", "copy", "update", "delete"])
def test_a_rule_set_of_another_league_type_is_not_one_the_page_acts_on(client, action):
    stage = _run_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    maze = _fresh(tournament, name="Other league", league_type="maze", source=None)
    before = RescueRuleSet.objects.count()
    resp = client.post(
        _stage_url("rescue:stage_rules", stage), {"action": action, "rule_set": maze.pk}
    )
    assert resp.status_code == 404
    assert RescueRuleSet.objects.count() == before
    assert RescueStageRules.objects.get(stage=stage).rule_set != maze


def test_a_rule_set_of_another_variant_is_not_one_the_page_acts_on(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    entry = _fresh(tournament, name="Entry", variant="entry")
    resp = client.post(
        _stage_url("rescue:stage_rules", stage), {"action": "delete", "rule_set": entry.pk}
    )
    assert resp.status_code == 404
    entry.refresh_from_db()


# ---- Update from library -----------------------------------------------------------------------


def _copy_of_a_broken_library_row(stage):
    """The stage's own rule set, whose library row has since been saved with rules that fail."""
    rules = rule_set_for(stage)
    broken = model.empty_graph("line", "Broken")
    rules.source.definition = broken
    rules.source.save()
    return rules, broken


def test_update_from_library_keeps_the_rules_a_stage_scores_with_when_the_library_cannot_score(
    client,
):
    stage = _run_stage()
    _host_client(client, stage.league.tournament)
    rules, _broken = _copy_of_a_broken_library_row(stage)
    kept = rules.definition
    resp = client.post(
        _stage_url("rescue:stage_rules", stage) + "?tab=templates",
        {"action": "update", "rule_set": rules.pk},
        follow=True,
    )
    assert "cannot score runs yet" in _messages(resp)
    rules.refresh_from_db()
    assert rules.definition == kept
    assert unusable_reason(rules.definition) is None


def test_update_from_library_takes_unusable_rules_onto_a_rule_set_no_stage_uses(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    _host_client(client, tournament)
    rules, broken = _copy_of_a_broken_library_row(stage)
    spare = library.copy_one(rules.source, tournament)
    client.post(
        _stage_url("rescue:stage_rules", stage) + "?tab=templates",
        {"action": "update", "rule_set": spare.pk},
    )
    spare.refresh_from_db()
    assert spare.definition == broken


# ---- scoring messages and logs -----------------------------------------------------------------


def _node_fault(monkeypatch, error):
    def broken(*_args, **_kwargs):
        raise error

    monkeypatch.setitem(NODE_FUNCS, "final", broken)


def test_a_refusal_from_the_dry_run_does_not_repeat_its_own_prefix(monkeypatch):
    stage = _run_stage()
    run = _scored_run(stage)
    _node_fault(monkeypatch, RuleError("gives nothing"))
    monkeypatch.setattr(service, "_VERDICTS", {})  # the graph passed before the fault, unseen
    with pytest.raises(RulesCannotScore) as refused:
        score_run(run, PAYLOAD)
    assert "cannot be scored" not in refused.value.reason
    assert "gives nothing" in refused.value.reason


def test_an_engine_fault_in_the_dry_run_is_logged_with_its_traceback(monkeypatch, caplog):
    graph = library.default_for("line").definition
    _node_fault(monkeypatch, AttributeError("oops"))
    with caplog.at_level(logging.ERROR, logger="rescue.rules.graph.dryrun"):
        found = problems(graph)
    assert any("AttributeError: oops" in p.message for p in found)
    assert caplog.records and all(r.exc_info for r in caplog.records)


def test_a_rule_error_in_the_dry_run_is_not_logged_as_a_fault(monkeypatch, caplog):
    graph = library.default_for("line").definition
    _node_fault(monkeypatch, RuleError("gives nothing"))
    with caplog.at_level(logging.ERROR, logger="rescue.rules.graph.dryrun"):
        found = problems(graph)
    assert any("gives nothing" in p.message for p in found)
    assert caplog.records == []
