"""Decided inspection clauses that were built without a test (provisioning, list, rename)."""

import pytest
from django.urls import reverse

from core.league_catalog import BY_KEY
from core.setup.leagues import create_catalog_leagues
from inspection.models import ChecklistTemplate, InspectionPoint
from inspection.tests.factories import (
    criteria_for,
)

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
