"""Unit tests for the match-result ModelForm and its stepper widget."""

import pytest
from django import forms
from django.utils import timezone as tz

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.forms import MatchResultForm, _NumericStepperWidget
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _build_match(status=Match.Status.SCHEDULED, **kwargs):
    """Return a persisted Match in ``status`` with home/away teams set."""
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=status,
        **kwargs,
    )


class TestNumericStepperWidget:
    def test_widget_sets_numeric_inputmode_and_min(self):
        widget = _NumericStepperWidget()
        attrs = widget.build_attrs({})
        assert attrs["inputmode"] == "numeric"
        assert attrs["min"] == "0"
        assert "match-stepper-input" in attrs["class"]


class TestMatchResultFormInit:
    def test_status_choices_limited_to_allowed_transitions_from_scheduled(self):
        match = _build_match(status=Match.Status.SCHEDULED)
        form = MatchResultForm(instance=match)
        values = {value for value, _label in form.fields["status"].choices}
        # Allowed from scheduled: scheduled (identity), completed, forfeited,
        # cancelled. withdrawn_forfeit is excluded (auto-only).
        assert values == {"scheduled", "completed", "forfeited", "cancelled"}

    def test_status_choices_limited_to_amend_from_completed(self):
        match = _build_match(
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            reported_by=UserFactory(),
            reported_at=tz.now(),
        )
        form = MatchResultForm(instance=match)
        values = {value for value, _label in form.fields["status"].choices}
        assert values == {"completed"}

    def test_hidden_version_matches_instance(self):
        match = _build_match()
        form = MatchResultForm(instance=match)
        assert form.fields["version"].initial == match.version
        widget = form.fields["version"].widget
        assert isinstance(widget, forms.HiddenInput)

    def test_goals_widgets_are_stepper(self):
        match = _build_match()
        form = MatchResultForm(instance=match)
        assert isinstance(form.fields["home_goals"].widget, _NumericStepperWidget)
        assert isinstance(form.fields["away_goals"].widget, _NumericStepperWidget)

    def test_goals_are_optional_at_form_level(self):
        match = _build_match()
        form = MatchResultForm(instance=match)
        # Required-ness is dynamic (status-driven in clean()); at the
        # field level both are optional so "scheduled" / "cancelled"
        # submits don't spuriously reject a blank input.
        assert form.fields["home_goals"].required is False
        assert form.fields["away_goals"].required is False
