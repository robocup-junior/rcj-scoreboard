"""The field that asks which languages somebody speaks."""

from django import forms
from django.utils.translation import gettext as _

from core.people.models import Person
from core.people.spoken import as_codes, join_languages, language_choices, split_languages


class SpokenLanguagesField(forms.MultipleChoiceField):
    """Languages picked by name and stored as codes (``core.people.spoken``)."""

    def __init__(self, **kwargs):
        super().__init__(choices=language_choices, **kwargs)

    def offer_stored(self, value) -> None:
        """Offer the entries of ``value`` that are not in the list too, so they still show."""
        listed = language_choices()
        codes = {code for code, _name in listed}
        extra = [entry for entry in self.prepare_value(value) if entry not in codes]
        self.choices = [*listed, *((entry, entry) for entry in extra)]

    def prepare_value(self, value) -> list[str]:
        return split_languages(value) if isinstance(value, str) else as_codes(value or [])

    def has_changed(self, initial, data) -> bool:
        return super().has_changed(self.prepare_value(initial), self.prepare_value(data))

    def clean(self, value) -> str:
        stored = join_languages(super().clean(self.prepare_value(value)))
        limit = Person._meta.get_field("languages").max_length
        if len(stored) > limit:
            raise forms.ValidationError(
                _("Pick fewer languages (%(limit)s characters at most).") % {"limit": limit}
            )
        return stored
