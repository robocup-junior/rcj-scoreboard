import datetime

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.inspection import tournament_today
from soccer.models import Inspection
from soccer.tests.factories import InspectionFactory, LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _url(league):
    return reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def test_dashboard_lists_teams_and_creates_robots(client):
    profile = LeagueInspectionProfileFactory(robots_per_team=2)
    league = profile.league
    team = TeamFactory(league=league)
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league))
    assert resp.status_code == 200
    assert team.name.encode() in resp.content
    # Visiting the dashboard ensures robots exist for the team.
    assert team.robots.count() == 2


def test_dashboard_view_past_date_shows_status(client):
    # A robot that PASSED on a specific past date should read "ok" when the
    # dashboard is viewed with ?date=<that date>, even though today is empty.
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    league = profile.league
    team = TeamFactory(league=league)
    client.force_login(_editor(league.tournament))

    today = tournament_today(league.tournament)
    past = today - datetime.timedelta(days=2)

    # Visit once so ensure_robots creates robot #1, then record a PASS in past.
    client.get(_url(league))
    robot = team.robots.get(number=1)
    InspectionFactory(robot=robot, inspection_date=past, result=Inspection.Result.PASS)

    resp = client.get(_url(league), {"date": past.isoformat()})
    assert resp.status_code == 200
    assert b"pill ok" in resp.content
    assert b"Read-only history" in resp.content


def test_dashboard_invalid_date_falls_back_to_today(client):
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    league = profile.league
    TeamFactory(league=league)
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league), {"date": "junk"})
    assert resp.status_code == 200
    # Falls back to today: no read-only history note.
    assert b"Read-only history" not in resp.content


def test_dashboard_anonymous_redirected(client):
    # Visibility runs before auth (core/mixins.py): an anonymous request to a
    # PRIVATE tournament returns 404, not a login redirect. To exercise the
    # login-redirect path the plan intends, the tournament must be public.
    league = LeagueFactory(tournament=TournamentFactory(is_public=True))
    LeagueInspectionProfileFactory(league=league)
    resp = client.get(_url(league))
    assert resp.status_code in (301, 302)
    assert "/accounts/login" in resp["Location"]


def test_dashboard_past_date_links_to_readonly_record(client):
    # Past days link to the read-only record for THAT day (carrying ?date=),
    # never the bare today-only editing form.
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    league = profile.league
    team = TeamFactory(league=league)
    client.force_login(_editor(league.tournament))
    client.get(_url(league))  # creates robot #1

    today = tournament_today(league.tournament)
    past = today - datetime.timedelta(days=1)
    resp = client.get(_url(league), {"date": past.isoformat()})
    robot_url = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
        },
    )
    dated = f"{robot_url}?date={past.isoformat()}".encode()
    assert dated in resp.content
    # Today's view links to the bare editable form (no ?date=).
    resp_today = client.get(_url(league))
    assert f'"{robot_url}"'.encode() in resp_today.content


def test_dashboard_future_date_is_read_only_upcoming(client):
    # A future date is viewable read-only as "upcoming" (everything
    # Pending), not silently snapped back to today, and carries no
    # recording links.
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    league = profile.league
    team = TeamFactory(league=league)
    client.force_login(_editor(league.tournament))
    client.get(_url(league))  # create robot #1
    today = tournament_today(league.tournament)
    future = today + datetime.timedelta(days=3)
    resp = client.get(_url(league), {"date": future.isoformat()})
    assert resp.status_code == 200
    assert b"Upcoming" in resp.content
    assert future.isoformat().encode() in resp.content
    robot_url = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
        },
    )
    assert robot_url.encode() not in resp.content  # read-only, no edit links
