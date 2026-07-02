import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Module
from soccer.tests.factories import LeagueInspectionProfileFactory, RobotFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _scan_url(league):
    return reverse(
        "soccer:inspection_scan_robot",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def _dashboard_url(league):
    return reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def _robot_url(league, robot):
    return reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": robot.team.pk,
            "number": robot.number,
        },
    )


def _assigned_module_setup(*, robots_per_team=2, robot_number=1):
    profile = LeagueInspectionProfileFactory(robots_per_team=robots_per_team)
    league = profile.league
    team = TeamFactory(league=league)
    robot = RobotFactory(team=team, number=robot_number)
    module = Module.objects.create(
        tournament=league.tournament,
        mac_address="A1:B2:C3:D4:E5:F6",
        robot=robot,
    )
    return league, robot, module


def test_scan_redirects_assigned_module_to_robot_inspection(client):
    league, robot, module = _assigned_module_setup()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": module.mac_address})

    assert resp.status_code in (301, 302)
    assert resp["Location"] == _robot_url(league, robot)


def test_scan_normalizes_lowercase_unseparated_mac(client):
    league, robot, _module = _assigned_module_setup()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": "a1b2c3d4e5f6"})

    assert resp.status_code in (301, 302)
    assert resp["Location"] == _robot_url(league, robot)


def test_scan_invalid_mac_returns_dashboard_message(client):
    league, _robot, _module = _assigned_module_setup()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": "not a mac"}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"Scanned QR code is not a valid module MAC address." in resp.content


def test_scan_unknown_mac_returns_dashboard_message(client):
    league, _robot, _module = _assigned_module_setup()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": "AA:BB:CC:DD:EE:FF"}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"No registered module with MAC AA:BB:CC:DD:EE:FF." in resp.content


def test_scan_unassigned_module_returns_dashboard_message(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    module = Module.objects.create(tournament=league.tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": module.mac_address}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"Module A1:B2:C3:D4:E5:F6 is registered but not assigned to a robot." in resp.content


def test_scan_module_from_other_league_returns_dashboard_message(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    other_league = LeagueFactory(tournament=league.tournament, abbrev="OTHER")
    LeagueInspectionProfileFactory(league=other_league)
    other_team = TeamFactory(league=other_league, name="Other Team")
    other_robot = RobotFactory(team=other_team, number=1)
    module = Module.objects.create(
        tournament=league.tournament,
        mac_address="A1:B2:C3:D4:E5:F6",
        robot=other_robot,
    )
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": module.mac_address}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"Module A1:B2:C3:D4:E5:F6 belongs to OTHER/Other Team, not this league." in resp.content


def test_scan_surplus_robot_returns_dashboard_message(client):
    league, _robot, module = _assigned_module_setup(robots_per_team=1, robot_number=2)
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": module.mac_address}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert (
        b"Module A1:B2:C3:D4:E5:F6 belongs to a robot outside this league&#x27;s inspection profile."
        in resp.content
    )


def test_scan_without_profile_returns_dashboard_message(client):
    league = LeagueFactory()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": "A1:B2:C3:D4:E5:F6"}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"League is not inspectable." in resp.content
