"""The inspection resolver (#403): who may play, per mode, per robot and per team."""

import datetime as dt
import zoneinfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from inspection.models import Inspection
from inspection.rules import Need, day_clearances
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.inspection_gate import match_block, match_clearances, match_occasion
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

DAY1 = dt.date(2026, 6, 10)
DAY2 = DAY1 + dt.timedelta(days=1)
COND = "conditional"


@pytest.fixture
def tournament():
    return TournamentFactory(timezone="Europe/Bratislava")


@pytest.fixture
def stage(tournament):
    return StageFactory(league=LeagueFactory(tournament=tournament))


def setup_profile(stage, mode, robots=2):
    return LeagueInspectionFactory(league=stage.league, mode=mode, robots_per_team=robots)


def make_match(stage, day, hour=10, tz="Europe/Bratislava", minute=0):
    match = MatchFactory(stage=stage)
    match.scheduled_start = dt.datetime.combine(
        day, dt.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tz)
    )
    match.save(update_fields=["scheduled_start"])
    for team in (match.home_team, match.away_team):
        for number in (1, 2):
            RobotFactory(team=team, number=number)
    return match


def robot(match, number=1, side="home"):
    return getattr(match, f"{side}_team").robots.get(number=number)


def home(match):
    return match_clearances([match])[(match.pk, "home")]


def needs(match, number=1):
    return home(match).robots[number - 1].needs


class TestOnce:
    def test_nothing_recorded_needs_an_inspection(self, stage):
        setup_profile(stage, "once")
        assert needs(make_match(stage, DAY1)) == (Need.INSPECTION,)

    def test_day_one_pass_covers_day_two(self, stage):
        setup_profile(stage, "once")
        match = make_match(stage, DAY2)
        InspectionFactory(robot=robot(match), inspection_date=DAY1)
        assert needs(match) == ()

    def test_fail_then_a_later_pass(self, stage):
        setup_profile(stage, "once")
        match = make_match(stage, DAY2)
        InspectionFactory(robot=robot(match), inspection_date=DAY1, result="fail")
        assert needs(match) == (Need.FAILED,)
        InspectionFactory(robot=robot(match), inspection_date=DAY2)
        assert needs(match) == ()


class TestDaily:
    def test_day_one_pass_does_not_cover_day_two(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY2)
        InspectionFactory(robot=robot(match), inspection_date=DAY1)
        assert needs(match) == (Need.INSPECTION_TODAY,)
        assert home(match).robots[0].status == "missing"

    def test_a_day_two_pass_covers_a_second_match_that_day(self, stage):
        setup_profile(stage, "daily")
        first = make_match(stage, DAY2, hour=9)
        InspectionFactory(robot=robot(first), inspection_date=DAY2)
        assert needs(first) == ()

    def test_day_one_conditional_still_blocks_day_two(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY2)
        inspection = InspectionFactory(robot=robot(match), inspection_date=DAY1, result=COND)
        condition = inspection.conditions.create(text="Tape")
        assert needs(match) == (Need.CONDITIONS,)
        assert home(match).robots[0].open_conditions == (condition,)
        InspectionFactory(robot=robot(match), inspection_date=DAY2)  # a day 2 pass replaces it
        assert needs(match) == ()

    def test_a_fail_on_the_day(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY1)
        InspectionFactory(robot=robot(match), inspection_date=DAY1, result="fail")
        assert needs(match) == (Need.FAILED,)


class TestEveryGame:
    def test_a_full_inspection_for_match_a_covers_a_only(self, stage):
        setup_profile(stage, "every_game")
        a = make_match(stage, DAY1, hour=9)
        b = make_match(stage, DAY1, hour=11)
        b.home_team = a.home_team
        b.save()
        InspectionFactory(robot=robot(a), inspection_date=DAY1, occasion=match_occasion(a))
        assert needs(a) == () and home(a).robots[0].pregame_inspected is True
        assert needs(b) == (Need.PREGAME_INSPECTION,)

    def test_a_conditional_registered_ahead_for_a_later_game_does_not_block_an_earlier_one(
        self, stage
    ):
        setup_profile(stage, "every_game")
        a = make_match(stage, DAY1, hour=9)
        b = make_match(stage, DAY1, hour=11)
        b.home_team = a.home_team
        b.save()
        InspectionFactory(robot=robot(a), inspection_date=DAY1, occasion=match_occasion(a))
        InspectionFactory(
            robot=robot(a), inspection_date=DAY1, occasion=match_occasion(b), result=COND
        )
        assert needs(a) == ()
        assert needs(b) == (Need.CONDITIONS,)

    def test_deleting_matches_takes_their_pregame_inspections_with_them(self, stage):
        setup_profile(stage, "every_game")
        a = make_match(stage, DAY1, hour=9)
        b = make_match(stage, DAY1, hour=11)
        b.home_team = a.home_team
        b.save()
        for match in (a, b):
            InspectionFactory(robot=robot(a), inspection_date=DAY1, occasion=match_occasion(match))
        stage.delete()  # two games of one robot on one day must not collide as plain records
        assert not Inspection.objects.exists()

    def test_an_earlier_day_does_not_count(self, stage):
        setup_profile(stage, "every_game")
        match = make_match(stage, DAY2)
        InspectionFactory(robot=robot(match), inspection_date=DAY1)
        assert needs(match) == (Need.PREGAME_INSPECTION,)

    def test_a_plain_daily_inspection_never_counts(self, stage):
        setup_profile(stage, "every_game")
        match = make_match(stage, DAY1)
        InspectionFactory(robot=robot(match), inspection_date=DAY1)
        assert needs(match) == (Need.PREGAME_INSPECTION,)

    def test_a_fail_for_the_match(self, stage):
        setup_profile(stage, "every_game")
        match = make_match(stage, DAY1)
        InspectionFactory(
            robot=robot(match),
            inspection_date=DAY1,
            occasion=match_occasion(match),
            result="fail",
        )
        assert needs(match) == (Need.FAILED,)

    def test_day_view_has_no_match(self, stage):
        profile = setup_profile(stage, "every_game")
        match = make_match(stage, DAY1)
        clearance = day_clearances([match.home_team], profile, DAY1)[match.home_team.pk]
        assert clearance.status == "pregame"


class TestCarryOver:
    @pytest.mark.parametrize("mode", ["once", "daily", "every_game"])
    def test_cleared_conditional_stops_blocking(self, stage, mode):
        setup_profile(stage, mode)
        match = make_match(stage, DAY2)
        inspection = InspectionFactory(robot=robot(match), inspection_date=DAY1, result=COND)
        assert Need.CONDITIONS in needs(match)
        inspection.cleared_at = dt.datetime(2026, 6, 10, 12, tzinfo=dt.UTC)
        inspection.cleared_how = "committee"
        inspection.save()
        assert Need.CONDITIONS not in needs(match)


class TestRobotsAndTeams:
    def test_one_blocked_robot_leaves_the_team_able_to_play(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY1)
        InspectionFactory(robot=robot(match, 1), inspection_date=DAY1, result="fail")
        InspectionFactory(robot=robot(match, 2), inspection_date=DAY1)
        clearance = home(match)
        assert clearance.can_play and not clearance.blocked
        assert [r.number for r in clearance.cant_play] == [1]
        assert "robot 1" in clearance.message and "may not play" in clearance.message
        blocks = {c.side: c for c in match_block(match)}
        assert set(blocks) == {"home", "away"}
        assert not blocks["home"].blocked and blocks["away"].blocked

    def test_both_blocked_blocks_the_team(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY1)
        blocks = match_block(match)
        assert {c.side for c in blocks} == {"home", "away"}
        assert all("cannot play" in c.message for c in blocks)

    def test_robots_above_the_profile_are_ignored_and_unminted_count_as_never(self, stage):
        setup_profile(stage, "daily", robots=1)
        match = make_match(stage, DAY1)
        RobotFactory(team=match.home_team, number=3)
        assert [r.number for r in home(match).robots] == [1]
        team = TeamFactory(league=stage.league)  # no Robot rows at all
        clearance = day_clearances([team], stage.league.inspection_setup, DAY1)[team.pk]
        assert clearance.robots[0].robot_id is None
        assert clearance.robots[0].needs == (Need.INSPECTION_TODAY,)


class TestEdges:
    def test_no_profile_can_play_without_needs(self, stage):
        match = make_match(stage, DAY1)
        clearance = home(match)
        assert (clearance.mode, clearance.can_play, clearance.robots) == (None, True, ())

    def test_pairing_pending_side_and_byes_are_skipped(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY1)
        match.home_team = None
        match.save()
        keys = match_clearances([match])
        assert set(keys) == {(match.pk, "away")}
        bye = MatchFactory(stage=stage, is_bye=True, away_team=None)
        assert match_clearances([bye]) == {}

    def test_unscheduled_match_uses_today(self, stage):
        setup_profile(stage, "daily")
        match = MatchFactory(stage=stage)
        assert home(match).date == dt.datetime.now(zoneinfo.ZoneInfo("Europe/Bratislava")).date()

    @pytest.mark.parametrize("tz", ["Asia/Kolkata", "Pacific/Auckland"])
    def test_a_match_just_after_local_midnight_uses_that_local_day(self, tournament, tz):
        tournament.timezone = tz
        tournament.save()
        stage = StageFactory(league=LeagueFactory(tournament=tournament))
        setup_profile(stage, "daily")
        match = make_match(stage, DAY2, hour=0, minute=30, tz=tz)
        InspectionFactory(robot=robot(match), inspection_date=DAY2)
        InspectionFactory(robot=robot(match, 2), inspection_date=DAY2)
        assert home(match).date == DAY2 and home(match).status == "ok"

    def test_only_scheduled_matches_are_gated(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY1)
        match.status = Match.Status.FORFEITED
        assert match_block(match) == []

    def test_query_count_is_constant_in_the_number_of_matches(self, stage):
        setup_profile(stage, "every_game")

        def count(n):
            matches = [make_match(stage, DAY1, hour=9 + i) for i in range(n)]
            matches = list(
                Match.objects.filter(pk__in=[m.pk for m in matches]).select_related(
                    "home_team", "away_team", "stage__league__tournament"
                )
            )
            with CaptureQueriesContext(connection) as ctx:
                match_clearances(matches)
            return len(ctx)

        assert count(2) == count(8)
