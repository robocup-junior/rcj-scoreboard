"""One field per custom qualification (#683), on the person form and the volunteer application.

Age and English, the built-ins, are the person's own ``age`` and ``english_proficiency``
fields, which those forms have already; only the custom qualifications get a field here.
"""

from django import forms
from django.utils.translation import gettext

from core.i18n import content
from core.people.qualifications import MAX_NUMBER, YES, Qualification
from core.web.widgets import PickList


def value_field(qualification: Qualification, *, reader_of=None) -> forms.Field:
    """The form field for a person's value of ``qualification``; empty means not given.
    ``reader_of``: the tournament, on a page that shows its texts in the reader's language; the
    values stay the stored level names.

    ``core.forms.role_requirements.RequirementForm`` builds a role's minimum from the same kinds,
    but the stored text differs: a person's yes is stored as ``"yes"`` (see :func:`_stored`), a
    yes/no requirement as ``""``. A change to one kind's field belongs in both."""

    def shown(field):
        if reader_of is None:
            return content.main_text(qualification, field)
        return content.shown(qualification, field, reader_of)

    name = shown("name")
    if qualification.kind == Qualification.Kind.YES_NO:
        return forms.BooleanField(required=False, label=name)
    if qualification.kind == Qualification.Kind.NUMBER:
        return forms.IntegerField(
            required=False,
            min_value=0,
            max_value=MAX_NUMBER,
            label=name,
            widget=forms.NumberInput(attrs={"data-field-short": ""}),
        )
    return forms.ChoiceField(
        required=False,
        label=name,
        choices=[
            ("", gettext("Not given")),
            *((level, shown(content.LEVEL + level)) for level in qualification.levels),
        ],
        widget=PickList(single=True, label=name),
    )


def _initial(qualification: Qualification, value: str):
    if qualification.kind == Qualification.Kind.YES_NO:
        return value == YES
    if qualification.kind == Qualification.Kind.NUMBER:
        return int(value) if value.isdecimal() else None
    return value if value in qualification.levels else ""


def _stored(qualification: Qualification, value) -> str:
    if qualification.kind == Qualification.Kind.YES_NO:
        return YES if value else ""
    return "" if value in (None, "") else str(value)


def initial_values(person) -> dict:
    """``person``'s stored custom values as the fields' initial values."""
    rows = person.qualification_values.select_related("qualification")
    return {
        f"qualification_{row.qualification_id}": _initial(row.qualification, row.value)
        for row in rows
    }


class QualificationFieldsMixin:
    """Adds ``qualification_<pk>`` per custom qualification of the tournament, filled from
    ``person``'s values unless the form's ``initial`` names it."""

    #: Set by :meth:`add_qualification_fields`; a form that never called it fails on first use.
    qualification_names: list[str]

    def add_qualification_fields(self, tournament, person=None, *, changes_only=False) -> None:
        """``changes_only``: the application form. It posts the values shown when the page opened
        alongside the edits, and names the qualifications in the reader's language."""
        self.custom_qualifications = list(tournament.qualifications.filter(person_field=""))
        stored = initial_values(person) if person is not None and person.pk else {}
        self.qualification_names = []
        for qualification in self.custom_qualifications:
            name = f"qualification_{qualification.pk}"
            self.fields[name] = value_field(
                qualification, reader_of=tournament if changes_only else None
            )
            self.fields[name].show_hidden_initial = changes_only
            if name not in self.initial and name in stored:
                self.initial[name] = stored[name]
            self.qualification_names.append(name)

    @property
    def qualification_fields(self) -> list:
        """The bound fields, for the template."""
        return [self[name] for name in self.qualification_names]

    def qualification_values(self) -> dict:
        """``{Qualification: text}`` to store (``core.people.qualification_service.save_values``),
        ``""`` where cleared. On an application, only a box that was ticked on the page
        and submitted unticked clears a yes/no granted by an organizer."""
        return {
            qualification: _stored(qualification, self.cleaned_data[name])
            for qualification, name in zip(
                self.custom_qualifications, self.qualification_names, strict=True
            )
            if not self.fields[name].show_hidden_initial or name in self.changed_data
        }
