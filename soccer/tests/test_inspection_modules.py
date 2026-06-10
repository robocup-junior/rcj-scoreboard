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


def test_editor_registers_unassigned_module(client):
    # The registry records identities only; assignment happens on the
    # robot inspection page where the robot is given by the URL.
    tournament = TournamentFactory()
    client.force_login(_editor(tournament))
    resp = client.post(
        _url(tournament),
        {"mac_address": "a1b2c3d4e5f6", "label": "comm-1", "module_type": "comm"},
    )
    assert resp.status_code in (302, 303)
    module = Module.objects.get(tournament=tournament)
    assert module.mac_address == "A1:B2:C3:D4:E5:F6"
    assert module.robot is None


def _robot_modules_setup():
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    team = TeamFactory(league=profile.league)
    robot = RobotFactory(team=team, number=1)
    return profile.league, robot


def _robot_kwargs(league, robot):
    return {
        "slug": league.tournament.slug,
        "abbrev": league.abbrev,
        "team_pk": robot.team.pk,
        "number": robot.number,
    }


def test_register_module_for_robot(client):
    league, robot = _robot_modules_setup()
    client.force_login(_editor(league.tournament))
    url = reverse("soccer:robot_module_register", kwargs=_robot_kwargs(league, robot))
    resp = client.post(url, {"mac_address": "a1b2c3d4e5f6", "label": "left", "module_type": "comm"})
    assert resp.status_code in (302, 303)
    module = Module.objects.get(tournament=league.tournament)
    assert module.robot == robot
    assert module.mac_address == "A1:B2:C3:D4:E5:F6"


def test_register_duplicate_mac_for_robot_flashes_error(client):
    league, robot = _robot_modules_setup()
    Module.objects.create(tournament=league.tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(league.tournament))
    url = reverse("soccer:robot_module_register", kwargs=_robot_kwargs(league, robot))
    resp = client.post(url, {"mac_address": "a1b2c3d4e5f6", "module_type": "comm"}, follow=True)
    assert b"already registered" in resp.content
    assert Module.objects.count() == 1


def test_attach_existing_module_to_robot(client):
    league, robot = _robot_modules_setup()
    module = Module.objects.create(tournament=league.tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(league.tournament))
    url = reverse("soccer:robot_module_attach", kwargs=_robot_kwargs(league, robot))
    resp = client.post(url, {"module_pk": module.pk})
    assert resp.status_code in (302, 303)
    module.refresh_from_db()
    assert module.robot == robot


def test_attach_rejects_module_from_other_tournament(client):
    league, robot = _robot_modules_setup()
    foreign = Module.objects.create(tournament=TournamentFactory(), mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(league.tournament))
    url = reverse("soccer:robot_module_attach", kwargs=_robot_kwargs(league, robot))
    resp = client.post(url, {"module_pk": foreign.pk})
    assert resp.status_code == 404
    foreign.refresh_from_db()
    assert foreign.robot is None


def test_detach_module_returns_it_to_pool(client):
    league, robot = _robot_modules_setup()
    module = Module.objects.create(
        tournament=league.tournament, mac_address="A1:B2:C3:D4:E5:F6", robot=robot
    )
    client.force_login(_editor(league.tournament))
    kwargs = _robot_kwargs(league, robot) | {"module_pk": module.pk}
    resp = client.post(reverse("soccer:robot_module_detach", kwargs=kwargs))
    assert resp.status_code in (302, 303)
    module.refresh_from_db()
    assert module.robot is None
    assert Module.objects.count() == 1  # still registered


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


def test_edit_module_updates_label_and_type(client):
    tournament = TournamentFactory()
    module = Module.objects.create(
        tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6", label="old", module_type="comm"
    )
    client.force_login(_editor(tournament))
    url = reverse(
        "soccer:inspection_module_edit", kwargs={"slug": tournament.slug, "pk": module.pk}
    )
    resp = client.post(
        url,
        {"mac_address": "A1:B2:C3:D4:E5:F6", "label": "left motor", "module_type": "motor"},
    )
    assert resp.status_code in (302, 303)
    module.refresh_from_db()
    assert module.label == "left motor"
    assert module.module_type == "motor"


def test_edit_module_preserves_robot_assignment(client):
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    tournament = profile.league.tournament
    team = TeamFactory(league=profile.league)
    robot = RobotFactory(team=team, number=1)
    module = Module.objects.create(
        tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6", robot=robot
    )
    client.force_login(_editor(tournament))
    url = reverse(
        "soccer:inspection_module_edit", kwargs={"slug": tournament.slug, "pk": module.pk}
    )
    client.post(url, {"mac_address": "A1:B2:C3:D4:E5:F6", "label": "x", "module_type": "comm"})
    module.refresh_from_db()
    assert module.robot == robot  # assignment untouched by the edit


def test_edit_module_duplicate_mac_rejected(client):
    tournament = TournamentFactory()
    Module.objects.create(tournament=tournament, mac_address="AA:AA:AA:AA:AA:AA")
    module = Module.objects.create(tournament=tournament, mac_address="BB:BB:BB:BB:BB:BB")
    client.force_login(_editor(tournament))
    url = reverse(
        "soccer:inspection_module_edit", kwargs={"slug": tournament.slug, "pk": module.pk}
    )
    resp = client.post(
        url, {"mac_address": "aa:aa:aa:aa:aa:aa", "label": "", "module_type": "comm"}
    )
    assert resp.status_code == 200
    assert b"already registered" in resp.content
    module.refresh_from_db()
    assert module.mac_address == "BB:BB:BB:BB:BB:BB"  # unchanged


def test_edit_module_next_redirect_is_validated(client):
    tournament = TournamentFactory()
    module = Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(tournament))
    url = reverse(
        "soccer:inspection_module_edit", kwargs={"slug": tournament.slug, "pk": module.pk}
    )
    resp = client.post(
        url + "?next=https://evil.example.com/",
        {"mac_address": "A1:B2:C3:D4:E5:F6", "label": "x", "module_type": "comm"},
    )
    # Off-site next is rejected; falls back to the registry.
    assert resp.status_code in (302, 303)
    assert "evil.example.com" not in resp["Location"]
