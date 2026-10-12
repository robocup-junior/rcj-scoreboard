from django import forms

from core.models import Team


class PinnedParentUniqueMixin:
    """Run unique checks with the view-pinned parent FK in scope.

    The parent (``pinned_field``) is set on ``self.instance`` by the view,
    not exposed as a form field (a hidden field would be tamperable), so
    Django's default exclusions would skip the ``(parent, name)``-style
    constraints and let duplicates reach the DB as an IntegrityError.
    """

    pinned_field: str

    def validate_unique(self):
        exclude = self._get_validation_exclusions()
        exclude.discard(self.pinned_field)
        for check in (self.instance.validate_unique, self.instance.validate_constraints):
            try:
                check(exclude=exclude)
            except forms.ValidationError as e:
                self._update_errors(e)


class TeamForm(PinnedParentUniqueMixin, forms.ModelForm):
    pinned_field = "league"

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


class CsvUploadForm(forms.Form):
    """Validates the upload only; the row cap is enforced by ``core.csv_import.read_csv``."""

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
