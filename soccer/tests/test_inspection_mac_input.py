"""The live MAC-formatting script is wired into the MAC-entry pages (issue #66)."""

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


def test_robot_inspection_page_loads_formatter(client):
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
    assert "js/mac_input.js" in html


def test_module_registry_page_loads_formatter(client):
    tournament = TournamentFactory()
    client.force_login(_editor(tournament))
    url = reverse("soccer:inspection_modules", kwargs={"slug": tournament.slug})
    html = client.get(url).content.decode()
    assert "js/mac_input.js" in html


def test_module_edit_page_loads_formatter(client):
    # The edit page deliberately has no QR scanner, but live formatting is a
    # plain progressive enhancement and should still run on the MAC field.
    tournament = TournamentFactory()
    module = Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(tournament))
    url = reverse(
        "soccer:inspection_module_edit",
        kwargs={"slug": tournament.slug, "pk": module.pk},
    )
    html = client.get(url).content.decode()
    assert "js/mac_input.js" in html
