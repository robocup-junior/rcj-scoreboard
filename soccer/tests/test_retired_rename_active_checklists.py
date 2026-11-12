"""Retired-league conversion must select an active target checklist, preserving old history."""

from io import StringIO

import pytest
from django.core.management import call_command

from core.tests.factories import LeagueFactory
from soccer.inspection_checklists import add_item, archive_checklist, seed_checklist
from soccer.models import InspectionChecklist
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "target", ["archived_only", "archived_and_active", "active_only", "absent"]
)
def test_retired_rename_uses_active_entry_ir_checklist_not_archived_name_match(target):
    league = LeagueFactory(name="Soccer Entry Lightweight", abbrev="E1LW", league_type="soccer")
    LeagueInspectionProfileFactory(league=league, category="infrared", robots_per_team=1)
    name = "Soccer Entry Infrared checklist"
    archived = None
    if target in ("archived_only", "archived_and_active"):
        archived = seed_checklist(league.tournament, "infrared", name)
        add_item(archived, label="Old archived-only instruction", kind="bool")
        archive_checklist(archived)
        archived_before = InspectionChecklist.objects.filter(pk=archived.pk).values().get()
    active = None
    if target in ("archived_and_active", "active_only"):
        active = seed_checklist(league.tournament, "entry_ir", name)
    output = StringIO()
    call_command("rename_retired_soccer_leagues", "--apply", stdout=output)
    league.refresh_from_db()
    assert league.name == "Soccer Entry Infrared" and league.abbrev == "E1LW"
    assert league.catalog_key == "soccer_entry_infrared"
    used = [point.checklist for point in league.inspection_points.filter(active=True)]
    assert used
    assert all(
        not checklist.archived and checklist.template_key == "entry_ir" for checklist in used
    ), [
        {"pk": checklist.pk, "archived": checklist.archived, "template": checklist.template_key}
        for checklist in used
    ]
    assert league.inspection_profile.category == "entry_ir"
    if active is not None:
        assert {checklist.pk for checklist in used} == {active.pk}
    if archived is not None:
        assert InspectionChecklist.objects.filter(pk=archived.pk).values().get() == archived_before
        assert archived.items.filter(label="Old archived-only instruction").exists()
