"""Rule sets in use: a stage's copy, versions and scoring, re-score, deleting, copying a tournament."""

import pytest

from core.setup.copy_tournament import copy_setup
from core.tests.factories import TournamentFactory, UserFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueRun
from rescue.rules import rescore
from rescue.rules.models import RescueRuleSet
from rescue.rules.service import (
    rule_set_for,
)
from rescue.tests.graph_builder import set_node
from rescue.tests.rules_helpers import (
    rules_stage,
    scored_run,
    small_rules,
    use_definition,
)
from rescue.tests.views_helpers import _rescue_league, _run_stage
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_plain():
    return _run_stage()


def build_small():
    return rules_stage()


plain = module_world(build_plain)  # a stage on the default rules
small = module_world(build_small)  # a stage on the small hand-built rules


def _edit_bonus(stage, value):
    rule_set = rule_set_for(stage)
    set_node(rule_set.definition, "bonus", value=value)
    rule_set.save()


# --- stages, versions, scoring ---------------------------------------------------------------


# --- re-score ----------------------------------------------------------------------------------


def test_a_signed_run_is_not_re_scored_by_default_but_counts_as_on_older_rules(small):
    stage = small
    run = scored_run(stage)
    run.status = RescueRun.Status.SIGNED
    run.save()
    _edit_bonus(stage, "7")
    assert rescore.apply(stage, user=UserFactory(), reason="r") == 0
    assert rescore.older_counts(stage) == 1
    run.refresh_from_db()
    assert run.score == 25


def test_a_score_corrected_by_hand_survives_a_re_score_and_is_listed_as_corrected(small):
    stage = small
    run = scored_run(stage)
    run.score = 99  # corrected in the run form
    run.save()
    _edit_bonus(stage, "7")
    assert [r.why for r in rescore.plan(stage)] == ["Score corrected by hand: kept"]
    assert rescore.stale_count(stage) == 0
    assert rescore.apply(stage, user=UserFactory(), reason="r") == 0
    run.refresh_from_db()
    assert run.score == 99


def test_an_engine_or_map_change_after_scoring_does_not_make_a_run_look_corrected(small):
    stage = small
    run = scored_run(stage)
    # What the old version would earn today differs from what it earned then: the run still has the
    # score it was given, so it is not "corrected".
    set_node(run.rule_version.definition, "bonus", value="99")
    run.rule_version.save()
    _edit_bonus(stage, "7")
    assert rescore.stale_count(stage) == 1
    assert rescore.apply(stage, user=UserFactory(), reason="r") == 1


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


@pytest.mark.sweep
def test_a_new_stage_takes_the_rule_set_of_its_leagues_first_stage(small):
    second = _run_stage(league=small.league)
    assert rule_set_for(second) == rule_set_for(small)
