import pytest
from django import forms

from core.forms_rendering import RcjBoundField

pytestmark = pytest.mark.django_db

CHOICES = [("home", "Home forfeits"), ("away", "Away forfeits")]


def one_field_form(field):
    return type("OneFieldForm", (forms.Form,), {"f": field})()


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        (forms.CharField(), "form-control"),
        (forms.ChoiceField(choices=CHOICES), "form-select"),
        (forms.ChoiceField(choices=CHOICES, widget=forms.RadioSelect), "form-check-input"),
    ],
)
def test_bootstrap_class_matches_widget_family(field, expected):
    bound = RcjBoundField(one_field_form(field), field, "f")
    assert bound.build_widget_attrs({}).get("class", "") == expected


def test_invalid_field_gets_is_invalid_class():
    form = type("RequiredForm", (forms.Form,), {"f": forms.CharField()})(data={})
    assert 'class="form-control is-invalid"' in str(form["f"])
