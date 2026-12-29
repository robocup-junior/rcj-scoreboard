"""Pre-game inspections (#403): a full inspection recorded for one match, never by default."""

import datetime as dt

import pytest
from django.urls import reverse

from core.models import tournament_tz
from core.tests.factories import TeamFactory
from inspection.models import Inspection, InspectionPoint
from inspection.service import tournament_today
from inspection.tests.factories import (
    FULL_PASS,
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
    robot_url,
)
from soccer.inspection_gate import KIND, pregame_matches_today
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes
from tests.facets import facet

pytestmark = pytest.mark.django_db


@pytest.fixture
def profile(league):
    return LeagueInspectionFactory(
        league=league, category="infrared", robots_per_team=1, mode="every_game"
    )


@pytest.fixture
def team(league, profile):
    team = TeamFactory(league=league)
    RobotFactory(team=team, number=1)
    return team


def two_matches(stage, team):
    now = dt.datetime.now(dt.UTC)
    first = MatchFactory(stage=stage, home_team=team, scheduled_start=now + dt.timedelta(hours=1))
    second = MatchFactory(stage=stage, home_team=team, scheduled_start=now + dt.timedelta(hours=3))
    return first, second


def add_daily_point(league):
    """A second, every-day point: a plain inspection (one without a match) is recorded at it."""
    before_each = InspectionPoint.objects.get(league=league, moment="before_each")
    InspectionPoint.objects.create(
        league=league, name="Each morning", moment="daily", checklist=before_each.checklist
    )


def today_matches(stage, team):
    """Two matches on the tournament's local today (the page lists today's occasions only)."""
    tournament = stage.league.tournament
    day = tournament_today(tournament)
    tz = tournament_tz(tournament)
    first, second = (
        MatchFactory(
            stage=stage,
            home_team=team,
            scheduled_start=dt.datetime.combine(day, dt.time(hour), tzinfo=tz),
        )
        for hour in (10, 15)
    )
    return first, second


def form_url(team, match, **query):
    return robot_url(team, new=1, occasion=KIND.key(match), **query)


def facet_activity_tags_put_a_pregame_inspection_in_gameplay_with_its_match(stage, team):
    from auditlog.models import LogEntry

    first, _ = two_matches(stage, team)
    inspection = InspectionFactory(robot=team.robots.get(), occasion=KIND.key(first))
    entry = LogEntry.objects.filter(object_pk=str(inspection.pk)).first()
    assert entry.additional_data["category"] == "gameplay"
    assert entry.additional_data["involves"]["match_id"] == first.pk


def match_needs(match):
    match = Match.objects.select_related("stage__league__tournament", "home_team", "away_team").get(
        pk=match.pk
    )
    clearance = KIND.clearances([match])[(match.pk, "home")]
    return [str(need) for need in clearance.robots[0].needs]


class TestHistoryAndCorrections:
    """The robot's history lists the inspections with their match; a played match's record is
    final."""

    def play(self, match):
        with unlogged_writes("test data: a played match"):
            Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)

    def facet_a_plain_save_is_the_daily_points_record(self, inspector_client, stage, team):
        first, _ = two_matches(stage, team)
        add_daily_point(stage.league)
        resp = inspector_client.post(robot_url(team), FULL_PASS, follow=True)
        page = resp.content.decode()
        assert "Checklist saved for the robot (Pass)." in page
        assert "does not count" not in page and "Extra inspection" not in page
        assert resp.context["entry"]["inspection"] == Inspection.objects.get()
        assert "pregame_inspection" in match_needs(first)  # the plain record is the daily point's

    def facet_the_history_lists_pregame_inspections_with_their_match(
        self, inspector_client, stage, team
    ):
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        yesterday = tournament_today(stage.league.tournament) - dt.timedelta(days=1)
        for match in (first, second):
            InspectionFactory(robot=robot, occasion=KIND.key(match), inspection_date=yesterday)
        InspectionFactory(robot=robot, inspection_date=yesterday)
        page = inspector_client.get(robot_url(team)).content.decode()
        assert f"Before match {first.label}" in page and f"Before match {second.label}" in page
        assert page.count("data-inspection=") == 3

    # clause: IN-04.ro-2
    # clause: IN-04.ro-3
    def facet_nobody_edits_a_played_pregame_inspection(
        self, host_client, inspector_client, stage, team
    ):
        first, _ = two_matches(stage, team)
        inspection = InspectionFactory(robot=team.robots.get(), occasion=KIND.key(first))
        self.play(first)
        for client in (host_client, inspector_client):
            resp = client.post(
                robot_url(team),
                {**FULL_PASS, "occasion": KIND.key(first), "result": "fail"},
            )
            assert resp.status_code == 400  # a played match cannot be inspected again
        inspection.refresh_from_db()
        assert inspection.result == "pass"

    def facet_new_inspection_for_a_played_match_opens_no_form_without_the_match(
        self, inspector_client, stage, team
    ):
        # "New inspection" on a match record whose match was played since: the page must not
        # open the form, where saving would replace the extra inspection.
        first, second = two_matches(stage, team)
        robot = team.robots.get()
        today = tournament_today(stage.league.tournament)
        record = InspectionFactory(robot=robot, occasion=KIND.key(first), inspection_date=today)
        extra = InspectionFactory(robot=robot, inspection_date=today, notes="the extra one")
        self.play(first)
        self.play(second)
        # A record exists: it is shown, with the reason.
        resp = inspector_client.get(form_url(team, first))
        page = resp.content.decode()
        assert resp.status_code == 200
        assert 'id="insp-form"' not in page and 'name="result"' not in page
        assert resp.context["entry"]["inspection"] == record
        assert f"Match {first.code} is not an upcoming match." in page
        # No record: the overview with the reason.
        resp = inspector_client.get(form_url(team, second))
        page = resp.content.decode()
        assert resp.status_code == 200
        assert 'id="insp-form"' not in page and 'name="result"' not in page
        assert f"Match {second.code} is not an upcoming match." in page
        extra.refresh_from_db()
        assert extra.notes == "the extra one"

    def facet_after_the_committee_clears_a_conditional_the_panel_offers_inspect_now(
        self, host_client, stage, team
    ):
        first, second = two_matches(stage, team)
        host_client.post(
            robot_url(team),
            {
                **FULL_PASS,
                "occasion": KIND.key(first),
                "result": "conditional",
                "conditions": "Tape it",
            },
        )
        clear = reverse(
            "inspection:robot_clear",
            kwargs={"slug": stage.league.tournament.slug, "team_pk": team.pk},
        )
        host_client.post(clear, {"robot": 1, "clear_note": "checked"})
        # Clearing does not count as the second game's pre-game inspection.
        assert match_needs(second) == ["pregame_inspection"]
        page = host_client.get(
            reverse(
                "soccer:match_edit",
                kwargs={"slug": stage.league.tournament.slug, "number": second.number},
            )
        ).content.decode()
        assert "Inspect robot 1 now" in page

    @pytest.mark.django_db
    def test_scenarios(self, request, stage, team):
        """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
        with facet(request, stage, team) as get:  # a_plain_save_is_the_daily_points_record
            self.facet_a_plain_save_is_the_daily_points_record(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # the_history_lists_pregame_inspections_with_their_match
            self.facet_the_history_lists_pregame_inspections_with_their_match(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(request, stage, team) as get:  # nobody_edits_a_played_pregame_inspection
            self.facet_nobody_edits_a_played_pregame_inspection(
                host_client=get("host_client"),
                inspector_client=get("inspector_client"),
                stage=stage,
                team=team,
            )
        with facet(
            request, stage, team
        ) as get:  # new_inspection_for_a_played_match_opens_no_form_without_the_match
            self.facet_new_inspection_for_a_played_match_opens_no_form_without_the_match(
                inspector_client=get("inspector_client"), stage=stage, team=team
            )
        with facet(
            request, stage, team
        ) as get:  # after_the_committee_clears_a_conditional_the_panel_offers_inspect_now
            self.facet_after_the_committee_clears_a_conditional_the_panel_offers_inspect_now(
                host_client=get("host_client"), stage=stage, team=team
            )


def facet_the_pregame_count_needs_every_fielded_robot_inspected(profile, league, stage, team):
    # Two robots fielded; one of the home robots is inspected for the match, the other is not.
    profile.robots_per_team = 2
    profile.save()
    RobotFactory(team=team, number=2)
    rival = TeamFactory(league=league)
    RobotFactory(team=rival, number=1)
    RobotFactory(team=rival, number=2)
    kickoff = dt.datetime(2026, 6, 10, 12, tzinfo=dt.UTC)
    match = MatchFactory(stage=stage, home_team=team, away_team=rival, scheduled_start=kickoff)
    day = dt.date(2026, 6, 10)
    InspectionFactory(
        robot=rival.robots.get(number=1), occasion=KIND.key(match), inspection_date=day
    )
    InspectionFactory(
        robot=rival.robots.get(number=2), occasion=KIND.key(match), inspection_date=day
    )
    InspectionFactory(
        robot=team.robots.get(number=1), occasion=KIND.key(match), inspection_date=day
    )
    assert pregame_matches_today(league, today=day) == 1  # robot 2 of the home team is not yet
    InspectionFactory(
        robot=team.robots.get(number=2), occasion=KIND.key(match), inspection_date=day
    )
    assert pregame_matches_today(league, today=day) == 0


@pytest.mark.django_db
def test_scenarios(request, stage, league, team):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(
        request, stage, league, team
    ) as get:  # activity_tags_put_a_pregame_inspection_in_gameplay_with_its_match
        facet_activity_tags_put_a_pregame_inspection_in_gameplay_with_its_match(
            stage=stage, team=team
        )
    with facet(
        request, stage, league, team
    ) as get:  # the_pregame_count_needs_every_fielded_robot_inspected
        facet_the_pregame_count_needs_every_fielded_robot_inspected(
            profile=get("profile"), league=league, stage=stage, team=team
        )
