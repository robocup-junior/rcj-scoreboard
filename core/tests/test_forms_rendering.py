"""Tests for the project-wide form renderer (core.forms_rendering).

RcjBoundField.build_widget_attrs injects the Bootstrap class that
rcj-theme.css keys off. The mapping must match the widget *family*: text
inputs get ``form-control``, ``<select>`` gets ``form-select``, and every
checkbox/radio input — single or grouped — gets ``form-check-input``.
"""

import pytest
from django import forms

from core.forms.referee import RefereeForm
from core.forms_rendering import RcjBoundField
from core.tests.factories import LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def _widget_class_for(field):
    """Render ``field`` standalone and return the class on its BoundField."""

    form = type("F", (forms.Form,), {"f": field})()
    bound = RcjBoundField(form, field, "f")
    return bound.build_widget_attrs({}).get("class", "")


@pytest.mark.parametrize(
    "field, expected",
    [
        (forms.CharField(), "form-control"),
        (forms.BooleanField(), "form-check-input"),
        (forms.ChoiceField(choices=[(1, "a")]), "form-select"),
        (
            forms.MultipleChoiceField(choices=[(1, "a")], widget=forms.CheckboxSelectMultiple),
            "form-check-input",
        ),
        (
            forms.ChoiceField(choices=[(1, "a")], widget=forms.RadioSelect),
            "form-check-input",
        ),
    ],
)
def test_bootstrap_class_matches_widget_family(field, expected):
    assert _widget_class_for(field) == expected


def test_referee_leagues_renders_as_real_checkboxes():
    """The leagues field must render checkbox inputs, not text inputs."""

    t = TournamentFactory()
    LeagueFactory(tournament=t, abbrev="IR")
    form = RefereeForm(tournament=t)
    html = str(form["leagues"])
    assert 'type="checkbox"' in html
    assert "form-check-input" in html
    # The text-input class must never land on a checkbox group.
    assert "form-control" not in html
    # Bootstrap .form-check layout: each option wrapped, label aligned.
    assert 'class="form-check"' in html
    assert 'class="form-check-label"' in html


def test_radio_select_renders_as_form_check_radios():
    """The multiple_input.html override also governs RadioSelect.

    CheckboxSelectMultiple and RadioSelect share the override (via
    checkbox_select.html / radio.html), so the radio path needs its own
    markup assertion — e.g. the soccer ResultForm ``forfeit_side`` field
    renders through this template.
    """

    field = forms.ChoiceField(
        choices=[("home", "Home forfeits"), ("away", "Away forfeits")],
        widget=forms.RadioSelect,
    )
    form = type("F", (forms.Form,), {"forfeit_side": field})()
    html = str(form["forfeit_side"])
    assert 'type="radio"' in html
    assert "form-check-input" in html
    assert "form-control" not in html
    assert 'class="form-check"' in html
    assert 'class="form-check-label"' in html
