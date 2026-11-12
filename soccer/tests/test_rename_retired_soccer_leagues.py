"""The dry-run-by-default rename command for retired soccer league names (#379)."""

from io import StringIO

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command

from core.models import League
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from soccer.models import InspectionPoint, LeagueInspectionProfile
from soccer.tests.factories import InspectionFactory, LeagueInspectionProfileFactory, RobotFactory

pytestmark = pytest.mark.django_db


def run(*args):
    out = StringIO()
    call_command("rename_retired_soccer_leagues", *args, stdout=out)
    return out.getvalue()


def test_dry_run_changes_nothing():
    league = LeagueFactory(name="Soccer Entry Lightweight", abbrev="E1LW")
    LeagueInspectionProfileFactory(league=league, category="infrared", robots_per_team=1)
    before = LogEntry.objects.count()
    output = run()
    assert "would" in output and "Dry run" in output
    league.refresh_from_db()
    assert (league.name, league.catalog_key) == ("Soccer Entry Lightweight", "")
    assert league.inspection_profile.category == "infrared"
    assert LogEntry.objects.count() == before


def test_apply_renames_sets_the_key_switches_the_category_and_keeps_the_code():
    league = LeagueFactory(name="Soccer Entry Lightweight", abbrev="E1LW")
    profile = LeagueInspectionProfileFactory(
        pk=9001, league=league, category="infrared", robots_per_team=1
    )
    point = league.inspection_points.get(active=True)
    assert profile.pk != point.pk
    run("--apply")
    league.refresh_from_db()
    assert league.name == "Soccer Entry Infrared"
    assert league.catalog_key == "soccer_entry_infrared"
    assert league.abbrev == "E1LW"
    assert league.inspection_profile.category == "entry_ir"
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(League),
        object_pk=str(league.pk),
        action=LogEntry.Action.UPDATE,
    )
    assert entries.exists()
    assert all(e.additional_data["tournament_id"] == league.tournament_id for e in entries)
    assert LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(InspectionPoint),
        object_pk=str(point.pk),
        action=LogEntry.Action.UPDATE,
    ).exists()


def test_a_recorded_inspection_keeps_the_profile_category():
    league = LeagueFactory(name="Soccer Entry Lightweight")
    LeagueInspectionProfileFactory(league=league, category="infrared", robots_per_team=1)
    InspectionFactory(robot=RobotFactory(team=TeamFactory(league=league)))
    run("--apply")
    league.refresh_from_db()
    assert league.name == "Soccer Entry Infrared"
    assert league.inspection_profile.category == "infrared"


def test_a_2v2_lightweight_league_keeps_its_infrared_profile():
    league = LeagueFactory(name="Soccer Lightweight")
    LeagueInspectionProfileFactory(league=league, category="infrared")
    run("--apply")
    league.refresh_from_db()
    assert league.name == "Soccer Infrared"
    assert league.inspection_profile.category == "infrared"


def test_archived_tournaments_are_left_alone():
    tournament = TournamentFactory(is_archived=True)
    league = LeagueFactory(tournament=tournament, name="Soccer Entry Lightweight")
    run("--apply")
    league.refresh_from_db()
    assert league.name == "Soccer Entry Lightweight"


def test_a_taken_name_is_skipped():
    tournament = TournamentFactory()
    LeagueFactory(tournament=tournament, name="Soccer Entry Infrared", abbrev="A")
    old = LeagueFactory(tournament=tournament, name="Soccer Entry Lightweight", abbrev="B")
    output = run("--apply")
    assert "already taken" in output
    old.refresh_from_db()
    assert old.name == "Soccer Entry Lightweight"


def test_current_names_and_other_leagues_are_untouched():
    LeagueFactory(name="Soccer Entry Infrared", abbrev="A")
    LeagueFactory(name="Hometown Cup", abbrev="B")
    output = run("--apply")
    assert "Renamed 0" in output
    assert set(League.objects.values_list("catalog_key", flat=True)) == {""}
    assert not LeagueInspectionProfile.objects.exists()
