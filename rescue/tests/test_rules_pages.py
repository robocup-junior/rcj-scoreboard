"""A stage's Rules pages: the rule set lists and the POSTs on them, deleting, update from the library,
re-score confirmation. What each rule does is tested in the evaluator, not here."""

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.models import TournamentMembership
from core.rule_graph import model
from core.rule_graph.model import content_hash
from rescue.rules import library, rescore
from rescue.rules import views as rule_views
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.rules.service import rule_set_for, unusable_reason
from rescue.tests.graph_builder import set_node
from rescue.tests.rules_helpers import (
    host_client,
    linked_rule_set,
    messages,
    rules_stage,
    scored_run,
    stage_url,
    templates_url,
)
from rescue.tests.views_helpers import _member, _run_stage
from tests.world import module_world

pytestmark = pytest.mark.django_db

LINE = "Rescue Line 2027"


def build_world():
    """A Line stage and a host on it, with the bundled rule sets loaded into the library."""
    library.load_bundled()
    stage = _run_stage()
    return stage, _member(stage.league.tournament, TournamentMembership.Role.HOST)


world = module_world(build_world)


def _fresh(tournament, **overrides):
    values = {
        "tournament": tournament,
        "name": "Fresh",
        "year": 2026,
        "league_type": "line",
        "definition": model.empty_graph("line", "Fresh"),
    }
    return RescueRuleSet.objects.create(**{**values, **overrides})


# --- the lists: what is offered, and what a posted rule set may be -----------------------


def test_a_new_rule_set_from_a_stage_is_for_its_league_and_use_and_copy_act_on_the_tournaments(
    client, world
):
    stage, host = world
    tournament = stage.league.tournament
    client.force_login(host)
    url = templates_url(stage)
    resp = client.post(url, {"name": "Club cup", "league_type": "maze", "action": "create"})
    assert resp.status_code == 302 and resp.url == url
    row = RescueRuleSet.objects.get(tournament=tournament, name="Club cup")
    assert (row.league_type, row.kind, row.variant) == ("line", "standard", "")  # the stage's own
    assert model.read(row.definition)["league"] == "line"  # an empty graph to build on
    client.post(url, {"action": "create", "name": "Rescue Maze 2027"})  # a bundled name is free
    assert RescueRuleSet.objects.filter(tournament=tournament, name="Rescue Maze 2027").exists()
    site = library.library_rows().get(name=LINE)
    resp = client.post(url, {"action": "copy_library", "rule_set": site.pk})
    assert resp.url == url
    assert RescueRuleSet.objects.filter(tournament=tournament, source=site).exists()
    wrong = library.library_rows().get(name="Rescue Maze 2027")
    assert client.post(url, {"action": "copy_library", "rule_set": wrong.pk}).status_code == 404

    other = library.copy_to_tournament([site], tournament)[0]
    client.post(url, {"action": "use", "rule_set": other.pk})
    assert rule_set_for(stage) == other
    count = RescueRuleSet.objects.filter(tournament=tournament, name__startswith=LINE).count()
    client.post(url, {"action": "copy", "rule_set": other.pk})
    assert (
        RescueRuleSet.objects.filter(tournament=tournament, name__startswith=LINE).count()
        == count + 1
    )

    linked = rule_set_for(stage)  # a new rule set cannot score runs yet: refused, nothing linked
    resp = client.post(url, {"action": "use", "rule_set": _fresh(tournament).pk}, follow=True)
    assert "Fresh cannot score runs yet" in messages(resp)
    assert linked_rule_set(stage) == linked


# --- deleting -------------------------------------------------------------------------------------


def _moved_off(client):
    """A stage whose rule set ``old`` scored a run but is no longer linked; the Rules page url."""
    library.load_bundled()
    stage = _run_stage()
    tournament = stage.league.tournament
    scored_run(stage)
    old = rule_set_for(stage)
    other = library.copy_to_tournament([library.library_rows().get(name=LINE)], tournament)[0]
    link = RescueStageRules.objects.get(stage=stage)
    link.rule_set = other
    link.save()
    host_client(client, tournament)
    return old, other, templates_url(stage)


def test_a_rule_set_that_scored_runs_is_refused_with_a_message_and_found_in_one_query(client):
    old, other, url = _moved_off(client)
    resp = client.post(url, {"action": "delete", "rule_set": old.pk}, follow=True)
    assert resp.status_code == 200
    assert "scored runs, so it cannot be deleted" in messages(resp)
    assert RescueRuleSet.objects.filter(pk=old.pk).exists()

    def count():
        with CaptureQueriesContext(connection) as ctx:
            client.get(url)
        return len(ctx)

    client.get(url)  # the first read makes the stage's judge screen
    before = count()
    for i in range(3):
        library.copy_one(other, other.tournament, name=f"Extra {i}")
    assert count() == before


# --- update from the library ----------------------------------------------------------------------


def test_update_from_library_keeps_a_stages_rules_but_takes_unusable_ones_onto_a_spare(
    client, world
):
    stage, host = world
    tournament = stage.league.tournament
    client.force_login(host)
    rules = rule_set_for(stage)
    spare = library.copy_one(rules.source, tournament)  # no stage uses it
    rules.source.definition = broken = model.empty_graph("line", "Broken")
    rules.source.save()  # the library row has since been saved with rules that fail
    assert spare.definition != broken
    kept = rules.definition
    resp = client.post(
        templates_url(stage), {"action": "update", "rule_set": rules.pk}, follow=True
    )
    assert "cannot score runs yet" in messages(resp)
    rules.refresh_from_db()
    assert rules.definition == kept and unusable_reason(kept) is None

    client.post(templates_url(stage), {"action": "update", "rule_set": spare.pk})
    spare.refresh_from_db()
    assert spare.definition == broken


# --- the stage's pages ----------------------------------------------------------------------------


def test_the_stage_page_scores_no_runs_for_visitors_who_cannot_configure_the_league(
    monkeypatch, world
):
    def boom(stage):
        raise AssertionError("the public stage page must not score runs")

    monkeypatch.setattr(rule_views.rescore, "stale_count", boom)
    monkeypatch.setattr(rule_views, "rule_set_for", boom)  # not even the rule set is read
    assert rule_views.rules_card(world[0], caps=set()) is None


def test_re_score_refuses_when_the_rules_changed_after_the_page_was_opened(client):
    stage = rules_stage()
    host_client(client, stage.league.tournament)
    run = scored_run(stage)
    rule_set = rule_set_for(stage)
    set_node(rule_set.definition, "bonus", value="7")
    rule_set.save()
    confirm = stage_url("rescue:stage_rescore", stage)
    seen = client.get(confirm).context["rules_hash"]
    set_node(rule_set.definition, "bonus", value="9")
    rule_set.save()
    resp = client.post(confirm, {"rules_hash": seen, "reason": "r"})
    assert resp.status_code == 302 and resp.url == confirm
    assert "rules changed since this page was opened" in " ".join(
        str(m) for m in get_messages(resp.wsgi_request)
    )
    run.refresh_from_db()
    assert run.score == 25
    rule_set.refresh_from_db()
    assert (
        client.post(
            confirm, {"rules_hash": content_hash(rule_set.definition), "reason": "r"}
        ).status_code
        == 302
    )
    run.refresh_from_db()
    assert run.score == 29 and rescore.stale_count(stage) == 0
