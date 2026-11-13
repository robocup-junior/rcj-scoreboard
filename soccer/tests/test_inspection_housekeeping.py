"""Inspection corrections without Django admin (#396): rename, surplus robots, past days."""

import datetime as dt
from unittest import mock

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import TeamFactory, UserFactory
from soccer.inspection import tournament_today
from soccer.models import Inspection, InspectionMeasurement, Robot
from soccer.tests.factories import (
    InspectionFactory,
    LeagueInspectionProfileFactory,
    RobotFactory,
    RobotPhotoFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def profile(league):
    return LeagueInspectionProfileFactory(league=league, category="infrared", robots_per_team=2)


@pytest.fixture
def team(league, profile):
    return TeamFactory(league=league)


@pytest.fixture
def inspector_client(client, tournament):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.inspector")
    client.force_login(user)
    return client


@pytest.fixture
def event_days(tournament):
    """The event spans yesterday..tomorrow, so yesterday is a past event day."""
    today = tournament_today(tournament)
    tournament.start_date = today - dt.timedelta(days=2)
    tournament.end_date = today + dt.timedelta(days=1)
    tournament.save()
    return today


def url(name, team, number=1, **kw):
    league = team.league
    return reverse(
        name,
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": number,
            **kw,
        },
    )


def league_url(name, league):
    return reverse(name, kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev})


class TestRename:
    def test_inspector_renames_and_it_is_logged(self, inspector_client, team):
        resp = inspector_client.post(url("soccer:robot_rename", team), {"name": "  Striker  "})
        assert resp.status_code == 302
        robot = Robot.objects.get(team=team, number=1)
        assert robot.name == "Striker"
        assert LogEntry.objects.filter(object_pk=str(robot.pk), changes__has_key="name").exists()
        dashboard = inspector_client.get(league_url("soccer:inspection_dashboard", team.league))
        assert "Robot 1 · Striker" in dashboard.content.decode()
        page = inspector_client.get(url("soccer:robot_inspection", team)).content.decode()
        assert "Robot 1 · Striker" in page

    def test_blank_removes_the_name_and_too_long_is_refused(self, inspector_client, team):
        robot = RobotFactory(team=team, number=1, name="Old")
        inspector_client.post(url("soccer:robot_rename", team), {"name": "x" * 101})
        robot.refresh_from_db()
        assert robot.name == "Old"
        inspector_client.post(url("soccer:robot_rename", team), {"name": ""})
        robot.refresh_from_db()
        assert robot.name == ""


def test_rename_and_surplus_posts_run_under_the_tournament_lock(host_client, team):
    with mock.patch("core.archive_views.lock_tournament") as lock:
        host_client.post(url("soccer:robot_rename", team), {"name": "Striker"})
        host_client.post(league_url("soccer:inspection_surplus_robots", team.league), {})
    assert lock.call_count == 2


class TestSurplusRobots:
    def surplus_url(self, league):
        return league_url("soccer:inspection_surplus_robots", league)

    def test_lists_only_numbers_above_the_profile_and_deletes_with_cascade(self, host_client, team):
        keep = RobotFactory(team=team, number=2)
        extra = RobotFactory(team=team, number=3, name="Spare")
        inspection = InspectionFactory(robot=extra)
        InspectionMeasurement.objects.create(inspection=inspection, criterion_key="x")
        RobotPhotoFactory(robot=extra)
        page = host_client.get(self.surplus_url(team.league)).content.decode()
        assert "Spare" in page and f'value="{keep.pk}"' not in page
        host_client.post(self.surplus_url(team.league), {"robot": [extra.pk, keep.pk]})
        assert not Robot.objects.filter(pk=extra.pk).exists()
        assert Robot.objects.filter(pk=keep.pk).exists()  # within the profile: untouched
        assert not Inspection.objects.filter(pk=inspection.pk).exists()
        assert LogEntry.objects.filter(
            object_pk=str(inspection.pk), action=LogEntry.Action.DELETE
        ).exists()

    def test_needs_league_configure(self, inspector_client, team):
        assert inspector_client.get(self.surplus_url(team.league)).status_code == 403

    def test_a_non_ascii_digit_is_ignored_not_a_500(self, host_client, profile, team):
        resp = host_client.post(self.surplus_url(team.league), {"robot": ["\u00b2"]})
        assert resp.status_code == 302

    def test_lowering_the_profile_redirects_to_the_surplus_page(self, host_client, profile, team):
        RobotFactory(team=team, number=2)
        resp = host_client.post(
            reverse("tournament:setup_inspection", kwargs={"slug": team.league.tournament.slug}),
            {"action": "save_robots", f"robots__{team.league.abbrev}": 1},
        )
        assert resp.status_code == 302 and resp["Location"] == self.surplus_url(team.league)

    def test_no_surplus_goes_back_to_the_league(self, host_client, profile, team):
        resp = host_client.post(
            reverse("tournament:setup_inspection", kwargs={"slug": team.league.tournament.slug}),
            {"action": "save_robots", f"robots__{team.league.abbrev}": 3},
        )
        assert resp["Location"] != self.surplus_url(team.league)


class TestPastDays:
    PASS_BODY = {"result": "pass"}

    def make_past(self, team, today):
        robot = RobotFactory(team=team, number=1)
        return InspectionFactory(robot=robot, inspection_date=today - dt.timedelta(days=1))

    # clause: IN-04.ro-1
    # clause: IN-04.ro-2
    # clause: IN-04.ro-3
    @pytest.mark.parametrize("client_name", ["inspector_client", "host_client"])
    def test_a_past_day_is_read_only_for_everyone_and_cannot_be_posted_or_deleted(
        self, client_name, request, team, event_days
    ):
        client = request.getfixturevalue(client_name)
        inspection = self.make_past(team, event_days)
        day = inspection.inspection_date.isoformat()
        page = client.get(url("soccer:robot_inspection", team) + f"?date={day}").content.decode()
        assert "read-only history" in page
        assert 'name="date"' not in page and "Delete" not in page
        post = client.post(
            url("soccer:robot_inspection", team), {"date": day, "result": "fail", "notes": "x"}
        )
        assert post.status_code == 403
        delete = client.post(
            url("soccer:robot_inspection", team) + "inspection/delete/", {"date": day}
        )
        assert delete.status_code == 404
        inspection.refresh_from_db()
        assert inspection.result == "pass"

    def test_future_and_outside_the_event_are_refused(self, host_client, team, event_days):
        RobotFactory(team=team, number=1)
        for day in (event_days + dt.timedelta(days=1), event_days - dt.timedelta(days=30)):
            resp = host_client.post(
                url("soccer:robot_inspection", team), {"date": day.isoformat(), "result": "pass"}
            )
            assert resp.status_code == 403
        assert not Inspection.objects.exists()
