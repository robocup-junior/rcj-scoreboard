"""Inspection corrections without Django admin (#396): rename, surplus robots, past days."""

import datetime as dt
from unittest import mock

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import StaffGrant
from core.tests.factories import TeamFactory, UserFactory
from inspection.models import Inspection, InspectionResult, Robot
from inspection.nav import team_url
from inspection.service import tournament_today
from inspection.tests.factories import (
    InspectionFactory,
    LeagueInspectionFactory,
    PhotoFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def profile(league):
    return LeagueInspectionFactory(league=league, category="infrared", robots_per_team=2)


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


def page(team, number=1, **query):
    return team_url(team.league.tournament.slug, team, number, **query)


def rename_url(team):
    return reverse(
        "inspection:robot_rename",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk},
    )


def league_url(name, league):
    return reverse(name, kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev})


class TestRename:
    def test_inspector_renames_and_it_is_logged(self, inspector_client, team):
        resp = inspector_client.post(rename_url(team), {"robot": 1, "name": "  Striker  "})
        assert resp.status_code == 302
        robot = Robot.objects.get(team=team, number=1)
        assert robot.name == "Striker"
        assert LogEntry.objects.filter(object_pk=str(robot.pk), changes__has_key="name").exists()
        dashboard = inspector_client.get(league_url("soccer:inspection_dashboard", team.league))
        assert "Robot 1 · Striker" in dashboard.content.decode()
        page_html = inspector_client.get(page(team)).content.decode()
        assert "Robot 1 · Striker" in page_html or 'value="Striker"' in page_html

    def test_blank_removes_the_name_and_too_long_is_refused(self, inspector_client, team):
        robot = RobotFactory(team=team, number=1, name="Old")
        inspector_client.post(rename_url(team), {"robot": 1, "name": "x" * 101})
        robot.refresh_from_db()
        assert robot.name == "Old"
        inspector_client.post(rename_url(team), {"robot": 1, "name": ""})
        robot.refresh_from_db()
        assert robot.name == ""


def test_rename_and_surplus_posts_run_under_the_tournament_lock(host_client, team):
    with mock.patch("core.archive_views.lock_tournament") as lock:
        host_client.post(rename_url(team), {"robot": 1, "name": "Striker"})
        host_client.post(league_url("soccer:inspection_surplus_robots", team.league), {})
    assert lock.call_count == 2


class TestSurplusRobots:
    def surplus_url(self, league):
        return league_url("soccer:inspection_surplus_robots", league)

    def test_lists_only_numbers_above_the_profile_and_deletes_with_cascade(self, host_client, team):
        keep = RobotFactory(team=team, number=2)
        extra = RobotFactory(team=team, number=3, name="Spare")
        inspection = InspectionFactory(robot=extra)
        InspectionResult.objects.create(inspection=inspection, criterion_key="x")
        PhotoFactory(robot=extra)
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
            reverse("inspection:setup", kwargs={"slug": team.league.tournament.slug}),
            {"action": "save_robots", f"robots__{team.league.abbrev}": 1},
        )
        assert resp.status_code == 302 and resp["Location"] == self.surplus_url(team.league)

    def test_no_surplus_goes_back_to_the_league(self, host_client, profile, team):
        resp = host_client.post(
            reverse("inspection:setup", kwargs={"slug": team.league.tournament.slug}),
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
        page_html = client.get(page(team, 1, inspection=inspection.pk)).content.decode()
        assert 'name="date"' not in page_html and "Delete" not in page_html
        assert "inspection/delete" not in page_html
        post = client.post(page(team), {"robot": 1, "date": day, "result": "fail", "notes": "x"})
        assert post.status_code == 403
        delete = client.post(page(team).split("?")[0] + "inspection/delete/", {"date": day})
        assert delete.status_code == 404
        inspection.refresh_from_db()
        assert inspection.result == "pass"

    def test_future_and_outside_the_event_are_refused(self, host_client, team, event_days):
        RobotFactory(team=team, number=1)
        for day in (event_days + dt.timedelta(days=1), event_days - dt.timedelta(days=30)):
            resp = host_client.post(
                page(team), {"robot": 1, "date": day.isoformat(), "result": "pass"}
            )
            assert resp.status_code == 403
        assert not Inspection.objects.exists()
