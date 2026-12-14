"""The Qualifications page's form (#683). A person's values: ``core.forms.qualification_fields``."""

from django import forms

from core.forms.volunteer import _TournamentPinnedForm
from core.people.qualifications import Qualification
from core.web.widgets import PickList

_LEVEL_LENGTH = Qualification._meta.get_field("name").max_length


class LevelForm(forms.Form):
    """One level row. ``key`` is the level's stored name, empty on a new row: a row whose name
    is edited renames that level, so the values and minimums naming it follow."""

    key = forms.CharField(required=False, widget=forms.HiddenInput)
    name = forms.CharField(required=False, max_length=_LEVEL_LENGTH, label="Level")


class QualificationForm(_TournamentPinnedForm):
    """A custom qualification. Its kind is fixed once it exists: the values people hold and
    the roles' minimums only make sense in the kind they were given in.

    Its levels are rows (``level_rows``, prefix ``level``): one per level, lowest first, plus a
    few empty ones for new levels. Once valid, ``renames`` maps a renamed level's old name to
    its new one and ``removed`` holds the old levels removed (Remove ticked or name emptied)."""

    class Meta:
        model = Qualification
        fields = ["name", "kind", "position"]
        widgets = {"kind": PickList(single=True, label="Kind")}

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self.old_levels = list(self.instance.levels or [])
        rows = forms.formset_factory(
            LevelForm,
            extra=3 if self.old_levels else 6,
            can_order=True,
            can_delete=True,
            can_delete_extra=False,
        )
        self.level_rows = rows(
            self.data if self.is_bound else None,
            prefix="level",
            initial=[{"key": level, "name": level} for level in self.old_levels],
        )
        self.renames: dict[str, str] = {}
        self.removed: set[str] = set()
        if self.instance.pk:
            self.fields["kind"].disabled = True
            self.fields["kind"].help_text = "To change the kind, delete it and add it again."

    def clean(self):
        cleaned = super().clean()
        if not self.level_rows.is_valid():
            raise forms.ValidationError("Check the levels below.")
        kept, renames = [], {}
        for index, row in enumerate(self.level_rows.forms):
            data = row.cleaned_data
            key, name, order = data.get("key", ""), data.get("name", "").strip(), data.get("ORDER")
            if key not in self.old_levels or key in renames:
                key = ""  # a new row, or a second row claiming the same level
            if data.get("DELETE") or not name:
                continue
            kept.append((order is None, order or 0, index, name))
            if key:
                renames[key] = name
        levels = [name for *_, name in sorted(kept)]
        if len({level.casefold() for level in levels}) != len(levels):
            raise forms.ValidationError("Each level must appear once.")
        self.instance.levels = levels
        self.removed = set(self.old_levels) - set(renames)
        self.renames = {old: new for old, new in renames.items() if old != new}
        return cleaned
