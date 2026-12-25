"""soccer/inspection_gate.py: matches as inspection occasions (``match:<pk>``)."""

import datetime as dt

import pytest

from core.tests.factories import TeamFactory
from inspection.models import Inspection
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.inspection_gate import KIND
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.facets import Scenario, scenario
from tests.helpers import change

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(stage):
    return LeagueInspectionFactory(league=stage.league, mode="every_game", robots_per_team=1)


@pytest.fixture
def team(stage, setup):
    team = TeamFactory(league=stage.league)
    RobotFactory(team=team, number=1)
    return team


def at(hours):
    return dt.datetime.now(dt.UTC) + dt.timedelta(hours=hours)


@pytest.mark.sweep
class TestNextOccasion(Scenario, shared=("team",)):
    def facet_is_the_teams_next_scheduled_match(self, stage, team):
        MatchFactory(stage=stage, home_team=team, scheduled_start=at(-2))
        soon = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
        MatchFactory(stage=stage, away_team=team, scheduled_start=at(3))
        occasion = KIND.next_occasion(team)
        assert occasion.key == KIND.key(soon)
        assert occasion.starts_at == soon.scheduled_start
        assert occasion.label.startswith(f"match {soon.label}")

    def facet_skips_a_bye(self, stage, team):
        MatchFactory(
            stage=stage, home_team=team, away_team=None, is_bye=True, scheduled_start=at(1)
        )
        real = MatchFactory(stage=stage, away_team=team, scheduled_start=at(2))
        assert KIND.next_occasion(team).key == KIND.key(real)

    def facet_skips_a_played_match(self, stage, team):
        done = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
        change(done, status=Match.Status.CANCELLED)
        real = MatchFactory(stage=stage, home_team=team, scheduled_start=at(2))
        assert KIND.next_occasion(team).key == KIND.key(real)

    def facet_none_without_a_future_scheduled_match(self, stage, team):
        MatchFactory(stage=stage, home_team=team, scheduled_start=at(-3))
        MatchFactory(stage=stage, home_team=team, scheduled_start=None)
        assert KIND.next_occasion(team) is None


def facet_occasions_on_lists_the_teams_matches_of_the_day_in_time_order(stage, team):
    tz = dt.UTC
    tournament = stage.league.tournament
    from core.models import tournament_tz

    tz = tournament_tz(tournament)
    day = dt.datetime.now(tz).date()
    other_day = day + dt.timedelta(days=2)

    def start(date, hour):
        return dt.datetime.combine(date, dt.time(hour, 0), tzinfo=tz)

    late = MatchFactory(stage=stage, home_team=team, scheduled_start=start(day, 15))
    early = MatchFactory(stage=stage, away_team=team, scheduled_start=start(day, 9))
    MatchFactory(stage=stage, home_team=team, scheduled_start=start(other_day, 9))
    MatchFactory(
        stage=stage, home_team=TeamFactory(league=stage.league), scheduled_start=start(day, 11)
    )
    MatchFactory(
        stage=stage, home_team=team, away_team=None, is_bye=True, scheduled_start=start(day, 12)
    )
    cancelled = MatchFactory(stage=stage, home_team=team, scheduled_start=start(day, 13))
    change(cancelled, status=Match.Status.CANCELLED)
    keys = [o.key for o in KIND.occasions_on([team], day)]
    assert keys == [KIND.key(early), KIND.key(late)]
    assert KIND.occasions_on([team], day)[0].label.endswith(f"at 09:00 {early.scheduled_start:%Z}")


class TestOccasionError(Scenario, shared=("team",)):
    def robot(self, team):
        return team.robots.get()

    def facet_is_fine_for_an_upcoming_match_of_the_team(self, stage, team, setup):
        match = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
        assert KIND.occasion_error(self.robot(team), setup, KIND.key(match)) is None

    def facet_unknown_match(self, team, setup):
        error = KIND.occasion_error(self.robot(team), setup, "match:999999")
        assert error == "That match does not exist."
        assert KIND.occasion_error(self.robot(team), setup, "junk") == "That match does not exist."

    def facet_another_tournaments_match_is_not_described(self, team, setup):
        """The key may name any match; the error says nothing of one that is not the team's."""
        match = MatchFactory()  # in a tournament of its own
        error = KIND.occasion_error(self.robot(team), setup, KIND.key(match))
        assert error == "That is not a match of this team."

    def facet_league_not_inspecting_before_every_match(self, stage, team, setup):
        match = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
        change(setup.league.inspection_points.get(), moment="daily")
        setup = type(setup).objects.get(pk=setup.pk)
        error = KIND.occasion_error(self.robot(team), setup, KIND.key(match))
        assert error == "This league does not inspect before every match."

    def facet_a_match_that_is_over(self, stage, team, setup):
        match = MatchFactory(stage=stage, home_team=team, scheduled_start=at(-1))
        change(match, status=Match.Status.CANCELLED)
        key = KIND.key(match)
        assert "not an upcoming match" in KIND.occasion_error(self.robot(team), setup, key)


def facet_occasion_starts(stage, team):
    timed = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
    untimed = MatchFactory(stage=stage, home_team=team, scheduled_start=None)
    starts = KIND.occasion_starts([KIND.key(timed), KIND.key(untimed), "match:999999", "x"])
    assert starts == {KIND.key(timed): timed.scheduled_start, KIND.key(untimed): None}


def facet_deleting_a_match_deletes_its_occasion_inspections_only(stage, team):
    robot = team.robots.get()
    doomed = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
    kept = MatchFactory(stage=stage, home_team=team, scheduled_start=at(2))
    InspectionFactory(robot=robot, occasion=KIND.key(doomed))
    other = InspectionFactory(robot=robot, occasion=KIND.key(kept))
    plain = InspectionFactory(robot=robot, occasion="")
    doomed.delete()
    assert set(Inspection.objects.values_list("pk", flat=True)) == {other.pk, plain.pk}
    assert not Inspection.objects.filter(occasion=f"match:{doomed.pk}").exists()


test_scenarios = scenario("team")
