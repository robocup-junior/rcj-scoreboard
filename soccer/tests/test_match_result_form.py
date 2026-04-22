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


class TestMatchResultFormClean:
    def _bound(self, match, **post):
        data = {
            "version": match.version,
            "status": post.pop("status", match.status),
            "home_goals": post.pop("home_goals", ""),
            "away_goals": post.pop("away_goals", ""),
            "forfeit_side": post.pop("forfeit_side", ""),
            "comment": post.pop("comment", ""),
        }
        data.update(post)
        return MatchResultForm(data, instance=match)

    def test_completed_requires_both_goals(self):
        match = _build_match()
        form = self._bound(match, status="completed")
        assert not form.is_valid()
        assert "home_goals" in form.errors
        assert "away_goals" in form.errors

    def test_completed_with_goals_is_valid(self):
        match = _build_match()
        form = self._bound(match, status="completed", home_goals=3, away_goals=2)
        assert form.is_valid(), form.errors

    def test_forfeited_requires_side(self):
        match = _build_match()
        form = self._bound(match, status="forfeited", home_goals=0, away_goals=0)
        assert not form.is_valid()
        assert "forfeit_side" in form.errors

    def test_forfeited_with_side_and_goals_is_valid(self):
        match = _build_match()
        form = self._bound(
            match,
            status="forfeited",
            home_goals=0,
            away_goals=0,
            forfeit_side="home",
        )
        assert form.is_valid(), form.errors

    def test_forfeited_without_goals_errors(self):
        match = _build_match()
        form = self._bound(match, status="forfeited", forfeit_side="home")
        assert not form.is_valid()
        assert "home_goals" in form.errors
        assert "away_goals" in form.errors

    def test_scheduled_nulls_goal_fields(self):
        match = _build_match()
        form = self._bound(match, status="scheduled", home_goals=5, away_goals=2)
        assert form.is_valid(), form.errors
        # Spec: scheduled means clean slate; clean() nulls out goals
        # so the view's payload builder does not try to write them.
        assert form.cleaned_data["home_goals"] is None
        assert form.cleaned_data["away_goals"] is None

    def test_cancelled_nulls_goal_fields(self):
        match = _build_match()
        form = self._bound(match, status="cancelled", home_goals=1, away_goals=1)
        assert form.is_valid(), form.errors
        assert form.cleaned_data["home_goals"] is None
        assert form.cleaned_data["away_goals"] is None

    def test_comment_whitespace_stripped(self):
        match = _build_match()
        form = self._bound(match, status="scheduled", comment="  hi  ")
        assert form.is_valid(), form.errors
        assert form.cleaned_data["comment"] == "hi"

    def test_is_valid_does_not_require_model_invariants_like_reported_by(self):
        """Pin the _post_clean override: the form can validate a
        status=completed submission without reported_by/reported_at,
        because the view sets those fields on the CAS payload — not
        the form. If this test fails, the _post_clean override was
        removed and the form regressed to ModelForm's default
        behaviour.
        """
        match = _build_match()  # scheduled, no reported_by
        form = self._bound(match, status="completed", home_goals=2, away_goals=1)
        assert form.is_valid(), form.errors

    def test_post_clean_does_not_mutate_instance(self):
        """Pin: form._post_clean must not copy cleaned_data onto
        form.instance. The view's shadow-instance defence-in-depth
        relies on form.instance staying in its persisted state until
        the CAS payload is built.
        """
        match = _build_match()
        original_goals = match.home_goals  # probably None
        original_status = match.status
        form = MatchResultForm(
            {
                "version": match.version,
                "status": "completed",
                "home_goals": 7,
                "away_goals": 3,
                "forfeit_side": "",
                "comment": "",
            },
            instance=match,
        )
        assert form.is_valid(), form.errors
        # After is_valid(), instance must NOT have been mutated.
        assert match.home_goals == original_goals
        assert match.status == original_status

    def test_save_is_forbidden(self):
        match = _build_match()
        form = self._bound(match, status="completed", home_goals=2, away_goals=1)
        assert form.is_valid()
        with pytest.raises(NotImplementedError, match="compare-and-swap"):
            form.save()
