"""Tests for LeagueForm."""

import pytest

from core.forms import LeagueForm
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


def test_form_fields_are_name_and_abbrev():
    form = LeagueForm()
    assert list(form.fields.keys()) == ["name", "abbrev"]


def test_form_uppercases_lowercase_abbrev():
    form = LeagueForm(data={"name": "Infrared", "abbrev": "ir"})
    assert form.is_valid(), form.errors
    assert form.cleaned_data["abbrev"] == "IR"


def test_form_rejects_abbrev_with_hyphen():
    form = LeagueForm(data={"name": "X", "abbrev": "E1-SK"})
    assert not form.is_valid()
    assert "abbrev" in form.errors


def test_form_rejects_empty_abbrev():
    form = LeagueForm(data={"name": "X", "abbrev": ""})
    assert not form.is_valid()
    assert "abbrev" in form.errors


def test_form_rejects_empty_name():
    form = LeagueForm(data={"name": "", "abbrev": "IR"})
    assert not form.is_valid()
    assert "name" in form.errors


def test_form_lets_caller_rename_abbrev_on_existing_instance():
    """Edit flow: same form class with `instance=...` supports rename."""
    league = LeagueFactory(name="Old", abbrev="OLD")
    form = LeagueForm(
        instance=league,
        data={"name": "New Name", "abbrev": "NEW"},
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["abbrev"] == "NEW"
