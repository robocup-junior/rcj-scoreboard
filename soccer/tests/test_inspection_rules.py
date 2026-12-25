"""The inspection resolver (#403): who may play, per mode, per robot and per team."""

import datetime as dt
import zoneinfo

import pytest

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from inspection.models import Inspection
from inspection.rules import Need, day_clearances
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory
from soccer.inspection_gate import KIND
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.facets import Scenario
from tests.helpers import change

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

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
    change(
        match,
        scheduled_start=dt.datetime.combine(
            day, dt.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tz)
        ),
    )
    for team in (match.home_team, match.away_team):
        for number in (1, 2):
            RobotFactory(team=team, number=number)
    return match


def robot(match, number=1, side="home"):
    return getattr(match, f"{side}_team").robots.get(number=number)


def home(match):
    return KIND.clearances([match])[(match.pk, "home")]


def needs(match, number=1):
    return home(match).robots[number - 1].needs


class TestOnce(Scenario, shared=("stage",)):
    def facet_nothing_recorded_needs_an_inspection(self, stage):
        setup_profile(stage, "once")
        assert needs(make_match(stage, DAY1)) == (Need.INSPECTION,)

    def facet_day_one_pass_covers_day_two(self, stage):
        setup_profile(stage, "once")
        match = make_match(stage, DAY2)
        InspectionFactory(robot=robot(match), inspection_date=DAY1)
        assert needs(match) == ()

    def facet_fail_then_a_later_pass(self, stage):
        setup_profile(stage, "once")
        match = make_match(stage, DAY2)
        InspectionFactory(robot=robot(match), inspection_date=DAY1, result="fail")
        assert needs(match) == (Need.FAILED,)
        InspectionFactory(robot=robot(match), inspection_date=DAY2)
        assert needs(match) == ()


class TestDaily(Scenario, shared=("stage",)):
    def facet_day_one_pass_does_not_cover_day_two(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY2)
        InspectionFactory(robot=robot(match), inspection_date=DAY1)
        assert needs(match) == (Need.INSPECTION_TODAY,)
        assert home(match).robots[0].status == "missing"

    def facet_day_one_conditional_still_blocks_day_two(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY2)
        inspection = InspectionFactory(robot=robot(match), inspection_date=DAY1, result=COND)
        condition = inspection.conditions.create(text="Tape")
        assert needs(match) == (Need.CONDITIONS,)
        assert home(match).robots[0].open_conditions == (condition,)
        InspectionFactory(robot=robot(match), inspection_date=DAY2)  # a day 2 pass replaces it
        assert needs(match) == ()


class TestEveryGame(Scenario, shared=("stage",)):
    def facet_a_full_inspection_for_match_a_covers_a_only(self, stage):
        setup_profile(stage, "every_game")
        a = make_match(stage, DAY1, hour=9)
        b = make_match(stage, DAY1, hour=11)
        change(b, home_team=a.home_team)
        InspectionFactory(robot=robot(a), inspection_date=DAY1, occasion=KIND.key(a))
        assert needs(a) == () and home(a).robots[0].pregame_inspected is True
        assert needs(b) == (Need.PREGAME_INSPECTION,)

    def facet_a_conditional_registered_ahead_for_a_later_game_does_not_block_an_earlier_one(
        self, stage
    ):
        setup_profile(stage, "every_game")
        a = make_match(stage, DAY1, hour=9)
        b = make_match(stage, DAY1, hour=11)
        change(b, home_team=a.home_team)
        InspectionFactory(robot=robot(a), inspection_date=DAY1, occasion=KIND.key(a))
        InspectionFactory(robot=robot(a), inspection_date=DAY1, occasion=KIND.key(b), result=COND)
        assert needs(a) == ()
        assert needs(b) == (Need.CONDITIONS,)

    def facet_deleting_matches_takes_their_pregame_inspections_with_them(self, stage):
        setup_profile(stage, "every_game")
        a = make_match(stage, DAY1, hour=9)
        b = make_match(stage, DAY1, hour=11)
        change(b, home_team=a.home_team)
        for match in (a, b):
            InspectionFactory(robot=robot(a), inspection_date=DAY1, occasion=KIND.key(match))
        type(stage).objects.filter(
            pk=stage.pk
        ).delete()  # two games of one robot on one day must not collide as plain records
        assert not Inspection.objects.exists()

    def facet_a_plain_daily_inspection_never_counts(self, stage):
        setup_profile(stage, "every_game")
        match = make_match(stage, DAY1)
        InspectionFactory(robot=robot(match), inspection_date=DAY1)
        assert needs(match) == (Need.PREGAME_INSPECTION,)

    def facet_a_fail_for_the_match(self, stage):
        setup_profile(stage, "every_game")
        match = make_match(stage, DAY1)
        InspectionFactory(
            robot=robot(match),
            inspection_date=DAY1,
            occasion=KIND.key(match),
            result="fail",
        )
        assert needs(match) == (Need.FAILED,)

    def facet_day_view_has_no_match(self, stage):
        profile = setup_profile(stage, "every_game")
        match = make_match(stage, DAY1)
        clearance = day_clearances([match.home_team], profile, DAY1)[match.home_team.pk]
        assert clearance.status == "pregame"


class TestCarryOver:
    def test_cleared_conditional_stops_blocking(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY2)
        inspection = InspectionFactory(robot=robot(match), inspection_date=DAY1, result=COND)
        assert Need.CONDITIONS in needs(match)
        change(
            inspection,
            cleared_at=dt.datetime(2026, 6, 10, 12, tzinfo=dt.UTC),
            cleared_how="committee",
        )
        assert Need.CONDITIONS not in needs(match)


class TestRobotsAndTeams(Scenario, shared=("stage",)):
    def facet_one_blocked_robot_leaves_the_team_able_to_play(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY1)
        InspectionFactory(robot=robot(match, 1), inspection_date=DAY1, result="fail")
        InspectionFactory(robot=robot(match, 2), inspection_date=DAY1)
        clearance = home(match)
        assert clearance.can_play and not clearance.blocked
        assert [r.number for r in clearance.cant_play] == [1]
        assert clearance.robots[0].needs == (Need.FAILED,)
        assert "robot 1" in clearance.message and "may not play" in clearance.message
        blocks = {c.side: c for c in KIND.block(match)}
        assert set(blocks) == {"home", "away"}
        assert not blocks["home"].blocked and blocks["away"].blocked
        assert "cannot play" in blocks["away"].message

    def facet_robots_above_the_profile_are_ignored_and_unminted_count_as_never(self, stage):
        setup_profile(stage, "daily", robots=1)
        match = make_match(stage, DAY1)
        RobotFactory(team=match.home_team, number=3)
        assert [r.number for r in home(match).robots] == [1]
        team = TeamFactory(league=stage.league)  # no Robot rows at all
        clearance = day_clearances([team], stage.league.inspection_setup, DAY1)[team.pk]
        assert clearance.robots[0].robot_id is None
        assert clearance.robots[0].needs == (Need.INSPECTION_TODAY,)


class TestEdges(Scenario):
    def facet_no_profile_can_play_without_needs(self, stage):
        match = make_match(stage, DAY1)
        clearance = home(match)
        assert (clearance.mode, clearance.can_play, clearance.robots) == (None, True, ())

    def facet_pairing_pending_side_and_byes_are_skipped(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY1)
        change(match, home_team=None)
        keys = KIND.clearances([match])
        assert set(keys) == {(match.pk, "away")}
        bye = MatchFactory(stage=stage, is_bye=True, away_team=None)
        assert KIND.clearances([bye]) == {}

    def facet_unscheduled_match_uses_today(self, stage):
        setup_profile(stage, "daily")
        match = MatchFactory(stage=stage)
        assert home(match).date == dt.datetime.now(zoneinfo.ZoneInfo("Europe/Bratislava")).date()

    def facet_a_match_just_after_local_midnight_uses_that_local_day(self, tournament):
        tz = "Asia/Kolkata"
        change(tournament, timezone=tz)
        stage = StageFactory(league=LeagueFactory(tournament=tournament))
        setup_profile(stage, "daily")
        match = make_match(stage, DAY2, hour=0, minute=30, tz=tz)
        InspectionFactory(robot=robot(match), inspection_date=DAY2)
        InspectionFactory(robot=robot(match, 2), inspection_date=DAY2)
        assert home(match).date == DAY2 and home(match).status == "ok"

    def facet_only_scheduled_matches_are_gated(self, stage):
        setup_profile(stage, "daily")
        match = make_match(stage, DAY1)
        match.status = Match.Status.FORFEITED
        assert KIND.block(match) == []
