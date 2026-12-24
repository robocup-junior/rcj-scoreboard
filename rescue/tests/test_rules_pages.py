"""A stage's Rules pages: the rule set lists and the POSTs on them, deleting, update from the library,
re-score confirmation. What each rule does is tested in the evaluator, not here."""

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.models import TournamentMembership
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
from rescue.tests.views_helpers import _member, _rescue_league, _run_stage
from tests.world import module_world

pytestmark = pytest.mark.django_db

LINE = "Rescue Line 2026"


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


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("kind", "shown", "hidden"),
    [
        (
            "line",
            [LINE],
            ["Rescue Maze 2026", "Rescue Line Entry 2026", "Technical Challenge 2026"],
        ),
        ("line_entry", ["Rescue Line Entry 2026"], [LINE]),
        ("maze", ["Rescue Maze 2026", "Rescue Maze 2027"], [LINE]),  # both years are offered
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
    assert all(name in page for name in shown)
    assert not any(name in page for name in hidden)


@pytest.mark.sweep
def test_the_rules_page_is_one_page_of_three_cards_for_a_stage_with_or_without_a_rule_set(
    client, world
):
    stage, host = world
    client.force_login(host)
    for suffix in ("", "?tab=templates", "?tab=active"):  # an old tab link still works
        page = client.get(templates_url(stage) + suffix)
        assert page.status_code == 200
        body = page.content.decode()
        assert all(t in body for t in ("In use", "From this tournament", "From the library"))
        assert "page-tab" not in body
    RescueStageRules.objects.filter(stage=stage).delete()
    assert client.get(stage_url("rescue:stage", stage)).status_code == 200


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
    client.post(url, {"action": "create", "name": "Rescue Maze 2026"})  # a bundled name is free
    assert RescueRuleSet.objects.filter(tournament=tournament, name="Rescue Maze 2026").exists()
    site = library.library_rows().get(name=LINE)
    resp = client.post(url, {"action": "copy_library", "rule_set": site.pk})
    assert resp.url == url
    assert RescueRuleSet.objects.filter(tournament=tournament, source=site).exists()
    wrong = library.library_rows().get(name="Rescue Maze 2026")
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


@pytest.mark.sweep
def test_a_rule_set_that_is_not_one_the_page_acts_on_is_a_404(client, world):
    stage, host = world
    tournament = stage.league.tournament
    client.force_login(host)
    url = stage_url("rescue:stage_rules", stage)
    rule_set_for(stage)
    before = RescueRuleSet.objects.count()
    for action in ("use", "copy_library", "copy", "update", "delete"):
        for posted in (
            "abc",
            "",
            "99999999999999999999999",
        ):  # not a row id; "-1", "1.5" read alike
            resp = client.post(url, {"action": action, "rule_set": posted})
            assert resp.status_code == 404, (action, posted)
    # a rule set of another league type or variant
    for action, overrides in (
        ("use", {"league_type": "maze"}),
        ("delete", {"league_type": "maze"}),
        ("delete", {"variant": "entry"}),
    ):
        other = _fresh(tournament, name="Other", **overrides)
        count = RescueRuleSet.objects.count()
        resp = client.post(url, {"action": action, "rule_set": other.pk})
        assert resp.status_code == 404, (action, overrides)
        assert RescueRuleSet.objects.count() == count
        assert linked_rule_set(stage) != other
        other.delete()
    assert RescueRuleSet.objects.count() == before


@pytest.mark.sweep
def test_the_editor_looks_the_rule_set_up_before_it_checks_the_action(client, world):
    line, host = world
    client.force_login(host)
    maze = _run_stage(league=line.league, stage_type="maze")
    url = edit_url(maze, rule_set_for(line))  # another league type's stage: 404 whatever the action
    assert client.post(url, {"action": "no-such-action"}).status_code == 404
    assert client.post(url, {"action": "check", "graph": "{}"}).status_code == 404
    url = edit_url(line, rule_set_for(line))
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
