from django import forms

from core.forms.team import PinnedParentUniqueMixin
from core.models import Field
from soccer.models import FieldAvailability


class FieldForm(PinnedParentUniqueMixin, forms.ModelForm):
    """On create, pins the field to ``league`` (and its tournament).

    Edits leave ``tournament`` and ``leagues`` alone so admin-made
    multi-league fields survive a per-league edit.
    """

    pinned_field = "tournament"

    class Meta:
        model = Field
        fields = ["name", "short_name"]

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._new_in_league = league if self.instance.pk is None else None
        if self._new_in_league is not None:
            self.instance.tournament = league.tournament

    def save(self, commit=True):
        field = super().save(commit=commit)
        if commit and self._new_in_league is not None:
            field.leagues.set([self._new_in_league])
        return field


class FieldAvailabilityForm(forms.ModelForm):
    """A date outside the tournament range is a non-blocking entry in ``warnings``."""

    class Meta:
        model = FieldAvailability
        fields = ["date", "starts_at", "ends_at"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "starts_at": forms.TimeInput(attrs={"type": "time"}),
            "ends_at": forms.TimeInput(attrs={"type": "time"}),
        }

    def __init__(self, *args, field, **kwargs):
        super().__init__(*args, **kwargs)
        self.warnings: list[str] = []
        self.instance.field = field
        self._tournament = field.tournament

    def clean(self):
        cleaned = super().clean()
        self.warnings = []
        starts_at = cleaned.get("starts_at")
        ends_at = cleaned.get("ends_at")
        if starts_at and ends_at and ends_at <= starts_at:
            raise forms.ValidationError({"ends_at": "End time must be after start time."})
        date = cleaned.get("date")
        t = self._tournament
        if date and not (t.start_date <= date <= t.end_date):
            self.warnings.append(
                f"Date {date.isoformat()} is outside the tournament window "
                f"({t.start_date.isoformat()} - {t.end_date.isoformat()}). "
                "The window will still be saved."
            )
        return cleaned
