"""Decided inspection clauses that were built without a test (provisioning, list, rename)."""

import pytest
from django.urls import reverse

from core.league_catalog import BY_KEY
from core.league_setup import create_catalog_leagues
from core.tests.factories import TeamFactory
from inspection.checklists import add_item, seed_checklist
from inspection.models import ChecklistTemplate, Inspection, InspectionPoint
from inspection.tests.editor import editor_data
from inspection.tests.factories import (
    InspectionPointFactory,
    LeagueInspectionFactory,
    criteria_for,
    plain_checklist,
)
from soccer.tests.test_inspection_views import FULL_PASS, robot_url

pytestmark = pytest.mark.django_db


def u(name, tournament, **kw):
    return reverse(
        f"inspection:{name.removeprefix('inspection_')}", kwargs={"slug": tournament.slug, **kw}
    )


@pytest.fixture
def made(tournament):
    entries = [BY_KEY["soccer_infrared"], BY_KEY["soccer_vision"], BY_KEY["rescue_line"]]
    return create_catalog_leagues(tournament, entries)


# clause: IN-09.1
# clause: INS-9.1
def test_a_new_soccer_league_gets_its_own_copy_of_the_system_checklist(tournament, made):
    ir, vision, _ = made
    for league, key in ((ir, "infrared"), (vision, "vision")):
        copy = ChecklistTemplate.objects.get(tournament=tournament, name=f"{league.name} checklist")
        assert copy.template_key == key
        assert list(copy.items.order_by("position").values_list("key", flat=True)) == [
            c.key for c in criteria_for(key)
        ]
    assert ChecklistTemplate.objects.filter(tournament=tournament).count() == 2


# clause: IN-09.2
def test_the_league_selects_its_tournament_copy_on_a_before_each_match_point(tournament, made):
    ir = made[0]
    point = InspectionPoint.objects.get(league=ir, active=True)
    assert point.checklist.name == f"{ir.name} checklist"
    assert point.checklist.tournament == tournament
    assert point.moment == InspectionPoint.Moment.BEFORE_EACH
    assert point.name == "Before each match"


# clause: INS-6.3
def test_changing_the_tournament_copy_leaves_the_system_template_alone(tournament, made):
    before = [c.key for c in criteria_for("infrared")]
    copy = ChecklistTemplate.objects.get(tournament=tournament, template_key="infrared")
    add_item(copy, label="Extra tape check", kind="bool")
    assert list(copy.source.items.values_list("key", flat=True)) == before
    assert copy.items.count() == len(before) + 1


# clause: INS-6.1
def test_a_new_rescue_league_starts_with_no_inspection(made):
    rescue = made[2]
    assert not InspectionPoint.objects.filter(league=rescue).exists()
    assert not hasattr(rescue, "inspection_setup")


# clause: INS-13.9
def test_the_editor_renames_a_checklist(host_client, tournament):
    c = seed_checklist(tournament, "infrared", "Before name")
    url = u("inspection_checklist_edit", tournament, pk=c.pk)
    assert host_client.post(url, editor_data(c, name="After name")).status_code == 302
    c.refresh_from_db()
    assert c.name == "After name"


# clause: INS-13.4
# clause: INS-13.5
def test_the_list_shows_item_count_and_version_information(host_client, tournament, league):
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    c = plain_checklist(tournament, "infrared", "Counted")
    InspectionPointFactory(league=league, checklist=c)
    page = host_client.get(u("inspection_checklists", tournament)).content.decode()
    row = page.split(f'data-checklist="{c.pk}"')[1].split("</tr>")[0]
    assert f"<td>{c.items.count()}</td>" in row and "never recorded" in row
    host_client.post(robot_url(TeamFactory(league=league)), FULL_PASS)
    assert Inspection.objects.count() == 1
    page = host_client.get(u("inspection_checklists", tournament)).content.decode()
    row = page.split(f'data-checklist="{c.pk}"')[1].split("</tr>")[0]
    assert "v1" in row and "never recorded" not in row
