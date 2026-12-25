"""Inspection checklists as data: copied from the site library with its keys, and a
version row only when the content changed."""

import pytest
from django.db import IntegrityError, transaction

from core.tests.factories import LeagueFactory
from inspection.checklists import (
    copy_name,
    create_checklist,
    ensure_league_checklist,
    seed_checklist,
)
from inspection.editor import ItemForm
from inspection.library import LIBRARY
from inspection.models import ChecklistTemplate
from inspection.points import default_checklist
from inspection.tests.factories import ChecklistTemplateFactory, criteria_for
from tests.helpers import change

pytestmark = pytest.mark.django_db


@pytest.mark.sweep
@pytest.mark.parametrize("template_key", ["entry_ir", "rescue_line", "vision"])
def test_seeding_a_template_keeps_the_library_criterion_keys(tournament, template_key):
    checklist = seed_checklist(tournament, template_key)
    items = list(checklist.items.all())
    expected = criteria_for(template_key)
    assert [item.key for item in items] == [c.key for c in expected]
    assert checklist.template_key == template_key
    # Every seeded check comes back as exactly the library's Criterion.
    assert [item.criterion() for item in items] == list(expected)
    assert [item.position for item in items] == list(range(len(items)))
    assert list(checklist.current_version().criteria()) == list(expected)


def test_the_name_of_a_copy_is_cut_to_fit(tournament):
    long = ChecklistTemplateFactory(tournament=tournament, name="x" * 97)
    first = create_checklist(tournament, name=copy_name(tournament, long), sport="", copy_of=long)
    assert first.name == "x" * 93 + " (copy)"
    site = ChecklistTemplateFactory(tournament=None, name=long.name)
    second = LIBRARY.copy(site, tournament)
    assert second.name == "x" * 91 + " (copy 2)"


def test_the_name_of_a_leagues_own_checklist_is_cut_to_fit(tournament):
    league = LeagueFactory(tournament=tournament, name="x" * 100)
    own = ensure_league_checklist(league, "vision")
    assert own.name == "x" * 90 + " checklist"
    assert default_checklist(tournament, league) == own.pk  # still found as the league's own


@pytest.mark.parametrize("raw", ["heavy", "nan", "inf", "1e999"])
def test_a_limit_is_a_finite_number(raw):
    form = ItemForm({"label": "Weight", "limit": raw})
    assert form.errors == {"limit": ["A limit is a number."]}


def test_a_version_is_immutable(tournament):
    version = seed_checklist(tournament, "vision").current_version()
    version.content_hash = "x"
    with pytest.raises(ValueError, match="immutable"):
        version.save()


@pytest.mark.sweep
def test_switched_off_items_stay_in_the_content_but_not_in_the_checks(tournament):
    checklist = seed_checklist(tournament, "vision")
    item = checklist.items.get(key="ball_zone_ok")
    change(item, active=False)
    version = checklist.current_version()
    assert any(row["key"] == "ball_zone_ok" and not row["active"] for row in version.items)
    assert "ball_zone_ok" not in [c.key for c in version.criteria()]
    assert "ball_zone_ok" not in [i.key for i in checklist.active_items()]


@pytest.mark.sweep
def test_an_item_key_is_unique_within_its_checklist(tournament):
    checklist = seed_checklist(tournament, "vision")
    with pytest.raises(IntegrityError), transaction.atomic():
        checklist.items.create(key="dimensions_ok", label="again", kind="bool")
    other = ChecklistTemplate.objects.create(tournament=tournament, name="Other", sport="soccer")
    other.items.create(key="dimensions_ok", label="same key, another list", kind="bool")
