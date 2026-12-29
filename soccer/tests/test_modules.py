"""Modules: MAC normalisation, validation and tournament scoping."""

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import TeamFactory
from inspection.tests.factories import LeagueInspectionFactory, RobotFactory
from soccer.forms import ModuleForm
from soccer.models import Module

pytestmark = pytest.mark.django_db

MAC = "A1:B2:C3:D4:E5:F6"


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


def test_module_form_accepts_unseparated_mac():
    form = ModuleForm(data={"mac_address": "a1b2c3d4e5f6"})
    assert form.is_valid(), form.errors
