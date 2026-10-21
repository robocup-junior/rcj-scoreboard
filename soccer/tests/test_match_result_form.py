import pytest
from django import forms
from django.utils import timezone

from core.tests.factories import UserFactory
from soccer.forms import MatchResultForm, _NumericStepperWidget
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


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


def test_stepper_widget_attrs():
    attrs = _NumericStepperWidget().build_attrs({})
    assert attrs["inputmode"] == "numeric"
    assert attrs["min"] == "0"
    assert "match-stepper-input" in attrs["class"]


def test_unbound_form_fields(match):
    form = MatchResultForm(instance=match)
    # withdrawn_forfeit is auto-only and never offered.
    assert {v for v, _ in form.fields["status"].choices} == {
        "scheduled",
        "completed",
        "forfeited",
        "cancelled",
    }
    assert form.fields["version"].initial == match.version
    assert isinstance(form.fields["version"].widget, forms.HiddenInput)
    for field in ("home_goals", "away_goals"):
        assert isinstance(form.fields[field].widget, _NumericStepperWidget)
        # Required-ness is status-driven in clean().
        assert form.fields[field].required is False


def test_completed_match_only_offers_amend(stage):
    match = MatchFactory(
        stage=stage,
        status=Match.Status.COMPLETED,
        home_goals=2,
        away_goals=1,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )
    form = MatchResultForm(instance=match)
    assert {v for v, _ in form.fields["status"].choices} == {"completed"}


@pytest.mark.parametrize(
    ("post", "error_fields"),
    [
        ({"status": "completed"}, {"home_goals", "away_goals"}),
        ({"status": "forfeited", "home_goals": 0, "away_goals": 0}, {"forfeit_side"}),
        ({"status": "forfeited", "forfeit_side": "home"}, {"home_goals", "away_goals"}),
    ],
)
def test_invalid_submissions(match, post, error_fields):
    form = _bound(match, **post)
    assert not form.is_valid()
    assert error_fields <= set(form.errors)


@pytest.mark.parametrize(
    ("post", "expected"),
    [
        # No reported_by on the instance: the _post_clean override skips model invariants.
        ({"status": "completed", "home_goals": 3, "away_goals": 2}, {"home_goals": 3}),
        (
            {"status": "forfeited", "home_goals": 0, "away_goals": 0, "forfeit_side": "home"},
            {"forfeit_side": "home"},
        ),
        (
            {"status": "scheduled", "home_goals": 5, "away_goals": 2},
            {"home_goals": None, "away_goals": None},
        ),
        (
            {"status": "cancelled", "home_goals": 1, "away_goals": 1},
            {"home_goals": None, "away_goals": None},
        ),
        ({"status": "scheduled", "comment": "  hi  "}, {"comment": "hi"}),
    ],
)
def test_valid_submissions(match, post, expected):
    form = _bound(match, **post)
    assert form.is_valid(), form.errors
    for key, value in expected.items():
        assert form.cleaned_data[key] == value


def test_validation_does_not_mutate_instance_and_save_is_forbidden(match):
    form = _bound(match, status="completed", home_goals=7, away_goals=3)
    assert form.is_valid(), form.errors
    assert match.home_goals is None
    assert match.status == Match.Status.SCHEDULED
    with pytest.raises(NotImplementedError, match="compare-and-swap"):
        form.save()
