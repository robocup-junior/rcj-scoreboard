"""Match-result edit form."""

from __future__ import annotations

from django import forms

from soccer.models import Match


class _NumericStepperWidget(forms.NumberInput):
    """Number input carrying the class/inputmode hooks the +/- stepper JS enhances."""

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs.setdefault("inputmode", "numeric")
        attrs.setdefault("min", "0")
        attrs["class"] = f"{attrs.get('class', '')} match-stepper-input".strip()
        return attrs


class MatchResultForm(forms.ModelForm):
    """Validates a result submission; the view builds the CAS payload from ``cleaned_data``.

    ``save()`` is unsupported (the write is a version-checked ``update()``), and the
    ModelForm ``_post_clean`` is skipped so the instance stays unmutated and model
    invariants run against the full CAS payload instead of the bare form data.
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

    def __init__(self, *args, strict_choices=True, **kwargs):
        super().__init__(*args, **kwargs)
        instance: Match = self.instance
        if strict_choices:
            allowed = Match.allowed_next_statuses(instance.status)
        else:
            # keep_mine retry: the state machine is enforced by shadow validation instead.
            allowed = set(Match.Status)
        allowed -= {Match.Status.WITHDRAWN_FORFEIT}
        self.fields["status"].choices = [(s.value, s.label) for s in Match.Status if s in allowed]
        self.fields["home_goals"].required = False
        self.fields["away_goals"].required = False
        self.fields["version"].initial = instance.version

    def _post_clean(self):
        pass

    def save(self, commit=True):
        raise NotImplementedError(
            "MatchResultForm does not support save(); the view runs a "
            "compare-and-swap via Match.objects.filter(pk, version=v).update()."
        )

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        if status in (Match.Status.COMPLETED, Match.Status.FORFEITED):
            for field in ("home_goals", "away_goals"):
                if cleaned.get(field) is None:
                    self.add_error(field, "Required for this status.")
        if status == Match.Status.FORFEITED and not cleaned.get("forfeit_side"):
            self.add_error("forfeit_side", "Choose which team forfeited.")
        if status in (Match.Status.SCHEDULED, Match.Status.CANCELLED):
            cleaned["home_goals"] = None
            cleaned["away_goals"] = None
        if cleaned.get("comment") is not None:
            cleaned["comment"] = cleaned["comment"].strip()
        return cleaned
