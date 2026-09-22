from django import forms

from core.models import Team


class TeamForm(forms.ModelForm):
    """Create or edit a team (same shape for both).

    ``league`` is passed by the view as a constructor kwarg, not as
    a form field: a hidden field would be tamperable via devtools,
    and view-level assignment is the authoritative boundary. Pinning
    league on ``self.instance`` at ``__init__`` time — before any
    validation runs — lets Django's stock ``validate_unique`` include
    ``(league, name)`` and ``(league, start_number)`` in its checks,
    so collisions surface as field-level form errors instead of
    IntegrityError at save-time.

    Views must pass ``league=...``. UpdateView also passes it even
    though ``instance`` already carries a league — re-assigning the
    same FK is a no-op and keeps the view layer uniform.
    """

    class Meta:
        model = Team
        fields = [
            "name",
            "country",
            "start_number",
            "seed",
            "mentor_name",
            "mentor_email",
            "members",
        ]
        widgets = {
            "members": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        if league is not None:
            self.instance.league = league

    def validate_unique(self):
        # ``league`` is pinned on ``self.instance`` by ``__init__``,
        # but Django's default exclusion logic
        # (``BaseModelForm._get_validation_exclusions``) excludes any
        # field not present in ``self.fields`` — which would drop
        # ``league`` from the exclusion-aware unique checks and
        # disable the ``(league, name)`` /
        # ``(league, start_number)`` uniqueness constraints at form
        # time. Re-run validation with ``league`` back in scope so
        # those constraints surface as form errors instead of
        # IntegrityError at save-time.
        exclude = self._get_validation_exclusions()
        exclude.discard("league")
        try:
            self.instance.validate_unique(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)
        try:
            self.instance.validate_constraints(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)


class TeamImportUploadForm(forms.Form):
    """CSV upload for bulk team import.

    Plain Form (not ModelForm) — the preview/confirm flow writes Team
    rows itself; this form only validates the upload. The row-count
    cap is enforced in core.csv_import.parse_teams_csv, not here, since
    the form has no parse step.
    """

    csv_file = forms.FileField(
        label="CSV file",
        help_text="UTF-8 CSV with a header row. Max 1 MB, 500 rows.",
    )

    def clean_csv_file(self):
        f = self.cleaned_data["csv_file"]
        if f.size > 1024 * 1024:
            raise forms.ValidationError(
                "File too large (max 1 MB). Got %(size)s bytes.",
                params={"size": f.size},
            )
        return f
