"""Audit diagnosis: point writes replace the old profile update, and numeric PKs are not model identity."""

from io import StringIO

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command

from core.models import League
from core.tests.factories import LeagueFactory
from soccer.inspection_checklists import seed_checklist
from soccer.models import InspectionPoint, LeagueInspectionProfile
from soccer.tests.factories import InspectionPointFactory, LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "colliding_ids", [False, True], ids=["disjoint-model-ids", "colliding-model-ids"]
)
def test_rename_updates_league_and_point_not_profile_with_typed_audit_controls(colliding_ids):
    league = LeagueFactory(
        pk=5001, name="Soccer Entry Lightweight", abbrev="E1LW", league_type="soccer"
    )
    profile = LeagueInspectionProfileFactory(pk=9001, league=league, mode=None, robots_per_team=1)
    checklist = seed_checklist(league.tournament, "infrared", "Old league rules")
    point = InspectionPointFactory(
        pk=9001 if colliding_ids else 9002, league=league, checklist=checklist
    )
    latest = LogEntry.objects.order_by("-pk").first()
    watermark = latest.pk if latest else 0
    call_command("rename_retired_soccer_leagues", "--apply", stdout=StringIO())
    league.refresh_from_db()
    point.refresh_from_db()
    assert league.name == "Soccer Entry Infrared" and point.checklist.template_key == "entry_ir"
    entries = LogEntry.objects.filter(pk__gt=watermark, action=LogEntry.Action.UPDATE)
    league_entries = entries.filter(
        content_type=ContentType.objects.get_for_model(League), object_pk=str(league.pk)
    )
    point_entries = entries.filter(
        content_type=ContentType.objects.get_for_model(InspectionPoint), object_pk=str(point.pk)
    )
    profile_entries = entries.filter(
        content_type=ContentType.objects.get_for_model(LeagueInspectionProfile),
        object_pk=str(profile.pk),
    )
    assert league_entries.exists() and point_entries.exists() and not profile_entries.exists()
    assert all(
        entry.additional_data["tournament_id"] == league.tournament_id
        for entry in (*league_entries, *point_entries)
    )
    assert any("checklist" in entry.changes for entry in point_entries)
    legacy = entries.filter(object_pk=str(profile.pk))
    assert legacy.exists() == colliding_ids
    if colliding_ids:
        assert {entry.content_type.model for entry in legacy} == {"inspectionpoint"}
    print(
        f"audit control: colliding_ids={colliding_ids}; league_updates={league_entries.count()}; "
        f"point_updates={point_entries.count()}; profile_updates={profile_entries.count()}; "
        f"legacy_pk_only_profile_predicate={legacy.exists()}"
    )
