import pytest
from django import forms

from soccer.forms import MatchResultForm, _NumericStepperWidget
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.facets import facet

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


def facet_stepper_widget_attrs():
    attrs = _NumericStepperWidget().build_attrs({})
    assert attrs["inputmode"] == "numeric"
    assert attrs["min"] == "0"
    assert "match-stepper-input" in attrs["class"]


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


def facet_invalid_submissions(match, post, error_fields):
    form = _bound(match, **post)
    assert not form.is_valid()
    assert error_fields <= set(form.errors)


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


def facet_forfeit_choices_name_teams_and_the_league_points(match):
    match.stage.league.points_win = 5
    labels = dict(MatchResultForm(instance=match).fields["forfeit_side"].choices)
    home, away = match.home_team.name, match.away_team.name
    assert labels["home"] == f"{home} forfeits: {away} gets 5 points, {home} 0"
    assert labels["away"] == f"{away} forfeits: {home} gets 5 points, {away} 0"


@pytest.mark.django_db
def test_scenarios(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request) as get:  # stepper_widget_attrs
        facet_stepper_widget_attrs()
    with facet(request) as get:  # unbound_form_fields
        facet_unbound_form_fields(match=get("match"))
    with facet(request) as get:  # invalid_submissions
        facet_invalid_submissions(
            match=get("match"),
            post={"status": "forfeited", "home_goals": 0, "away_goals": 0},
            error_fields={"forfeit_side"},
        )
    with facet(request) as get:  # valid_submissions
        facet_valid_submissions(
            match=get("match"),
            post={"status": "scheduled", "comment": "  hi  "},
            expected={"comment": "hi"},
        )
    with facet(request) as get:  # validation_does_not_mutate_instance_and_save_is_forbidden
        facet_validation_does_not_mutate_instance_and_save_is_forbidden(match=get("match"))
    with facet(request) as get:  # forfeit_choices_name_teams_and_the_league_points
        facet_forfeit_choices_name_teams_and_the_league_points(match=get("match"))
