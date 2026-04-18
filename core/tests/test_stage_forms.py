"""Tests for StageForm."""

import pytest

from core.forms import StageForm
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)

pytestmark = pytest.mark.django_db


def test_form_fields_are_name_and_stage_type():
    form = StageForm()
    assert list(form.fields.keys()) == ["name", "stage_type"]


def test_form_does_not_expose_league_app():
    """league_app is assigned by the view (hardcoded to 'soccer'), not
    by the form; host cannot pick the league app from the UI."""
    form = StageForm()
    assert "league_app" not in form.fields


def test_form_does_not_expose_order():
    """order is assigned by the view as max(existing)+1, not user input."""
    form = StageForm()
    assert "order" not in form.fields


def test_form_does_not_expose_status():
    """status transitions are driven by fixture generation and match
    entry, never by the host directly."""
    form = StageForm()
    assert "status" not in form.fields


def test_form_stage_type_choices_are_the_three_soccer_values():
    form = StageForm()
    choice_values = [c[0] for c in form.fields["stage_type"].choices]
    assert set(choice_values) == {
        STAGE_TYPE_ROUND_ROBIN,
        STAGE_TYPE_SWISS,
        STAGE_TYPE_SINGLE_ELIM,
    }


def test_form_rejects_unknown_stage_type():
    form = StageForm(data={"name": "X", "stage_type": "drivetrain"})
    assert not form.is_valid()
    assert "stage_type" in form.errors


def test_form_accepts_each_soccer_type():
    for stype in [STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM]:
        form = StageForm(data={"name": "X", "stage_type": stype})
        assert form.is_valid(), (stype, form.errors)
