import pytest

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from soccer.models import LeagueInspectionProfile, Module, Robot

pytestmark = pytest.mark.django_db


def test_profile_defaults_to_two_robots():
    league = LeagueFactory()
    profile = LeagueInspectionProfile.objects.create(
        league=league,
        category=LeagueInspectionProfile.Category.INFRARED,
    )
    assert profile.robots_per_team == 2


def test_profile_is_one_to_one_with_league():
    league = LeagueFactory()
    LeagueInspectionProfile.objects.create(
        league=league,
        category=LeagueInspectionProfile.Category.VISION,
    )
    with pytest.raises(Exception):  # noqa: B017
        LeagueInspectionProfile.objects.create(
            league=league,
            category=LeagueInspectionProfile.Category.INFRARED,
        )


def test_robot_number_unique_per_team():
    team = TeamFactory()
    Robot.objects.create(team=team, number=1)
    with pytest.raises(Exception):  # noqa: B017
        Robot.objects.create(team=team, number=1)


def test_same_number_allowed_across_teams():
    team_a = TeamFactory()
    team_b = TeamFactory()
    Robot.objects.create(team=team_a, number=1)
    Robot.objects.create(team=team_b, number=1)  # must not raise
    assert Robot.objects.filter(number=1).count() == 2


def test_module_mac_normalized_on_save():
    tournament = TournamentFactory()
    module = Module.objects.create(tournament=tournament, mac_address="a1b2c3d4e5f6")
    assert module.mac_address == "A1:B2:C3:D4:E5:F6"


def test_module_mac_unique_per_tournament():
    tournament = TournamentFactory()
    Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    with pytest.raises(Exception):  # noqa: B017
        # Same MAC, different input casing/format, same tournament.
        Module.objects.create(tournament=tournament, mac_address="a1-b2-c3-d4-e5-f6")


def test_same_mac_allowed_across_tournaments():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    Module.objects.create(tournament=t1, mac_address="A1:B2:C3:D4:E5:F6")
    Module.objects.create(tournament=t2, mac_address="A1:B2:C3:D4:E5:F6")  # no raise
    assert Module.objects.count() == 2
