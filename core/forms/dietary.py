"""The dietary requirements fields (Shape 6), on the volunteer form and the staff's person form
while the tournament asks for them (``Tournament.asks_dietary``). Only the organizers and those
who manage the volunteers see what was stated; the caterer page counts them without names
(``core.people.onsite.catering_counts``)."""

from django import forms
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from core.people.models import Person
from core.web.widgets import PickList

DIETARY_FIELDS = ("dietary", "dietary_note")


def dietary_section_present(form) -> bool:
    """An empty multi-select posts nothing, but even a blank note posts its name.
    Neither key is present on a page opened before the tournament enabled the questions.
    """
    return not form.is_bound or any(form.add_prefix(name) in form.data for name in DIETARY_FIELDS)


def dietary_fields(*, own: bool) -> dict:
    """The two fields, worded for the volunteer (``own``) or for the staff editing them."""
    return {
        "dietary": forms.MultipleChoiceField(
            required=False,
            choices=Person.Diet.choices,
            label=_("Dietary requirements"),
            widget=PickList(rows=8),
            help_text=(
                pgettext(
                    "consent",
                    "Pick every one that applies, so the catering can plan. Only the organizers "
                    "and those who manage the volunteers see it; the caterer gets counts without "
                    "names.",
                )
                if own
                else "Only the organizers and those who manage "  # not translated
                "the volunteers see these."
            ),
        ),
        "dietary_note": Person._meta.get_field("dietary_note").formfield(
            label=_("Other dietary requirements"),
            help_text=_("Anything else the kitchen should know.") if own else "",
        ),
    }
