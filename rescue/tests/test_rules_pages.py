"""A stage's Rules pages: the rule set lists and the POSTs on them, deleting, update from the library,
re-score confirmation. What each rule does is tested in the evaluator, not here."""

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.rule_graph import model
from core.rule_graph.model import content_hash
from core.tests.factories import TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.rules import library, rescore
from rescue.rules import views as rule_views
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.rules.service import rule_set_for, unusable_reason
from rescue.tests.graph_builder import set_node
from rescue.tests.rules_helpers import (
    edit_url,
    host_client,
    linked_rule_set,
    messages,
    rules_stage,
    scored_run,
    stage_url,
    templates_url,
)
from rescue.tests.views_helpers import _rescue_league, _run_stage

pytestmark = pytest.mark.django_db

LINE = "Rescue Line 2026"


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


@pytest.mark.parametrize(
    ("kind", "shown", "hidden"),
    [
        (
            "line",
            LINE,
            ["Rescue Maze 2026", "Rescue Line Entry 2026", "Technical Challenge 2026"],
        ),
        ("line_entry", "Rescue Line Entry 2026", [LINE]),
        ("maze", "Rescue Maze 2026", [LINE]),
        ("maze", "Rescue Maze 2027", [LINE]),  # both years of the Maze rules are offered
    ],
)
def test_the_rules_page_offers_only_rule_sets_that_fit_the_stage(client, kind, shown, hidden):
    library.load_bundled()
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    provision_rescue_league(league, kind)
    stage = league.stages.get()
    host_client(client, tournament)
    page = client.get(templates_url(stage)).content.decode()
    assert shown in page
    assert not any(name in page for name in hidden)


def test_a_new_rule_set_from_a_stage_is_for_its_league_and_returns_to_the_stage(client):
    library.load_bundled()
    stage = _run_stage(stage_type="maze")
    tournament = stage.league.tournament
    host_client(client, tournament)
    url = templates_url(stage)
    resp = client.post(url, {"name": "Club cup", "league_type": "line", "action": "create"})
    assert resp.status_code == 302 and resp.url == url
    row = RescueRuleSet.objects.get(tournament=tournament, name="Club cup")
    assert (row.league_type, row.kind, row.variant) == ("maze", "standard", "")
    assert model.read(row.definition)["league"] == "maze"  # an empty graph to build on
    site = library.library_rows().get(name="Rescue Maze 2026")
    resp = client.post(url, {"action": "copy_library", "rule_set": site.pk})
    assert resp.url == url
    assert RescueRuleSet.objects.filter(tournament=tournament, source=site).exists()
    wrong = library.library_rows().get(name=LINE)
    assert client.post(url, {"action": "copy_library", "rule_set": wrong.pk}).status_code == 404


def test_a_new_rule_set_in_a_tournament_may_use_a_bundled_name(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    client.post(templates_url(stage), {"action": "create", "name": "Rescue Maze 2026"})
    assert RescueRuleSet.objects.filter(
        tournament=stage.league.tournament, name="Rescue Maze 2026"
    ).exists()


def test_use_and_copy_act_on_a_rule_set_of_the_tournament(client):
    library.load_bundled()
    stage = _run_stage()
    tournament = stage.league.tournament
    host_client(client, tournament)
    other = library.copy_to_tournament([library.library_rows().get(name=LINE)], tournament)[0]
    client.post(templates_url(stage), {"action": "use", "rule_set": other.pk})
    assert rule_set_for(stage) == other
    client.post(templates_url(stage), {"action": "copy", "rule_set": other.pk})
    assert RescueRuleSet.objects.filter(tournament=tournament, name__startswith=LINE).count() == 3


@pytest.mark.parametrize("action", ["use", "copy_library", "copy", "update", "delete"])
@pytest.mark.parametrize("posted", ["abc", "", "-1", "1.5", "99999999999999999999999"])
def test_a_rule_set_that_is_not_a_row_id_is_a_404(client, action, posted):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    resp = client.post(
        stage_url("rescue:stage_rules", stage), {"action": action, "rule_set": posted}
    )
    assert resp.status_code == 404


@pytest.mark.parametrize(
    ("action", "overrides"),
    [
        *[(a, {"league_type": "maze"}) for a in ("use", "copy", "update", "delete")],
        ("delete", {"variant": "entry"}),
    ],
)
def test_a_rule_set_of_another_league_type_or_variant_is_not_one_the_page_acts_on(
    client, action, overrides
):
    stage = _run_stage()
    tournament = stage.league.tournament
    host_client(client, tournament)
    other = _fresh(tournament, name="Other", **overrides)
    before = RescueRuleSet.objects.count()
    resp = client.post(
        stage_url("rescue:stage_rules", stage), {"action": action, "rule_set": other.pk}
    )
    assert resp.status_code == 404
    assert RescueRuleSet.objects.count() == before
    assert linked_rule_set(stage) != other


def test_use_refuses_a_new_rule_set_and_links_nothing(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    host_client(client, tournament)
    linked = rule_set_for(stage)
    resp = client.post(
        templates_url(stage), {"action": "use", "rule_set": _fresh(tournament).pk}, follow=True
    )
    assert "Fresh cannot score runs yet" in messages(resp)
    assert linked_rule_set(stage) == linked


# --- the editor's lookup comes before its action check -------------------------------------------


def test_the_editor_of_another_league_types_stage_is_a_404_whatever_the_action(client):
    line = _run_stage()
    maze = _run_stage(league=line.league, stage_type="maze")
    host_client(client, line.league.tournament)
    url = edit_url(maze, rule_set_for(line))
    assert client.post(url, {"action": "no-such-action"}).status_code == 404
    assert client.post(url, {"action": "check", "graph": "{}"}).status_code == 404


def test_an_unknown_editor_action_on_a_rule_set_of_the_stage_is_a_400(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    url = edit_url(stage, rule_set_for(stage))
    assert client.post(url, {"action": "no-such-action"}).status_code == 400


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


def test_a_rule_set_that_scored_runs_is_refused_with_a_message_not_a_server_error(client):
    old, _other, url = _moved_off(client)
    resp = client.post(url, {"action": "delete", "rule_set": old.pk}, follow=True)
    assert resp.status_code == 200
    assert "scored runs, so it cannot be deleted" in messages(resp)
    assert RescueRuleSet.objects.filter(pk=old.pk).exists()


def test_the_list_finds_rule_sets_that_scored_runs_in_one_query(client):
    _old, other, url = _moved_off(client)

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


def _copy_of_a_broken_library_row(stage):
    """The stage's own rule set, whose library row has since been saved with rules that fail."""
    rules = rule_set_for(stage)
    rules.source.definition = broken = model.empty_graph("line", "Broken")
    rules.source.save()
    return rules, broken


def test_update_from_library_keeps_the_rules_a_stage_scores_with_when_the_library_cannot_score(
    client,
):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    rules, _broken = _copy_of_a_broken_library_row(stage)
    kept = rules.definition
    resp = client.post(
        templates_url(stage), {"action": "update", "rule_set": rules.pk}, follow=True
    )
    assert "cannot score runs yet" in messages(resp)
    rules.refresh_from_db()
    assert rules.definition == kept and unusable_reason(kept) is None


def test_update_from_library_takes_unusable_rules_onto_a_rule_set_no_stage_uses(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    host_client(client, tournament)
    spare = library.copy_one(rule_set_for(stage).source, tournament)
    _rules, broken = _copy_of_a_broken_library_row(stage)
    assert spare.definition != broken
    client.post(templates_url(stage), {"action": "update", "rule_set": spare.pk})
    spare.refresh_from_db()
    assert spare.definition == broken


# --- the stage's pages ----------------------------------------------------------------------------


def test_the_stage_page_scores_no_runs_for_visitors_who_cannot_configure_the_league(monkeypatch):
    def boom(stage):
        raise AssertionError("the public stage page must not score runs")

    monkeypatch.setattr(rule_views.rescore, "stale_count", boom)
    monkeypatch.setattr(rule_views, "rule_set_for", boom)  # not even the rule set is read
    assert rule_views.rules_card(_run_stage(), caps=set()) is None


def test_the_stage_page_opens_for_a_stage_without_a_rule_set(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    RescueStageRules.objects.filter(stage=stage).delete()
    assert client.get(stage_url("rescue:stage", stage)).status_code == 200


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


def test_the_rules_page_is_one_page_of_three_cards_and_an_old_tab_link_still_works(client):
    library.load_bundled()
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    for suffix in ("", "?tab=templates", "?tab=active"):
        page = client.get(templates_url(stage) + suffix)
        assert page.status_code == 200
        body = page.content.decode()
        assert all(t in body for t in ("In use", "From this tournament", "From the library"))
        assert "page-tab" not in body
