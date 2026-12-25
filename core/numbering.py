"""Natural ordering of names that carry a number ("Table 2" before "Table 10")."""

import re

from django.forms.models import ModelChoiceIterator


def natural_name_key(value):
    """Sort key for a name, or for any object with a ``name``: digit runs compare as numbers."""
    name = value.name if hasattr(value, "name") else value
    return tuple(
        (1, int(part)) if part.isdecimal() else (0, part.casefold())
        for part in re.split(r"(\d+)", name)
    )


class NaturalOrderChoices(ModelChoiceIterator):
    """A model choice field's options in natural name order instead of the queryset's."""

    def __iter__(self):
        if self.field.empty_label is not None:
            yield ("", self.field.empty_label)
        for obj in sorted(self.queryset, key=natural_name_key):
            yield self.choice(obj)


def order_choices_naturally(field) -> None:
    """List a model choice field's options in natural name order (R2 before R10). The list stays
    one of model objects, read when it is drawn (its labels and empty label as set by then)."""
    field.iterator = NaturalOrderChoices
    field.widget.choices = field.choices
