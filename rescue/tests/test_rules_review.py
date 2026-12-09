"""Rule sets after the first review: tournament copy and delete, re-score of corrected runs, the
default rule set, deleting a rule set that scored runs, and the Rules pages."""

import pytest
from django.urls import reverse

from core.models import Tournament
from core.setup.copy_tournament import copy_setup
from core.tests.factories import TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueRun
from rescue.rules import library, rescore
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.rules.service import rule_set_for
from rescue.tests.graph_builder import set_node
from rescue.tests.test_rules_service import _host_client, _scored_run
from rescue.tests.views_helpers import _rescue_league, _run_stage

pytestmark = pytest.mark.django_db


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
    set_node(rule_set.definition, "fx_5.out", value="7")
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
    set_node(rule_set.definition, "fx_5.out", value="7")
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
    assert rule_set_for(stage).definition["nodes"]


def test_a_missing_default_is_loaded_without_resetting_edited_library_rows():
    library.load_bundled()
    edited = library.library_rows().get(name="Rescue Maze 2026")
    edited.definition = {**edited.definition, "name": "Edited"}
    edited.save()
    library.library_rows().filter(name="Rescue Line 2026").delete()
    stage = _run_stage()
    assert rule_set_for(stage).name == "Rescue Line 2026"
    edited.refresh_from_db()
    assert edited.definition["name"] == "Edited"


# --- deleting a rule set that scored runs --------------------------------------------------------------


def test_a_rule_set_that_scored_runs_is_refused_with_a_message_not_a_server_error(client):
    library.load_bundled()
    stage = _run_stage()
    tournament = stage.league.tournament
    run = _scored_run(stage)
    other = library.copy_to_tournament(
        [library.library_rows().get(name="Rescue Line 2026")], tournament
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


# --- the Rules pages ----------------------------------------------------------------------------------


def test_an_engine_or_map_change_after_scoring_does_not_make_a_run_look_corrected():
    stage = _run_stage()
    run = _scored_run(stage)
    # What the old version would earn today differs from what it earned then (the map was edited or
    # the engine changed): the run still has the score it was given, so it is not "corrected".
    version = run.rule_version
    set_node(version.definition, "fx_5.out", value="99")
    version.save()
    rule_set = rule_set_for(stage)
    set_node(rule_set.definition, "fx_5.out", value="7")
    rule_set.save()
    assert rescore.stale_counts(stage) == {1: 1}
    assert rescore.apply(stage) == 1


def test_the_rules_page_does_not_say_every_run_is_current_while_a_signed_run_is_on_older_rules(
    client,
):
    stage = _run_stage()
    run = _scored_run(stage)
    run.status = RescueRun.Status.SIGNED
    run.save()
    rule_set = rule_set_for(stage)
    set_node(rule_set.definition, "fx_5.out", value="7")
    rule_set.save()
    _host_client(client, stage.league.tournament)
    url = reverse(
        "rescue:stage_rules",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )
    page = client.get(url).content.decode()
    assert "Every scored run used the current rules" not in page
    assert "1 scored run still uses older rules and is kept as it is" in page
    assert "Re-score with the current rules" not in page  # nothing it could change


def test_the_stage_page_scores_no_runs_for_visitors_who_cannot_configure_the_league(monkeypatch):
    from rescue.rules import views as rule_views

    def boom(stage):
        raise AssertionError("the public stage page must not score runs")

    monkeypatch.setattr(rule_views.rescore, "stale_counts", boom)
    card = rule_views.rules_card(_run_stage(), caps=set())
    assert card["stale_runs"] == 0 and not card["can_configure"]
    assert any(n["binds"] == "line.exit" for n in card["inputs"])


def test_the_delete_confirm_reads_plainly(client):
    stage = _run_stage()
    _host_client(client, stage.league.tournament)
    tab = reverse(
        "rescue:stage_rules",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )
    listing = client.get(tab, {"tab": "templates"}).content.decode()
    assert "Scores already given keep the rules" not in listing


def test_the_simulation_preview_is_told_the_score_inputs_limits(client):
    from rescue.tests.test_judging_simulation import _judge_url, _simulation_run, _simulation_stage

    stage = _simulation_stage()
    tournament = stage.league.tournament
    run = _simulation_run(stage, status=RescueRun.Status.PENDING)
    rule_set = rule_set_for(stage)
    set_node(rule_set.definition, "in_score", min=-50, max=400)
    rule_set.save()
    _host_client(client, tournament)
    page = client.get(_judge_url(tournament, stage.league, stage, run)).content.decode()
    assert 'data-min-score="-50"' in page and 'data-max-score="400"' in page


@pytest.mark.parametrize("to", [RescueRun.Status.PENDING, RescueRun.Status.NO_SHOW])
def test_a_run_whose_result_is_cleared_no_longer_holds_its_rule_set(to):
    from rescue.run_writes import status_change

    stage = _run_stage()
    run = _scored_run(stage)
    rule_set = rule_set_for(stage)
    set_node(rule_set.definition, "fx_5.out", value="7")
    rule_set.save()
    assert rescore.older_counts(stage) == 1
    status_change(run, to)
    run.refresh_from_db()
    assert run.rule_version is None
    assert rescore.older_counts(stage) == 0
    assert not RescueRun.objects.filter(rule_version__rule_set=rule_set).exists()


# --- rule set list: Delete state and copy names ----------------------------------------------------


def _moved_off(client):
    """A stage whose rule set ``old`` scored a run but is no longer linked, and the list page url."""
    library.load_bundled()
    stage = _run_stage()
    tournament = stage.league.tournament
    _scored_run(stage)
    old = rule_set_for(stage)
    other = library.copy_to_tournament(
        [library.library_rows().get(name="Rescue Line 2026")], tournament
    )[0]
    link = RescueStageRules.objects.get(stage=stage)
    link.rule_set = other
    link.save()
    _host_client(client, tournament)
    url = reverse(
        "rescue:stage_rules",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    return old, other, url + "?tab=templates"


def _row_html(page, rule_set):
    return page.content.decode().split(f'data-rule-set="{rule_set.pk}"')[1].split("</tr>")[0]


def test_the_list_disables_delete_for_a_rule_set_that_scored_runs(client):
    old, other, url = _moved_off(client)
    page = client.get(url)
    unused = library.copy_one(other, other.tournament, name="Unused")
    page = client.get(url)
    scored, free = _row_html(page, old), _row_html(page, unused)
    assert "disabled" in scored and 'value="delete"' not in scored
    assert "scored runs, so it cannot be deleted" in scored
    assert 'value="delete"' in free and "disabled" not in free


def test_the_list_finds_rule_sets_that_scored_runs_in_one_query(client):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    _old, other, url = _moved_off(client)

    def count():
        with CaptureQueriesContext(connection) as ctx:
            client.get(url)
        return len(ctx)

    before = count()
    for i in range(3):
        library.copy_one(other, other.tournament, name=f"Extra {i}")
    assert count() == before


@pytest.mark.parametrize("length", [114, 120])
def test_copying_a_rule_set_with_a_long_name_keeps_the_copy_name_in_the_field(length):
    library.load_bundled()
    tournament = _run_stage().league.tournament
    source = library.copy_to_tournament(
        [library.library_rows().get(name="Rescue Line 2026")], tournament
    )[0]
    source.name = "n" * length
    source.save()
    first = library.copy_one(source, tournament)
    second = library.copy_one(source, tournament)
    limit = RescueRuleSet._meta.get_field("name").max_length
    names = {source.name, first.name, second.name}
    assert len(names) == 3 and all(len(n) <= limit for n in names)
