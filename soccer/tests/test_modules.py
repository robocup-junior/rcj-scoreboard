"""Modules: MAC normalisation, validation and tournament scoping."""

import re

import pytest
from auditlog.registry import auditlog
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.tests.factories import TeamFactory, TournamentFactory
from inspection.tests.factories import LeagueInspectionFactory, RobotFactory
from soccer.models import Module
from soccer.module_forms import ModuleForm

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


def test_module_form_accepts_unseparated_mac():
    form = ModuleForm(data={"mac_address": "a1b2c3d4e5f6"})
    assert form.is_valid(), form.errors


@pytest.mark.sweep
def test_module_is_audited():
    assert Module in auditlog.get_models()


@pytest.mark.sweep
def test_module_team_is_a_single_choice_pick_list_that_saves_the_team():
    team = TeamFactory()
    tournament = team.league.tournament
    form = ModuleForm({"mac_address": MAC, "team": team.pk}, tournament=tournament)
    assert form.is_valid(), form.errors
    assert form.save(commit=False).team == team
    html = " ".join(str(form["team"]).split())
    assert "data-picklist" in html and 'type="radio"' in html
    assert re.search(rf'value="{team.pk}"[^>]*checked', html)
    assert "No team" in html  # optional: the none row stays
