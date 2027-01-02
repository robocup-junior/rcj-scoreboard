"""The Qualifications page's form (#683). A person's values: ``core.forms.qualification_fields``."""

from django import forms
from django.utils.translation import gettext_lazy as _

from core.forms.translations import Text, TranslationsMixin
from core.forms.volunteer import _TournamentPinnedForm
from core.i18n import content
from core.people.qualifications import Qualification
from core.web.widgets import PickList

_LEVEL_LENGTH = Qualification._meta.get_field("name").max_length


class LevelForm(forms.Form):
    """One level row. ``key`` is the level's stored name, empty on a new row: a row whose name
    is edited renames that level, so the values and minimums naming it follow."""

    key = forms.CharField(required=False, widget=forms.HiddenInput)
    name = forms.CharField(required=False, max_length=_LEVEL_LENGTH, label=_("Level"))


class QualificationForm(TranslationsMixin, _TournamentPinnedForm):
    """A custom qualification. Its kind is fixed once it exists: the values people hold and
    the roles' minimums only make sense in the kind they were given in.

    Its levels are rows (``level_rows``, prefix ``level``): one per level, lowest first, plus a
    few empty ones for new levels. Once valid, ``renames`` maps a renamed level's old name to
    its new one and ``removed`` holds the old levels removed (Remove ticked or name emptied)."""

    translated_fields = ("name",)
    # The fields of the levels' translations are numbered, so the levels must be the page's.
    token_extra_fields = (*TranslationsMixin.token_extra_fields, "levels")

    class Meta:
        model = Qualification
        fields = ["name", "kind", "position"]
        labels = {"name": _("Name"), "kind": _("Kind"), "position": _("Position")}
        widgets = {"kind": PickList(single=True, label=_("Kind"))}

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
            self.fields["kind"].help_text = _("To change the kind, delete it and add it again.")
        self.add_translations(tournament)

    def texts_to_translate(self):
        """The name and the levels it has now; a level added here is translated after the save."""
        levels = [
            Text(f"level{index}", content.LEVEL + level, level, _LEVEL_LENGTH, forms.TextInput())
            for index, level in enumerate(self.old_levels)
        ]
        return super().texts_to_translate() + levels

    def stored_field(self, field):
        if not field.startswith(content.LEVEL):
            return field
        level = field.removeprefix(content.LEVEL)
        return None if level in self.removed else content.LEVEL + self.renames.get(level, level)

    def merged_translations(self, obj=None):
        # A renamed level takes its translations along, before the posted ones are read.
        self.instance.translations = {
            language: {
                stored: entry
                for field, entry in texts.items()
                if (stored := self.stored_field(field)) is not None
            }
            for language, texts in self.instance.translations.items()
        }
        return super().merged_translations(obj)

    def clean(self):
        cleaned = super().clean()
        if not self.level_rows.is_valid():
            raise forms.ValidationError(_("Check the levels below."))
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
        levels = [row[-1] for row in sorted(kept)]
        if len({level.casefold() for level in levels}) != len(levels):
            raise forms.ValidationError(_("Each level must appear once."))
        self.instance.levels = levels
        self.removed = set(self.old_levels) - set(renames)
        self.renames = {old: new for old, new in renames.items() if old != new}
        return cleaned
