"""Inspection checklists as data: copied from the site library with its keys, and a
version row only when the content changed."""

import pytest
from django.db import IntegrityError, transaction

from core.tests.factories import LeagueFactory, TournamentFactory
from inspection.checklists import (
    copy_name,
    create_checklist,
    ensure_league_checklist,
    seed_checklist,
)
from inspection.editor import ItemForm
from inspection.library import LIBRARY
from inspection.models import ChecklistTemplate, ChecklistVersion
from inspection.points import default_checklist
from inspection.tests.factories import ChecklistTemplateFactory, criteria_for

pytestmark = pytest.mark.django_db


@pytest.mark.sweep
@pytest.mark.parametrize(
    "template_key", ["entry_ir", pytest.param("rescue_line", marks=pytest.mark.sweep)]
)
def test_seeding_a_template_keeps_the_library_criterion_keys(tournament, template_key):
    checklist = seed_checklist(tournament, template_key)
    items = list(checklist.items.all())
    expected = criteria_for(template_key)
    assert [item.key for item in items] == [c.key for c in expected]
    assert checklist.template_key == template_key
    # Every seeded check comes back as exactly the library's Criterion.
    assert [item.criterion() for item in items] == list(expected)
    assert [item.position for item in items] == list(range(len(items)))


@pytest.mark.sweep
def test_a_name_is_used_once_per_tournament(tournament):
    seed_checklist(tournament, "vision")
    with pytest.raises(ValueError, match="already has a checklist"):
        seed_checklist(tournament, "vision")
    # Another tournament may use the name.
    assert seed_checklist(TournamentFactory(), "vision").name == "Soccer Vision"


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


@pytest.mark.sweep
def test_a_version_appears_only_when_the_content_changed(tournament):
    checklist = seed_checklist(tournament, "infrared")
    first = checklist.current_version()
    assert first.number == 1 and first.content_hash == checklist.content_hash()
    assert checklist.current_version().pk == first.pk  # nothing changed: no new row
    item = checklist.items.get(key="weight_g")
    item.limit = 1400.0
    item.save()
    second = checklist.current_version()
    assert second.number == 2 and second.pk != first.pk
    assert checklist.current_version().pk == second.pk
    assert ChecklistVersion.objects.filter(checklist=checklist).count() == 2


@pytest.mark.sweep
def test_editing_never_touches_an_earlier_version(tournament):
    checklist = seed_checklist(tournament, "infrared")
    first = checklist.current_version()
    weight = checklist.items.get(key="weight_g")
    weight.label = "Weight, max"
    weight.save()
    checklist.current_version()
    first.refresh_from_db()
    old = next(row for row in first.items if row["key"] == "weight_g")
    assert old["label"] == "Weight (max)" and old["limit"] == 1500.0
    assert next(c for c in first.criteria() if c.key == "weight_g").label == "Weight (max)"


def test_a_version_is_immutable(tournament):
    version = seed_checklist(tournament, "vision").current_version()
    version.content_hash = "x"
    with pytest.raises(ValueError, match="immutable"):
        version.save()


@pytest.mark.sweep
def test_switched_off_items_stay_in_the_content_but_not_in_the_checks(tournament):
    checklist = seed_checklist(tournament, "vision")
    item = checklist.items.get(key="ball_zone_ok")
    item.active = False
    item.save()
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


@pytest.mark.sweep
def test_a_choice_item_keeps_its_answers_and_the_ones_that_pass(tournament):
    checklist = seed_checklist(tournament, "vision")
    kicker = checklist.items.get(key="kicker_compliant")
    assert kicker.kind == "choice"
    assert [value for value, _ in kicker.choices] == ["yes", "no", "none"]
    assert set(kicker.passing) == {"yes", "none"}
    assert kicker.criterion() == next(
        c for c in criteria_for("vision") if c.key == "kicker_compliant"
    )
    version = checklist.current_version()
    assert any(
        c.key == "kicker_compliant" and c.passing == {"yes", "none"} for c in version.criteria()
    )
