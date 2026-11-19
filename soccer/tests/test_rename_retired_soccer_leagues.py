"""The dry-run-by-default rename command for retired soccer league names (#379)."""

from io import StringIO

import pytest
from django.core.management import call_command

from core.models import League
from core.tests.factories import LeagueFactory, TeamFactory
from inspection.models import LeagueInspection
from inspection.tests.factories import InspectionFactory, LeagueInspectionFactory, RobotFactory

pytestmark = pytest.mark.django_db


def run(*args):
    out = StringIO()
    call_command("rename_retired_soccer_leagues", *args, stdout=out)
    return out.getvalue()


def test_a_recorded_inspection_keeps_the_profile_category():
    league = LeagueFactory(name="Soccer Entry Lightweight")
    LeagueInspectionFactory(league=league, category="infrared", robots_per_team=1)
    InspectionFactory(robot=RobotFactory(team=TeamFactory(league=league)))
    run("--apply")
    league.refresh_from_db()
    assert league.name == "Soccer Entry Infrared"
    assert league.inspection_setup.category == "infrared"


def test_current_names_and_other_leagues_are_untouched():
    LeagueFactory(name="Soccer Entry Infrared", abbrev="A")
    LeagueFactory(name="Hometown Cup", abbrev="B")
    output = run("--apply")
    assert "Renamed 0" in output
    assert set(League.objects.values_list("catalog_key", flat=True)) == {""}
    assert not LeagueInspection.objects.exists()
