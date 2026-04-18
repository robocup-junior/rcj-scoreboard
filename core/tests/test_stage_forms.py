"""Tests for StageCreateForm and StageUpdateForm (issue #11)."""

import pytest

from core.forms import StageCreateForm, StageUpdateForm
from core.tests.factories import StageFactory
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)

pytestmark = pytest.mark.django_db


def test_create_form_fields_are_name_and_stage_type():
    form = StageCreateForm()
    assert list(form.fields.keys()) == ["name", "stage_type"]


def test_create_form_does_not_expose_league_app():
    """league_app is v1-hardcoded to 'soccer' in the view, not the form."""
    form = StageCreateForm()
    assert "league_app" not in form.fields


def test_create_form_does_not_expose_order():
    form = StageCreateForm()
    assert "order" not in form.fields


def test_create_form_does_not_expose_status():
    """status is transition-driven (#20, #27, #28), not host-editable."""
    form = StageCreateForm()
    assert "status" not in form.fields


def test_create_form_stage_type_choices_are_three_soccer_values():
    form = StageCreateForm()
    choice_values = [c[0] for c in form.fields["stage_type"].choices]
    # ChoiceField prepends a blank choice only if `required=False`; we
    # keep required=True, so all three soccer values are present and
    # there is no blank entry.
    assert set(choice_values) == {
        STAGE_TYPE_ROUND_ROBIN,
        STAGE_TYPE_SWISS,
        STAGE_TYPE_SINGLE_ELIM,
    }


def test_create_form_rejects_unknown_stage_type():
    form = StageCreateForm(data={"name": "X", "stage_type": "drivetrain"})
    assert not form.is_valid()
    assert "stage_type" in form.errors


def test_create_form_accepts_each_soccer_type():
    for stype in [STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM]:
        form = StageCreateForm(data={"name": "X", "stage_type": stype})
        assert form.is_valid(), (stype, form.errors)


def test_update_form_fields_match_create():
    form = StageUpdateForm(instance=StageFactory())
    assert list(form.fields.keys()) == ["name", "stage_type"]
