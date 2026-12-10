"""A site library copy of a rule set is its own row: loading the bundled rule sets and the stage
defaults go by the bundled name, so they never touch or pick a copy."""

import pytest
from django.urls import reverse

from rescue.rules import library
from rescue.rules.models import RescueRuleSet

pytestmark = pytest.mark.django_db

NAME = "Rescue Simulation 2026"


def _bundled_and_copy(admin_client):
    library.load_bundled(only=NAME)
    original = library.library_rows().get(name=NAME)
    admin_client.post(reverse("rescue_rules:library_copy", kwargs={"pk": original.pk}))
    return original, library.library_rows().get(name=f"Copy of {NAME}")


def test_loading_the_bundled_rule_sets_leaves_a_copy_alone(admin_client):
    original, copy = _bundled_and_copy(admin_client)
    copy.notes, copy.definition = "Mine", {**copy.definition, "name": "Mine"}
    copy.save()

    library.load_bundled()
    admin_client.post(reverse("rescue_rules:library"), {"action": "load"})

    copy.refresh_from_db()
    assert (copy.name, copy.notes, copy.definition["name"]) == (f"Copy of {NAME}", "Mine", "Mine")
    assert library.library_rows().filter(name=NAME).get() == original
    assert RescueRuleSet.objects.filter(name=NAME).count() == 1


def test_loading_refreshes_the_bundled_original_but_not_its_copy(admin_client):
    original, copy = _bundled_and_copy(admin_client)
    bundled = original.definition
    original.definition = {**bundled, "name": "Edited"}
    original.save()
    copy.definition = {**bundled, "name": "Mine"}
    copy.save()

    library.load_bundled()

    original.refresh_from_db()
    copy.refresh_from_db()
    assert original.definition == bundled
    assert copy.definition["name"] == "Mine"


def test_the_default_is_the_bundled_row_never_a_copy(admin_client):
    original, copy = _bundled_and_copy(admin_client)
    assert library.default_for("simulation") == original != copy
