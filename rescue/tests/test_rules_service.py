"""Rule sets in use: a stage's copy, versions and scoring, re-score, deleting, copying a tournament."""

import threading

import pytest
from django.db import connection
from django.db.models import RestrictedError

from core.models import Tournament
from core.setup.copy_tournament import copy_setup
from core.tests.factories import TournamentFactory, UserFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueRun
from rescue.rules import rescore, service
from rescue.rules.graph.nodes import NODE_FUNCS, RuleError
from rescue.rules.models import RescueRuleSet, RescueRuleSetVersion, RescueStageRules
from rescue.rules.service import (
    NoRuleSet,
    RulesCannotScore,
    ensure_stage_rules,
    rule_set_for,
    score_run,
)
from rescue.run_writes import status_change
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.graph_builder import set_node
from rescue.tests.rules_helpers import (
    PAYLOAD,
    host_client,
    rules_stage,
    scored_run,
    small_rules,
    use_definition,
)
from rescue.tests.views_helpers import _rescue_league, _run_stage

pytestmark = pytest.mark.django_db


def _edit_bonus(stage, value):
    rule_set = rule_set_for(stage)
    set_node(rule_set.definition, "bonus", value=value)
    rule_set.save()


# --- stages, versions, scoring ---------------------------------------------------------------


def test_a_new_run_stage_gets_its_tournament_copy_of_the_default_rules():
    stage = _run_stage()
    rule_set = rule_set_for(stage)
    assert rule_set.tournament == stage.league.tournament
    assert rule_set.source.is_library and rule_set.name == "Rescue Line 2026"
    assert ensure_stage_rules(stage).rule_set == rule_set
    assert RescueRuleSet.objects.filter(tournament=stage.league.tournament).count() == 1


def test_a_line_entry_league_scores_with_the_entry_rules():
    league = _rescue_league(TournamentFactory())
    provision_rescue_league(league, "line_entry")
    assert rule_set_for(league.stages.get()).variant == "entry"


def test_the_stages_of_one_tournament_share_the_one_copy():
    tournament = TournamentFactory()
    first = _run_stage(tournament)
    second = _run_stage(tournament, league=_rescue_league(tournament, abbrev="R2"))
    assert rule_set_for(first) == rule_set_for(second)


def test_scoring_stores_the_version_and_the_breakdown_and_editing_keeps_old_runs_on_theirs():
    stage = rules_stage()
    first = scored_run(stage)
    assert first.score == 25 and "add" in {b["node"] for b in first.judge_log["breakdown"]}
    assert scored_run(stage).rule_version == first.rule_version  # same rules, same version

    _edit_bonus(stage, "7")
    later = scored_run(stage)
    assert (later.rule_version.number, later.score) == (2, 27)
    first.refresh_from_db()
    assert (first.rule_version.number, first.score) == (1, 25)


@pytest.mark.skipif(connection.vendor != "postgresql", reason="needs row locks and real threads")
@pytest.mark.django_db(transaction=True)
def test_two_first_scorings_at_once_write_one_version():
    rule_set, errors, ready = rule_set_for(rules_stage()), [], threading.Barrier(2)

    def worker():
        try:
            ready.wait()
            rule_set.current_version()
        except Exception as exc:
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert RescueRuleSetVersion.objects.filter(rule_set=rule_set).count() == 1


def test_a_stage_without_a_rule_set_is_refused_not_given_one_while_scoring():
    stage = _run_stage()
    RescueStageRules.objects.filter(stage=stage).delete()
    with pytest.raises(NoRuleSet):
        score_run(RescueRunFactory(stage=stage, map=RescueMapFactory(stage=stage)), PAYLOAD)
    assert not RescueStageRules.objects.filter(stage=stage).exists()


def test_a_refusal_from_the_dry_run_does_not_repeat_its_own_prefix(monkeypatch):
    run = scored_run(rules_stage())

    def broken(*_args, **_kwargs):
        raise RuleError("gives nothing")

    monkeypatch.setitem(NODE_FUNCS, "final", broken)
    monkeypatch.setattr(service, "_VERDICTS", {})  # the graph passed before the fault, unseen
    with pytest.raises(RulesCannotScore) as refused:
        score_run(run, PAYLOAD)
    assert "cannot be scored" not in refused.value.reason
    assert "gives nothing" in refused.value.reason


# --- re-score ----------------------------------------------------------------------------------


def test_rescore_lists_old_and_new_and_leaves_runs_without_a_judge_log():
    stage = rules_stage()
    scored = scored_run(stage)
    by_hand = RescueRunFactory(
        stage=stage, map=RescueMapFactory(stage=stage), score=40, status=RescueRun.Status.SCORED
    )
    assert rescore.plan(stage)[0].run == by_hand  # not re-scorable, listed
    _edit_bonus(stage, "7")
    assert rescore.stale_count(stage) == 1
    rows = {row.run.pk: row for row in rescore.plan(stage)}
    assert rows[scored.pk].new["score"] == 27 and rows[scored.pk].changed
    assert rows[by_hand.pk].new is None and "No judge log" in rows[by_hand.pk].why

    assert rescore.apply(stage, user=UserFactory(), reason="Bonus is 7") == 1
    scored.refresh_from_db()
    by_hand.refresh_from_db()
    assert (scored.score, scored.rule_version.number, by_hand.score) == (27, 2, 40)
    assert [e["reason"] for e in scored.judge_log["rescored"]] == ["Bonus is 7"]
    assert rescore.stale_count(stage) == 0


def test_a_signed_run_is_not_re_scored_by_default_but_counts_as_on_older_rules():
    stage = rules_stage()
    run = scored_run(stage)
    run.status = RescueRun.Status.SIGNED
    run.save()
    _edit_bonus(stage, "7")
    assert rescore.apply(stage, user=UserFactory(), reason="r") == 0
    assert rescore.older_counts(stage) == 1
    run.refresh_from_db()
    assert run.score == 25


def test_a_score_corrected_by_hand_survives_a_re_score_and_is_listed_as_corrected():
    stage = rules_stage()
    run = scored_run(stage)
    run.score = 99  # corrected in the run form
    run.save()
    _edit_bonus(stage, "7")
    assert [r.why for r in rescore.plan(stage)] == ["Score corrected by hand: kept"]
    assert rescore.stale_count(stage) == 0
    assert rescore.apply(stage, user=UserFactory(), reason="r") == 0
    run.refresh_from_db()
    assert run.score == 99


def test_an_engine_or_map_change_after_scoring_does_not_make_a_run_look_corrected():
    stage = rules_stage()
    run = scored_run(stage)
    # What the old version would earn today differs from what it earned then: the run still has the
    # score it was given, so it is not "corrected".
    set_node(run.rule_version.definition, "bonus", value="99")
    run.rule_version.save()
    _edit_bonus(stage, "7")
    assert rescore.stale_count(stage) == 1
    assert rescore.apply(stage, user=UserFactory(), reason="r") == 1


@pytest.mark.parametrize("to", [RescueRun.Status.PENDING, RescueRun.Status.NO_SHOW])
def test_a_run_whose_result_is_cleared_no_longer_holds_its_rule_set(to):
    stage = rules_stage()
    run = scored_run(stage)
    _edit_bonus(stage, "7")
    assert rescore.older_counts(stage) == 1
    status_change(run, to)
    run.refresh_from_db()
    assert run.rule_version is None and rescore.older_counts(stage) == 0


# --- copying and deleting ----------------------------------------------------------------------


def test_copying_the_setup_carries_the_edited_rules_and_leaves_no_second_default():
    source, target = TournamentFactory(), TournamentFactory()
    league = _rescue_league(source)
    provision_rescue_league(league, "line")
    stage = league.stages.get()
    use_definition(stage, small_rules())
    _edit_bonus(stage, "9")  # any edit: the copy must carry it, not reload the default

    copy_setup(source, target)

    copied = rule_set_for(target.leagues.get().stages.get())
    assert copied.definition == rule_set_for(stage).definition
    assert copied.source == rule_set_for(stage).source
    assert RescueRuleSet.objects.filter(tournament=target).count() == 1


def test_copying_a_tournament_with_maze_and_maze_entry_copies_the_shared_rules_once():
    source, target = TournamentFactory(), TournamentFactory()
    for abbrev, kind in (("RM", "maze"), ("RME", "maze_entry")):
        provision_rescue_league(_rescue_league(source, abbrev=abbrev), kind)
    shared = {rule_set_for(s) for league in source.leagues.all() for s in league.stages.all()}
    assert len(shared) == 1
    copy_setup(source, target)
    stages = [s for league in target.leagues.all() for s in league.stages.all()]
    assert len({rule_set_for(s).pk for s in stages}) == 1
    assert RescueRuleSet.objects.filter(tournament=target).count() == 1


def test_a_rule_set_a_stage_still_uses_cannot_be_deleted_from_under_it():
    with pytest.raises(RestrictedError):
        rule_set_for(_run_stage()).delete()


def test_a_tournament_with_an_empty_rescue_league_can_be_deleted(client):
    stage = _run_stage()
    tournament = stage.league.tournament
    host_client(client, tournament)
    resp = client.post(f"/t/{tournament.slug}/delete/", {"confirm_slug": tournament.slug})
    assert resp["Location"] == "/"
    assert not Tournament.objects.filter(pk=tournament.pk).exists()
