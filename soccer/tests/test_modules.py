"""Modules: MAC normalisation, validation and tournament scoping."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.tests.factories import TeamFactory, TournamentFactory
from inspection.tests.factories import LeagueInspectionFactory, RobotFactory
from soccer.models import Module

pytestmark = pytest.mark.django_db

MAC = "A1:B2:C3:D4:E5:F6"


@pytest.mark.sweep
def test_module_mac_normalised_validated_and_unique_per_tournament():
    tournament = TournamentFactory()
    module = Module.objects.create(tournament=tournament, mac_address="a1b2c3d4e5f6")
    assert module.mac_address == MAC
    Module.objects.create(tournament=TournamentFactory(), mac_address=MAC)
    with pytest.raises(IntegrityError), transaction.atomic():
        Module.objects.create(tournament=tournament, mac_address="a1-b2-c3-d4-e5-f6")
    with pytest.raises(ValidationError):
        Module.objects.create(tournament=tournament, mac_address="not-a-mac")


def test_module_robot_must_share_tournament():
    profile = LeagueInspectionFactory()
    tournament = profile.league.tournament
    own = RobotFactory(team=TeamFactory(league=profile.league))
    assert Module.objects.create(tournament=tournament, mac_address=MAC, robot=own).pk
    with pytest.raises(ValidationError) as exc:
        Module.objects.create(
            tournament=tournament, mac_address="AA:BB:CC:DD:EE:FF", robot=RobotFactory()
        )
    assert "robot" in exc.value.message_dict
