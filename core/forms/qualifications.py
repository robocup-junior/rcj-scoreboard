"""The Qualifications page's form (#683). A person's values: ``core.forms.qualification_fields``."""

from django import forms

from core.forms.volunteer import _TournamentPinnedForm
from core.people.qualifications import Qualification
from core.web.widgets import PickList


class QualificationForm(_TournamentPinnedForm):
    """A custom qualification. Its kind is fixed once it exists: the values people hold and
    the roles' minimums only make sense in the kind they were given in."""

    levels = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text=(
            "For levels only: one level per line, lowest first. Renaming or removing a level "
            "clears the values and role minimums that named it."
        ),
    )

    class Meta:
        model = Qualification
        fields = ["name", "kind", "levels", "position"]
        widgets = {"kind": PickList(single=True, label="Kind")}

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self.initial["levels"] = "\n".join(self.instance.levels or [])
        if self.instance.pk:
            self.fields["kind"].disabled = True
            self.fields["kind"].help_text = "To change the kind, delete it and add it again."

    def clean_levels(self) -> list[str]:
        levels = [line.strip() for line in self.cleaned_data["levels"].splitlines()]
        levels = [level for level in levels if level]
        limit = Qualification._meta.get_field("name").max_length
        if any(len(level) > limit for level in levels):
            raise forms.ValidationError(f"A level has {limit} characters at most.")
        if len({level.casefold() for level in levels}) != len(levels):
            raise forms.ValidationError("Each level must appear once.")
        return levels
