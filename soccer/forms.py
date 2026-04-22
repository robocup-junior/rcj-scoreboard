"""Forms for the soccer app — starting with the match-result edit form (#27)."""

from __future__ import annotations

from django import forms

from soccer.models import Match


class _NumericStepperWidget(forms.NumberInput):
    """``<input type="number">`` styled for a +/- stepper on mobile.

    The sibling +/- buttons are emitted by the template (not the widget)
    so that a ``match_edit.html`` consumer can position them in a
    Bootstrap input-group without fighting widget output. The widget's
    only job is to guarantee the CSS hook the JS enhancer selects on
    and the mobile-keyboard hint.
    """

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs.setdefault("inputmode", "numeric")
        attrs.setdefault("min", "0")
        existing = attrs.get("class", "")
        attrs["class"] = f"{existing} match-stepper-input".strip()
        return attrs


class MatchResultForm(forms.ModelForm):
    """Editor-facing form for entering a match result.

    Exposes only the allowed next-statuses per spec §5.2 (minus
    ``withdrawn_forfeit`` which is auto-only). Goals are form-level
    optional; status-driven required-ness is enforced in ``clean``.
    The ``version`` hidden field carries the optimistic-lock cookie —
    the view reads it before attempting the CAS update.

    This form does NOT call ``save()`` — ``.save()`` bumps version via
    the ORM path, which the view cannot use (CAS must go through
    ``filter(pk, version=v).update(...)``). Callers read
    ``form.cleaned_data`` and build the update payload themselves.
    """

    forfeit_side = forms.ChoiceField(
        choices=[
            ("home", "Home forfeits (home 0 : away gets points_win)"),
            ("away", "Away forfeits (home gets points_win : away 0)"),
        ],
        required=False,
        widget=forms.RadioSelect,
    )
    version = forms.IntegerField(widget=forms.HiddenInput, min_value=0)

    class Meta:
        model = Match
        fields = ["home_goals", "away_goals", "status", "comment"]
        widgets = {
            "home_goals": _NumericStepperWidget(),
            "away_goals": _NumericStepperWidget(),
            "comment": forms.Textarea(attrs={"rows": 3, "maxlength": 2000}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance: Match = self.instance
        allowed = Match.allowed_next_statuses(instance.status) - {
            Match.Status.WITHDRAWN_FORFEIT,
        }
        # Preserve Match.Status enum order for stable UI rendering.
        ordered = [s for s in Match.Status if s in allowed]
        self.fields["status"].choices = [(s.value, s.label) for s in ordered]
        self.fields["home_goals"].required = False
        self.fields["away_goals"].required = False
        self.fields["version"].initial = instance.version
