"""Forms for the soccer app — starting with the match-result edit form (#27)."""

from __future__ import annotations

from django import forms
from django.forms.models import construct_instance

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

    This form deliberately skips ``instance.full_clean()``
    (see :meth:`_post_clean`) because model-level invariants that
    depend on view-set fields (``reported_by``, ``reported_at``) must
    run against the CAS payload, not the form submission.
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

    def _post_clean(self):
        """Skip ModelForm's default ``instance.full_clean()`` call.

        The inherited behaviour copies ``cleaned_data`` onto
        ``self.instance`` (via ``construct_instance``) and then runs
        ``Match.full_clean()``. That would invoke
        ``Match._validation_errors`` (soccer/models.py), which
        enforces invariants like ``reported_by`` and ``reported_at``
        being set on completed/forfeited rows. Those fields are set
        by the *view* immediately before the CAS update, not by the
        form — so full_clean would spuriously reject an otherwise
        valid submission. The view's shadow-instance validation
        (see :meth:`MatchEditView.post`, added in Task 6) is the
        authoritative check.

        We keep the ``construct_instance`` call so ``self.instance``
        still reflects the cleaned values for downstream code that
        reads it.
        """
        opts = self._meta
        try:
            self.instance = construct_instance(self, self.instance, opts.fields, opts.exclude)
        except forms.ValidationError as e:
            self._update_errors(e)

    def save(self, commit=True):
        raise NotImplementedError(
            "MatchResultForm does not support save(); the view runs a "
            "compare-and-swap via Match.objects.filter(pk, version=v).update() "
            "per spec §10.5."
        )

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        hg = cleaned.get("home_goals")
        ag = cleaned.get("away_goals")

        if status in (Match.Status.COMPLETED, Match.Status.FORFEITED):
            if hg is None:
                self.add_error("home_goals", "Required for this status.")
            if ag is None:
                self.add_error("away_goals", "Required for this status.")

        if status == Match.Status.FORFEITED and not cleaned.get("forfeit_side"):
            self.add_error("forfeit_side", "Choose which team forfeited.")

        if status in (Match.Status.SCHEDULED, Match.Status.CANCELLED):
            # Null these out so the view does not try to write them.
            # ``add_error`` is not needed — scheduled/cancelled inputs
            # that came in with goals were just UI leftovers.
            cleaned["home_goals"] = None
            cleaned["away_goals"] = None

        comment = cleaned.get("comment")
        if comment is not None:
            cleaned["comment"] = comment.strip()

        return cleaned
