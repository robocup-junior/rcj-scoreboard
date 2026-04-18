"""Tests for LeagueCreateForm and LeagueUpdateForm (issue #11)."""

import pytest

from core.forms import LeagueCreateForm, LeagueUpdateForm
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db


def test_create_form_fields_are_name_and_abbrev():
    form = LeagueCreateForm()
    assert list(form.fields.keys()) == ["name", "abbrev"]


def test_update_form_fields_are_name_and_abbrev():
    form = LeagueUpdateForm(instance=LeagueFactory())
    assert list(form.fields.keys()) == ["name", "abbrev"]


def test_create_form_uppercases_lowercase_abbrev():
    form = LeagueCreateForm(data={"name": "Infrared", "abbrev": "ir"})
    assert form.is_valid(), form.errors
    assert form.cleaned_data["abbrev"] == "IR"


def test_create_form_rejects_abbrev_with_hyphen():
    form = LeagueCreateForm(data={"name": "X", "abbrev": "E1-SK"})
    assert not form.is_valid()
    assert "abbrev" in form.errors


def test_create_form_rejects_empty_abbrev():
    form = LeagueCreateForm(data={"name": "X", "abbrev": ""})
    assert not form.is_valid()
    assert "abbrev" in form.errors


def test_create_form_rejects_empty_name():
    form = LeagueCreateForm(data={"name": "", "abbrev": "IR"})
    assert not form.is_valid()
    assert "name" in form.errors


def test_update_form_lets_caller_rename_abbrev():
    league = LeagueFactory(name="Old", abbrev="OLD")
    form = LeagueUpdateForm(
        instance=league,
        data={"name": "New Name", "abbrev": "NEW"},
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["abbrev"] == "NEW"
