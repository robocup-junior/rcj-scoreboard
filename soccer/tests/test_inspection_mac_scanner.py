"""The MAC QR scanner is wired into the right pages only (issue #67)."""

import pytest
from django.urls import reverse

from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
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


def _robot_setup():
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    team = TeamFactory(league=profile.league)
    robot = RobotFactory(team=team, number=1)
    return profile.league, robot


def test_robot_inspection_page_loads_scanner(client):
    league, robot = _robot_setup()
    client.force_login(_editor(league.tournament))
    url = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": robot.team.pk,
            "number": robot.number,
        },
    )
    html = client.get(url).content.decode()
    assert "js/jsqr.min.js" in html
    assert "js/mac_scanner.js" in html
    assert "data-mac-scan" in html


def test_module_registry_page_loads_scanner(client):
    tournament = TournamentFactory()
    client.force_login(_editor(tournament))
    url = reverse("soccer:inspection_modules", kwargs={"slug": tournament.slug})
    html = client.get(url).content.decode()
    assert "js/jsqr.min.js" in html
    assert "js/mac_scanner.js" in html
    assert "data-mac-scan" in html


def test_inspection_dashboard_loads_scan_forward_form(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    client.force_login(_editor(league.tournament))
    url = reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )

    html = client.get(url).content.decode()
    scan_url = reverse(
        "soccer:inspection_scan_robot",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert scan_url in html
    assert "js/jsqr.min.js" in html
    assert "js/mac_scanner.js" in html
    assert "data-mac-scan-submit" in html
    assert 'name="mac_address"' in html


def test_module_edit_page_has_no_scanner(client):
    # Scope guard: the edit page (rare typo-fix path) must not load the
    # scanner, even though ModuleForm's widget carries the inert attribute.
    tournament = TournamentFactory()
    module = Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(tournament))
    url = reverse(
        "soccer:inspection_module_edit",
        kwargs={"slug": tournament.slug, "pk": module.pk},
    )
    html = client.get(url).content.decode()
    assert "mac_scanner.js" not in html
    assert "jsqr.min.js" not in html
