"""#382 S1: match importance, 0 to 1, with its reason."""

import pytest

from core.tests.factories import StageRoundFactory, TeamFactory
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS
from soccer.refplan.importance import ImportanceContext, match_importance
from soccer.tests.factories import MatchFactory, make_soccer_stage, report_match

pytestmark = pytest.mark.django_db


def _knockout(label, stage=None):
    stage = stage or make_soccer_stage(STAGE_TYPE_SINGLE_ELIM)[0]
    code = f"S{stage.pk}#1:{label}"
    return MatchFactory(stage=stage, code=code, home_team=None, away_team=None)


def _swiss(index, stage=None, **kwargs):
    if stage is None:
        stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, swiss_rounds=4)
    rnd = StageRoundFactory(stage=stage, index=index)
    return MatchFactory(stage=stage, stage_round=rnd, **kwargs)


def _group_match(**kwargs):
    stage, _ = make_soccer_stage()
    return MatchFactory(stage=stage, **kwargs)


def test_knockout_tiers_by_round():
    stage = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM)[0]
    found = {
        label: match_importance(_knockout(label, stage))
        for label in ("F", "3RD", "SF1", "QF2", "R16:3", "R32:1")
    }
    values = {label: importance.value for label, importance in found.items()}
    assert values == {"F": 1.0, "3RD": 0.8, "SF1": 0.8, "QF2": 0.6, "R16:3": 0.5, "R32:1": 0.4}
    assert found["F"].why == "Final"


def test_the_tier_order_is_final_semi_late_swiss_group():
    stage = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM)[0]
    final = match_importance(_knockout("F", stage)).value
    semi = match_importance(_knockout("SF2", stage)).value
    swiss_late = match_importance(_swiss(4, home_team=None, away_team=None)).value
    swiss_early = match_importance(_swiss(1, home_team=None, away_team=None)).value
    group = match_importance(_group_match(home_team=None, away_team=None)).value
    assert final > semi > swiss_late > swiss_early > group


def test_swiss_scores_by_round_of_the_planned_total():
    importance = match_importance(_swiss(2, home_team=None, away_team=None))
    assert importance.value == pytest.approx(0.4)
    assert importance.why == "Swiss round 2 of 4"


def test_standings_raise_a_match_between_the_top_teams():
    stage, _ = make_soccer_stage()
    teams = [TeamFactory(league=stage.league) for _ in range(4)]
    from core.tests.factories import StageEntryFactory

    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    # teams[0] and teams[1] win their games and so lead the table
    report_match(MatchFactory(stage=stage, home_team=teams[0], away_team=teams[2]), 3, 0)
    report_match(MatchFactory(stage=stage, home_team=teams[1], away_team=teams[3]), 2, 0)
    ctx = ImportanceContext()
    top = match_importance(MatchFactory(stage=stage, home_team=teams[0], away_team=teams[1]), ctx)
    bottom = match_importance(
        MatchFactory(stage=stage, home_team=teams[2], away_team=teams[3]), ctx
    )
    plain = match_importance(_group_match(home_team=None, away_team=None))
    assert top.value > bottom.value > plain.value - 1e-9
    assert top.value <= 1.0
    assert "top-2 teams" in top.why


def test_a_pending_match_scores_on_stage_and_round_only():
    stage, _ = make_soccer_stage()
    teams = [TeamFactory(league=stage.league) for _ in range(2)]
    pending = MatchFactory(stage=stage, home_team=teams[0], away_team=None)
    assert match_importance(pending).value == 0.2


def test_no_results_yet_means_no_standings_bonus():
    stage, _ = make_soccer_stage()
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league),
        away_team=TeamFactory(league=stage.league),
    )
    assert match_importance(match).value == 0.2
