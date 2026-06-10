import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import LeagueInspectionProfile

pytestmark = pytest.mark.django_db


def _host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    return user


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _url(league):
    return reverse(
        "soccer:inspection_profile",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def test_host_can_create_profile(client):
    league = LeagueFactory()
    client.force_login(_host(league.tournament))
    resp = client.post(
        _url(league),
        {"category": LeagueInspectionProfile.Category.VISION, "robots_per_team": 2},
    )
    assert resp.status_code in (302, 303)
    assert LeagueInspectionProfile.objects.filter(league=league).exists()


def test_editor_forbidden(client):
    league = LeagueFactory()
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league))
    assert resp.status_code == 403


def test_anonymous_redirected(client):
    # Tournament must be visible (public) so the visibility check passes and
    # dispatch reaches the authentication step — an anonymous visitor to a
    # private slug gets 404, not a login redirect (see core.mixins).
    league = LeagueFactory(tournament=TournamentFactory(is_public=True))
    resp = client.get(_url(league))
    assert resp.status_code in (301, 302)
    assert "/accounts/login" in resp["Location"]


def test_category_change_blocked_once_inspections_exist(client):
    from core.tests.factories import TeamFactory
    from soccer.tests.factories import InspectionFactory, RobotFactory

    league = LeagueFactory()
    profile = LeagueInspectionProfile.objects.create(
        league=league, category=LeagueInspectionProfile.Category.INFRARED
    )
    robot = RobotFactory(team=TeamFactory(league=league))
    InspectionFactory(robot=robot)

    client.force_login(_host(league.tournament))
    resp = client.post(
        _url(league),
        {"category": LeagueInspectionProfile.Category.VISION, "robots_per_team": 2},
    )
    assert resp.status_code == 200  # re-rendered with the error
    assert b"cannot be changed" in resp.content
    profile.refresh_from_db()
    assert profile.category == LeagueInspectionProfile.Category.INFRARED


def test_category_change_allowed_without_inspections(client):
    league = LeagueFactory()
    profile = LeagueInspectionProfile.objects.create(
        league=league, category=LeagueInspectionProfile.Category.INFRARED
    )
    client.force_login(_host(league.tournament))
    resp = client.post(
        _url(league),
        {"category": LeagueInspectionProfile.Category.VISION, "robots_per_team": 2},
    )
    assert resp.status_code in (302, 303)
    profile.refresh_from_db()
    assert profile.category == LeagueInspectionProfile.Category.VISION


def test_robots_per_team_still_editable_with_inspections(client):
    from core.tests.factories import TeamFactory
    from soccer.tests.factories import InspectionFactory, RobotFactory

    league = LeagueFactory()
    profile = LeagueInspectionProfile.objects.create(
        league=league, category=LeagueInspectionProfile.Category.INFRARED, robots_per_team=2
    )
    robot = RobotFactory(team=TeamFactory(league=league))
    InspectionFactory(robot=robot)

    client.force_login(_host(league.tournament))
    resp = client.post(
        _url(league),
        {"category": LeagueInspectionProfile.Category.INFRARED, "robots_per_team": 3},
    )
    assert resp.status_code in (302, 303)
    profile.refresh_from_db()
    assert profile.robots_per_team == 3
