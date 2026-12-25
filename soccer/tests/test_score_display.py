"""Actual and counted score on every result view, with the cap rule as tooltip (#433), and
the Schedule page's "Not scheduled" status (D-SCH-1, #376)."""

import pytest

from core.tests.factories import StageEntryFactory
from soccer.models import Match
from soccer.results.scoring import cap_rule_text, result_rule
from soccer.tests.factories import MatchFactory, report_match

pytestmark = pytest.mark.django_db

RULE = cap_rule_text(10)


def _capped(stage):
    """A 15:3 win under the league's default 10-goal cap, with entered teams."""
    assert stage.league.goal_diff_cap == 10
    match = MatchFactory(stage=stage)
    for team in (match.home_team, match.away_team):
        StageEntryFactory(stage=stage, team=team)
    return report_match(match, 15, 3)


@pytest.mark.sweep
def test_rule_only_for_a_score_the_cap_cut(stage):
    capped = _capped(stage)
    assert result_rule(capped, 10) == RULE
    assert result_rule(capped, None) == ""
    close = report_match(MatchFactory(stage=stage), 4, 2)
    assert result_rule(close, 10) == ""
    forfeit = report_match(
        MatchFactory(stage=stage),
        15,
        0,
        status=Match.Status.FORFEITED,
        home_points=3,
        away_points=0,
    )
    assert result_rule(forfeit, 10) == ""
