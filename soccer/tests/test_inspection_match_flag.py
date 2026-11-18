"""The results-entry grid flags uninspected teams for the match day."""

import datetime
import zoneinfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.tests.factories import TeamFactory
from inspection.service import tournament_today
from inspection.tests.factories import LeagueInspectionFactory, RobotFactory
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

DAY = datetime.date(2026, 6, 10)


def _uninspected_match(stage, day):
    """A match on ``day`` whose teams each field one robot without a record."""
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=stage.league),
        away_team=TeamFactory(league=stage.league),
    )
    RobotFactory(team=match.home_team, number=1)
    RobotFactory(team=match.away_team, number=1)
    tz = zoneinfo.ZoneInfo(stage.league.tournament.timezone)
    match.scheduled_start = datetime.datetime.combine(day, datetime.time(9, 0), tzinfo=tz)
    match.save(update_fields=["scheduled_start"])
    return match


def _results_url(stage):
    return reverse("soccer:results_entry", kwargs={"slug": stage.league.tournament.slug})


@pytest.mark.parametrize(
    "inspectable, days_ahead, flagged",
    [(True, None, True), (False, None, False), (True, 2, False)],
)
def test_results_entry_marks_uninspected_team(
    scorer_client, stage, inspectable, days_ahead, flagged
):
    if inspectable:
        LeagueInspectionFactory(league=stage.league, robots_per_team=1)
    # Recording is today-only, so a future match can never be cleared ahead of time.
    today = tournament_today(stage.league.tournament)
    day = DAY if days_ahead is None else today + datetime.timedelta(days=days_ahead)
    _uninspected_match(stage, day)
    resp = scorer_client.get(_results_url(stage), {"date": day.isoformat()})
    assert resp.status_code == 200
    assert (b"inspection-blocked" in resp.content) is flagged


def test_results_entry_inspection_queries_do_not_grow_with_grid(scorer_client, stage):
    LeagueInspectionFactory(league=stage.league, robots_per_team=1)

    def grid_queries():
        with CaptureQueriesContext(connection) as ctx:
            assert scorer_client.get(_results_url(stage)).status_code == 200
        return len(ctx)

    _uninspected_match(stage, DAY)
    baseline = grid_queries()
    for offset in range(1, 4):
        _uninspected_match(stage, DAY + datetime.timedelta(days=offset))
    assert grid_queries() == baseline
