"""soccer/inspection_gate.py: matches as inspection occasions (``match:<pk>``)."""

import datetime as dt

import pytest

from core.tests.factories import TeamFactory
from inspection.models import Inspection
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.inspection_gate import KIND
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.facets import facet

pytestmark = pytest.mark.django_db

HOOKS = KIND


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


class TestNextOccasion:
    def facet_is_the_teams_next_scheduled_match(self, stage, team):
        MatchFactory(stage=stage, home_team=team, scheduled_start=at(-2))
        soon = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
        MatchFactory(stage=stage, away_team=team, scheduled_start=at(3))
        occasion = HOOKS.next_occasion(team)
        assert occasion.key == KIND.key(soon)
        assert occasion.starts_at == soon.scheduled_start
        assert occasion.label.startswith(f"match {soon.label}")

    def facet_skips_a_bye(self, stage, team):
        MatchFactory(
            stage=stage, home_team=team, away_team=None, is_bye=True, scheduled_start=at(1)
        )
        real = MatchFactory(stage=stage, away_team=team, scheduled_start=at(2))
        assert HOOKS.next_occasion(team).key == KIND.key(real)

    def facet_skips_a_played_match(self, stage, team):
        done = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
        done.status = Match.Status.CANCELLED
        done.save()
        real = MatchFactory(stage=stage, home_team=team, scheduled_start=at(2))
        assert HOOKS.next_occasion(team).key == KIND.key(real)

    def facet_none_without_a_future_scheduled_match(self, stage, team):
        MatchFactory(stage=stage, home_team=team, scheduled_start=at(-3))
        MatchFactory(stage=stage, home_team=team, scheduled_start=None)
        assert HOOKS.next_occasion(team) is None

    @pytest.mark.sweep
    @pytest.mark.django_db
    def test_scenarios(self, request, stage, team):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request, stage, team):  # is_the_teams_next_scheduled_match
            self.facet_is_the_teams_next_scheduled_match(stage=stage, team=team)
        with facet(request, stage, team):  # skips_a_bye
            self.facet_skips_a_bye(stage=stage, team=team)
        with facet(request, stage, team):  # skips_a_played_match
            self.facet_skips_a_played_match(stage=stage, team=team)
        with facet(request, stage, team):  # none_without_a_future_scheduled_match
            self.facet_none_without_a_future_scheduled_match(stage=stage, team=team)


def facet_occasions_today_lists_the_teams_matches_of_the_day_in_time_order(stage, team):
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
    cancelled.status = Match.Status.CANCELLED
    cancelled.save()
    keys = [o.key for o in HOOKS.occasions_today(team, day)]
    assert keys == [KIND.key(early), KIND.key(late)]
    assert HOOKS.occasions_today(team, day)[0].label.endswith(
        f"at 09:00 {early.scheduled_start:%Z}"
    )


class TestOccasionError:
    def robot(self, team):
        return team.robots.get()

    def facet_is_fine_for_an_upcoming_match_of_the_team(self, stage, team, setup):
        match = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
        assert HOOKS.occasion_error(self.robot(team), setup, KIND.key(match)) is None

    def facet_unknown_match(self, team, setup):
        """A match that is not there reads as one of another team: the words do not tell
        which match ids are taken."""
        error = HOOKS.occasion_error(self.robot(team), setup, "match:999999")
        assert error == "That is not a match of this team."
        assert HOOKS.occasion_error(self.robot(team), setup, "junk") == error

    def facet_another_tournaments_match_is_not_described(self, team, setup):
        """The key may name any match; the error says nothing of one that is not the team's."""
        match = MatchFactory()  # in a tournament of its own
        error = HOOKS.occasion_error(self.robot(team), setup, KIND.key(match))
        assert error == "That is not a match of this team."

    def facet_league_not_inspecting_before_every_match(self, stage, team, setup):
        match = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
        point = setup.league.inspection_points.get()
        point.moment = "daily"
        point.save()
        setup = type(setup).objects.get(pk=setup.pk)
        error = HOOKS.occasion_error(self.robot(team), setup, KIND.key(match))
        assert error == "This league does not inspect before every match."
        # Here too a missing match and another tournament's get the same words.
        missing = HOOKS.occasion_error(self.robot(team), setup, "match:999999")
        foreign = HOOKS.occasion_error(self.robot(team), setup, KIND.key(MatchFactory()))
        assert missing == foreign == "That is not a match of this team."

    def facet_a_played_match_only_when_correcting(self, stage, team, setup):
        match = MatchFactory(stage=stage, home_team=team, scheduled_start=at(-1))
        match.status = Match.Status.CANCELLED
        match.save()
        key = KIND.key(match)
        assert "not an upcoming match" in HOOKS.occasion_error(self.robot(team), setup, key)
        assert HOOKS.occasion_error(self.robot(team), setup, key, correcting=True) is None

    @pytest.mark.django_db
    def test_scenarios(self, request, stage, setup, team):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request, stage, setup, team):  # is_fine_for_an_upcoming_match_of_the_team
            self.facet_is_fine_for_an_upcoming_match_of_the_team(
                stage=stage, team=team, setup=setup
            )
        with facet(request, stage, setup, team):  # unknown_match
            self.facet_unknown_match(team=team, setup=setup)
        with facet(request, stage, setup, team):  # another_tournaments_match_is_not_described
            self.facet_another_tournaments_match_is_not_described(team=team, setup=setup)
        with facet(request, stage, setup, team):  # league_not_inspecting_before_every_match
            self.facet_league_not_inspecting_before_every_match(stage=stage, team=team, setup=setup)
        with facet(request, stage, setup, team):  # a_played_match_only_when_correcting
            self.facet_a_played_match_only_when_correcting(stage=stage, team=team, setup=setup)


def facet_occasion_starts(stage, team):
    timed = MatchFactory(stage=stage, home_team=team, scheduled_start=at(1))
    untimed = MatchFactory(stage=stage, home_team=team, scheduled_start=None)
    starts = HOOKS.occasion_starts([KIND.key(timed), KIND.key(untimed), "match:999999", "x"])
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


@pytest.mark.django_db
def test_scenarios(request, stage, team):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(
        request, stage, team
    ):  # occasions_today_lists_the_teams_matches_of_the_day_in_time_order
        facet_occasions_today_lists_the_teams_matches_of_the_day_in_time_order(
            stage=stage, team=team
        )
    with facet(request, stage, team):  # occasion_starts
        facet_occasion_starts(stage=stage, team=team)
    with facet(request, stage, team):  # deleting_a_match_deletes_its_occasion_inspections_only
        facet_deleting_a_match_deletes_its_occasion_inspections_only(stage=stage, team=team)
