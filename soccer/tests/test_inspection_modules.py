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


def test_editor_creates_and_assigns_module(client):
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    tournament = profile.league.tournament
    team = TeamFactory(league=profile.league)
    robot = RobotFactory(team=team, number=1)
    client.force_login(_editor(tournament))
    resp = client.post(
        _url(tournament),
        {
            "mac_address": "a1b2c3d4e5f6",
            "label": "comm-1",
            "module_type": "comm",
            "robot": robot.pk,
        },
    )
    assert resp.status_code in (302, 303)
    module = Module.objects.get(tournament=tournament)
    assert module.mac_address == "A1:B2:C3:D4:E5:F6"
    assert module.robot == robot


def test_duplicate_mac_rejected_same_tournament(client):
    tournament = TournamentFactory()
    Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(tournament))
    resp = client.post(
        _url(tournament),
        {"mac_address": "a1-b2-c3-d4-e5-f6", "label": "", "module_type": "comm"},
    )
    # Re-render with an error (200, not a redirect), no new row.
    assert resp.status_code == 200
    # The duplicate must surface as a form error, not be silently swallowed.
    assert b"already registered" in resp.content
    assert Module.objects.filter(tournament=tournament).count() == 1


def test_anonymous_redirected(client):
    # Visibility runs before auth and TournamentFactory defaults is_public=False,
    # so an anonymous hit on a private tournament 404s. Make it public so the
    # auth layer issues the login redirect we are asserting here.
    tournament = TournamentFactory(is_public=True)
    resp = client.get(_url(tournament))
    assert resp.status_code in (301, 302)


def test_module_rejects_robot_from_other_tournament():
    from django.core.exceptions import ValidationError as DjangoValidationError

    from soccer.tests.factories import LeagueInspectionProfileFactory, RobotFactory

    profile = LeagueInspectionProfileFactory()
    foreign_robot = RobotFactory()  # team in a different tournament
    with pytest.raises(DjangoValidationError) as exc:
        Module.objects.create(
            tournament=profile.league.tournament,
            mac_address="AA:BB:CC:DD:EE:FF",
            robot=foreign_robot,
        )
    assert "robot" in exc.value.message_dict


def test_module_accepts_robot_from_same_tournament():
    from soccer.tests.factories import LeagueInspectionProfileFactory, RobotFactory

    profile = LeagueInspectionProfileFactory()
    team = TeamFactory(league=profile.league)
    robot = RobotFactory(team=team)
    module = Module.objects.create(
        tournament=profile.league.tournament,
        mac_address="AA:BB:CC:DD:EE:FF",
        robot=robot,
    )
    assert module.pk is not None
