"""A role's requirements on its form (#683): one row per qualification of the tournament.

The rows are fixed (every qualification, in its order), so the formset needs no add-row
script and no management form in the request. Each row is named by its qualification's id, not
its place, so a qualification added or deleted while the form is open moves no minimum to another
row. A row left empty asks for nothing; saving writes, changes or deletes one
:class:`~core.people.qualifications.RoleRequirement` per role and row.
"""

from django import forms
from django.forms.formsets import INITIAL_FORM_COUNT, TOTAL_FORM_COUNT, ManagementForm

from core.models import Person, Qualification, RoleRequirement
from core.people.qualifications import MAX_NUMBER
from core.web.widgets import PickList


def _age_validators():
    return Person._meta.get_field("age").validators


class RequirementForm(forms.Form):
    """The minimum one role asks for one qualification (the field fits its kind)."""

    def __init__(self, *args, qualification, **kwargs):
        super().__init__(*args, **kwargs)
        self.qualification = qualification
        name = qualification.name
        if qualification.kind == Qualification.Kind.YES_NO:
            field = forms.BooleanField(required=False, label=f"{name}: required")
        elif qualification.kind == Qualification.Kind.NUMBER:
            builtin_age = qualification.person_field == Qualification.PersonField.AGE
            field = forms.IntegerField(
                required=False,
                min_value=None if builtin_age else 0,
                max_value=None if builtin_age else MAX_NUMBER,
                validators=_age_validators() if builtin_age else (),
                label=f"{name}: at least",
                help_text="Empty: no requirement.",
            )
        else:
            field = forms.ChoiceField(
                required=False,
                label=f"{name}: at least",
                choices=[
                    ("", "No requirement"),
                    *((level, level) for level in qualification.levels),
                ],
                widget=PickList(single=True, label=f"{name}: at least"),
            )
        self.fields["minimum"] = field

    def minimum(self) -> str | None:
        """The minimum to store (``""`` for a yes/no), or ``None`` for no requirement."""
        value = self.cleaned_data.get("minimum")
        if self.qualification.kind == Qualification.Kind.YES_NO:
            return "" if value else None
        if value in (None, ""):
            return None
        return str(value)


class BaseRequirementFormSet(forms.BaseFormSet):
    """``qualifications``: the tournament's, in order; ``role``: the role edited, or ``None`` on
    create (its current minimums fill the rows)."""

    def __init__(self, *args, qualifications, role=None, **kwargs):
        self.qualifications = list(qualifications)
        current = {}
        if role is not None:
            current = {r.qualification_id: r.minimum for r in role.requirements.all()}
        initial = []
        for qualification in self.qualifications:
            minimum = current.get(qualification.pk)
            if qualification.kind == Qualification.Kind.YES_NO:
                initial.append({"minimum": minimum is not None})
            else:
                initial.append({"minimum": minimum or ""})
        kwargs.setdefault("prefix", "req")
        super().__init__(*args, initial=initial, **kwargs)

    @property
    def management_form(self):
        """Always the fixed counts: the rows come from the qualifications, not the request."""
        count = len(self.qualifications)
        form = ManagementForm(
            {
                f"{self.prefix}-{TOTAL_FORM_COUNT}": count,
                f"{self.prefix}-{INITIAL_FORM_COUNT}": count,
            },
            auto_id=self.auto_id,
            prefix=self.prefix,
            renderer=self.renderer,
        )
        form.full_clean()
        return form

    def total_form_count(self):
        return len(self.qualifications)

    def initial_form_count(self):
        return len(self.qualifications)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        qualification = self.qualifications[index]
        kwargs["qualification"] = qualification
        kwargs["prefix"] = self.add_prefix(qualification.pk)
        return kwargs

    def save(self, roles) -> None:
        """Store each row on every role of ``roles`` (a create may make one per league)."""
        for role in roles:
            current = {r.qualification_id: r for r in role.requirements.all()}
            for form in self.forms:
                minimum = form.minimum()
                row = current.get(form.qualification.pk)
                if minimum is None:
                    if row is not None:
                        row.delete()
                elif row is None:
                    RoleRequirement.objects.create(
                        role=role, qualification=form.qualification, minimum=minimum
                    )
                elif row.minimum != minimum:
                    row.minimum = minimum
                    row.save(update_fields=["minimum"])


RequirementFormSet = forms.formset_factory(RequirementForm, formset=BaseRequirementFormSet, extra=0)
