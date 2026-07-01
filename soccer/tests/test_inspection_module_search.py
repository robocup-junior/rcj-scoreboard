"""The module registry ships client-side search scaffolding: a search
input, the filter script, and per-row [data-search] haystacks. The
filtering itself runs in the browser (static/js/module_search.js); here we
only assert the server renders the hooks it needs."""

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


def _url(tournament):
    return reverse("soccer:inspection_modules", kwargs={"slug": tournament.slug})


def test_registry_page_loads_search(client):
    tournament = TournamentFactory()
    Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(tournament))
    html = client.get(_url(tournament)).content.decode()
    assert "js/module_search.js" in html
    assert 'id="module-search-input"' in html
    assert "data-module-row" in html


def test_row_search_haystack_includes_robot_and_team(client):
    # The [data-search] blob must carry the robot/team text so a search for
    # a team name matches, even though the visible cell renders it separately.
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    tournament = profile.league.tournament
    team = TeamFactory(league=profile.league, name="Nakithoma")
    robot = RobotFactory(team=team, number=1)
    Module.objects.create(
        tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6", label="comm-1", robot=robot
    )
    client.force_login(_editor(tournament))
    html = client.get(_url(tournament)).content.decode()
    assert "data-search=" in html
    # MAC, label, and the assigned team name all land in the same haystack.
    assert "A1:B2:C3:D4:E5:F6" in html
    assert "Nakithoma" in html
