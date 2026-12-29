"""A league's stage plan to-do (ST-001, F04) and the empty team lists of a stage (ST-022).

The plan is complete once the league's last stage has the tick "This is the last round" on the
setup Stages step. It starts ticked only for a grand final (P05a); a lone Swiss, round robin or
group phase waits for the host, and saving a plan without the tick warns. A stage without teams
no longer points at the dropped "Copy all teams" button.
"""

import dataclasses

import pytest

from core.scopes import StaffSnapshot
from core.setup import wizard
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.models import (
    KNOCKOUT_SINGLE_ROUND,
)
from soccer.stages import series

pytestmark = pytest.mark.django_db

HOST = StaffSnapshot(everything=True)
SEMIS = {"se_bracket_size": 4, "knockout_format": KNOCKOUT_SINGLE_ROUND, "third_place_match": False}


@pytest.fixture
def soccer(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SO", name="Soccer", league_type="soccer")


def _league(tournament, abbrev):
    """Another soccer league of the tournament: one league per scenario keeps them apart."""
    return LeagueFactory(tournament=tournament, abbrev=abbrev, league_type="soccer")


def _plan_items(*leagues, staff=HOST):
    """The "plan" to-do of each league, from ONE load of the tournament's to-do context."""
    tournament = leagues[0].tournament
    tournament.refresh_from_db()
    ctx = TodoContext.load(tournament, staff=staff, leagues=list(leagues))
    return [next(i for i in league_todo(league, ctx=ctx) if i.step == "plan") for league in leagues]


def _plan_item(league, staff=HOST):
    return _plan_items(league, staff=staff)[0]


def test_adding_a_stage_moves_the_tick_and_a_stage_with_fixtures_still_takes_it(soccer):
    series.apply_series(soccer, [series.Row(name="Swiss", kind=series.SWISS, rounds=3, last=True)])
    swiss = soccer.stages.get()
    assert _plan_item(soccer).done
    rows = series.rows_for(soccer)
    series.apply_series(
        soccer, [*rows, series.Row(name="Semis", kind=series.KNOCKOUT, size="round:4")]
    )
    meta = wizard.series_meta(soccer.tournament)
    assert series.LAST not in meta[str(swiss.pk)]
    assert not _plan_item(soccer).done

    league = _league(soccer.tournament, "FX")
    for seed in range(1, 5):
        TeamFactory(league=league, seed=seed)
    series.apply_series(
        league,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=2),
            series.Row(name="Semis", kind=series.KNOCKOUT, size="round:4"),
        ],
    )
    rows = series.rows_for(league)
    assert rows[0].locked
    result = series.apply_series(league, [rows[0], dataclasses.replace(rows[1], last=True)])
    assert _plan_item(league).done
    assert not result.notes  # the tick is not an intake change
    # Untick on the stage with fixtures: the plan reopens.
    rows = series.rows_for(league)
    rows[1].last = False
    series.apply_series(league, rows)
    assert not _plan_item(league).done


# -- the tick on the Stages page --------------------------------------------------------------
