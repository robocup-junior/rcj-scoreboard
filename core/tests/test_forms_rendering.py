import pytest
from django import forms

from core.forms.referee import RefereeForm
from core.forms_rendering import RcjBoundField
from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db

CHOICES = [("home", "Home forfeits"), ("away", "Away forfeits")]


def one_field_form(field):
    return type("OneFieldForm", (forms.Form,), {"f": field})()


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        (forms.CharField(), "form-control"),
        (forms.BooleanField(), "form-check-input"),
        (forms.ChoiceField(choices=CHOICES), "form-select"),
        (
            forms.MultipleChoiceField(choices=CHOICES, widget=forms.CheckboxSelectMultiple),
            "form-check-input",
        ),
        (forms.ChoiceField(choices=CHOICES, widget=forms.RadioSelect), "form-check-input"),
    ],
)
def test_bootstrap_class_matches_widget_family(field, expected):
    bound = RcjBoundField(one_field_form(field), field, "f")
    assert bound.build_widget_attrs({}).get("class", "") == expected


def test_invalid_field_gets_is_invalid_class():
    form = type("RequiredForm", (forms.Form,), {"f": forms.CharField()})(data={})
    assert 'class="form-control is-invalid"' in str(form["f"])


def _referee_leagues_html():
    tournament = TournamentFactory()
    LeagueFactory(tournament=tournament, abbrev="IR")
    referee = RefereeFactory(tournament=tournament)
    return str(RefereeForm(instance=referee, tournament=tournament)["leagues"])


def _radio_html():
    field = forms.ChoiceField(choices=CHOICES, widget=forms.RadioSelect)
    return str(one_field_form(field)["f"])


@pytest.mark.parametrize(
    ("render", "input_type"),
    [(_referee_leagues_html, "checkbox"), (_radio_html, "radio")],
)
def test_choice_groups_render_as_form_check_rows(render, input_type):
    html = render()
    assert f'type="{input_type}"' in html
    assert "form-check-input" in html
    assert "form-control" not in html
    assert 'class="form-check"' in html
    assert 'class="form-check-label"' in html
