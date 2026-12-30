"""The dietary requirements and "Special requirements" fields (Shape 6), on the profile, the
volunteer form and the staff's person form while the tournament asks for them
(``Tournament.asks_dietary``). Only the organizers, the LOC and those who manage all volunteers see
what was stated; the caterer page counts the dietary requirements without names
(``core.people.onsite.catering_counts``) and never shows the special requirements.

The text box (``dietary_note``) names everything: what is ticked in the list, then the volunteer's
own entries, separated by commas (static/js/dietary.js keeps the list and the box alike). Stored,
the ticks are ``Person.dietary`` and only the own entries are ``Person.dietary_note``.
"""

from django import forms
from django.utils.translation import gettext as _
from django.utils.translation import override

from core.people.models import Person
from core.people.onsite import dietary_entries
from core.web.widgets import PickList

DIETARY_FIELDS = ("dietary", "dietary_note", "other_limitations")
#: The box holds the names of the ticks besides the own entries, which have the column's length.
TEXT_MAX = 400


def dietary_section_present(form) -> bool:
    """An empty multi-select posts nothing, but even a blank note posts its name.
    Neither key is present on a page opened before the tournament enabled the questions.
    """
    return not form.is_bound or any(form.add_prefix(name) in form.data for name in DIETARY_FIELDS)


def dietary_fields(*, own: bool) -> dict:
    """The fields, worded for the volunteer (``own``) or for the staff editing them."""
    return {
        "dietary": forms.MultipleChoiceField(
            required=False,
            choices=Person.Diet.choices,
            label=_("Dietary requirements"),
            widget=PickList(rows=8),
            help_text=(
                _(
                    "Pick every one that applies, so the catering can plan. Only the organizers, "
                    "the local organizing committee and those who manage all volunteers see it; "
                    "the caterer gets counts without names.",
                )
                if own
                else "Only the organizers, the local organizing "  # not translated
                "committee and those who manage all volunteers see these."
            ),
        ),
        "dietary_note": forms.CharField(
            required=False,
            max_length=TEXT_MAX,
            label=(
                _("Anything else about your diet?")
                if own
                else "Dietary requirements as text"  # not translated
            ),
            widget=forms.Textarea(attrs={"rows": 2, "data-dietary-text": ""}),
            help_text=(
                _(
                    "What you pick above appears here. Add anything that is not in the list, "
                    "separated by commas. While we try our best, we cannot guarantee that every "
                    "dietary restriction can be met."
                )
                if own
                else "The picks, then their own entries, separated by commas."  # not translated
            ),
        ),
        "other_limitations": Person._meta.get_field("other_limitations").formfield(
            label=_("Special requirements"),
            widget=forms.Textarea(attrs={"rows": 3}),
            help_text=(
                _(
                    "Let us know what you need to take part, for example with mobility, hearing or "
                    "vision, or anything else we should be aware of. Only the organizers, the "
                    "local organizing committee and those who manage all volunteers see it."
                )
                if own
                else "Never shown to the caterer."  # not translated
            ),
        ),
    }


def _named() -> dict[str, str]:
    """Each requirement's value by its name, in the reader's language and in English."""
    names = {str(label).casefold(): value for value, label in Person.Diet.choices}
    with override("en"):
        return {str(label).casefold(): value for value, label in Person.Diet.choices} | names


def fill_dietary_text(form) -> None:
    """Start the box from the ticks and the own entries of ``form.initial``. An entry that names
    a requirement without its tick stays in the box, so the next save ticks it."""
    picked, named = form.initial.get("dietary") or [], _named()
    labels = [str(label) for value, label in Person.Diet.choices if value in picked]
    own = [
        entry
        for entry in dietary_entries(form.initial.get("dietary_note"))
        if named.get(entry.casefold()) not in picked
    ]
    form.initial["dietary_note"] = ", ".join(labels + own)


def clean_dietary(form, cleaned) -> None:
    """Split the box: a requirement named in it counts as ticked, the rest are own entries. A
    tick taken away without the script leaves its name in the box: the tick decides."""
    if "dietary" not in cleaned or "dietary_note" not in cleaned:
        return
    named, ticked = _named(), set(cleaned["dietary"])
    untick = set(form.initial.get("dietary") or []) - ticked
    own = []
    for entry in dietary_entries(cleaned["dietary_note"]):
        value = named.get(entry.casefold())
        if value is None:
            own.append(entry)
        elif value not in untick:
            ticked.add(value)
    note = ", ".join(own)
    limit = Person._meta.get_field("dietary_note").max_length
    if len(note) > limit:
        form.add_error(
            "dietary_note",
            _("Your own entries may have at most %(limit)d characters.") % {"limit": limit},
        )
        return
    cleaned["dietary"] = [value for value in Person.Diet.values if value in ticked]
    cleaned["dietary_note"] = note
