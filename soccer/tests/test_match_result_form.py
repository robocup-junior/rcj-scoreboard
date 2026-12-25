import pytest
from django import forms

from soccer.forms import MatchResultForm, _NumericStepperWidget
from soccer.models import Match
from tests.facets import scenario

pytestmark = pytest.mark.django_db


def _bound(match, **post):
    data = {
        "version": match.version,
        "status": match.status,
        "home_goals": "",
        "away_goals": "",
        "forfeit_side": "",
        "comment": "",
        **post,
    }
    return MatchResultForm(data, instance=match)


def facet_unbound_form_fields(match):
    form = MatchResultForm(instance=match)
    # withdrawn_forfeit is auto-only and never offered.
    assert {v for v, _ in form.fields["status"].choices} == {
        "scheduled",
        "completed",
        "forfeited",
        "cancelled",
    }
    assert form["version"].value() == str(match.version)
    assert isinstance(form.fields["version"].widget, forms.HiddenInput)
    for field in ("home_goals", "away_goals"):
        assert isinstance(form.fields[field].widget, _NumericStepperWidget)
        # Required-ness is status-driven in clean().
        assert form.fields[field].required is False


@pytest.mark.parametrize(
    "post, error_fields",
    [({"status": "forfeited", "home_goals": 0, "away_goals": 0}, {"forfeit_side"})],
)
def facet_invalid_submissions(match, post, error_fields):
    form = _bound(match, **post)
    assert not form.is_valid()
    assert error_fields <= set(form.errors)


@pytest.mark.parametrize(
    "post, expected", [({"status": "scheduled", "comment": "  hi  "}, {"comment": "hi"})]
)
def facet_valid_submissions(match, post, expected):
    form = _bound(match, **post)
    assert form.is_valid(), form.errors
    for key, value in expected.items():
        assert form.cleaned_data[key] == value


def facet_validation_does_not_mutate_instance_and_save_is_forbidden(match):
    form = _bound(match, status="completed", home_goals=7, away_goals=3)
    assert form.is_valid(), form.errors
    assert match.home_goals is None
    assert match.status == Match.Status.SCHEDULED
    with pytest.raises(NotImplementedError, match="compare-and-swap"):
        form.save()


test_scenarios = scenario()
