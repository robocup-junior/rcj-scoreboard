"""A role's requirements on its form (#683): one row per qualification of the tournament.

The rows are fixed (every qualification, in its order), so there is no add-row script and no
management form. Each row is named by its qualification's id, not its place, so a qualification
added or deleted while the form is open moves no minimum to another row. A row left empty asks
for nothing; saving writes, changes or deletes one
:class:`~core.people.qualifications.RoleRequirement` per role and row.
"""

from django import forms
from django.utils.translation import gettext as _

from core.models import Person, Qualification, RoleRequirement
from core.people.qualifications import MAX_NUMBER
from core.web.widgets import PickList


class RequirementForm(forms.Form):
    """The minimum one role asks for one qualification (the field fits its kind).

    ``core.forms.qualification_fields.value_field`` builds a person's value field from the same
    kinds, but the stored text differs: a yes/no requirement is stored as ``""`` (any row means
    required), a person's yes as ``"yes"``. A change to one kind's field belongs in both."""

    def __init__(self, *args, qualification, **kwargs):
        super().__init__(*args, **kwargs)
        self.qualification = qualification
        name = {"name": qualification.name}
        if qualification.kind == Qualification.Kind.YES_NO:
            field = forms.BooleanField(required=False, label=_("%(name)s: required") % name)
        elif qualification.kind == Qualification.Kind.NUMBER:
            if qualification.person_field == Qualification.PersonField.AGE:
                bounds = {"validators": Person._meta.get_field("age").validators}
            else:
                bounds = {"min_value": 0, "max_value": MAX_NUMBER}
            field = forms.IntegerField(
                required=False,
                label=_("%(name)s: at least") % name,
                help_text=_("Empty: no requirement."),
                **bounds,
            )
        else:
            field = forms.ChoiceField(
                required=False,
                label=_("%(name)s: at least") % name,
                choices=[
                    ("", _("No requirement")),
                    *((level, level) for level in qualification.levels),
                ],
                widget=PickList(single=True, label=_("%(name)s: at least") % name),
            )
        # Compare with what the editor saw, not the minimum loaded afresh on POST.
        field.show_hidden_initial = True
        self.fields["minimum"] = field

    def minimum(self) -> str | None:
        """The minimum to store (``""`` for a yes/no), or ``None`` for no requirement."""
        value = self.cleaned_data.get("minimum")
        if self.qualification.kind == Qualification.Kind.YES_NO:
            return "" if value else None
        if value in (None, ""):
            return None
        return str(value)


class RequirementFormSet:
    """One :class:`RequirementForm` per qualification, iterated by the template.

    ``data``: the request's POST, or ``None``; ``qualifications``: the tournament's, in order;
    ``role``: the role edited, or ``None`` on create (its current minimums fill the rows)."""

    def __init__(self, data=None, *, qualifications, role=None):
        current = {}
        if role is not None:
            current = {r.qualification_id: r.minimum for r in role.requirements.all()}
        self.is_bound = data is not None
        self.forms = []
        for qualification in qualifications:
            minimum = current.get(qualification.pk)
            if qualification.kind == Qualification.Kind.YES_NO:
                initial = minimum is not None
            else:
                initial = minimum or ""
            self.forms.append(
                RequirementForm(
                    data,
                    qualification=qualification,
                    prefix=f"req-{qualification.pk}",
                    initial={"minimum": initial},
                )
            )

    def __iter__(self):
        return iter(self.forms)

    def is_valid(self) -> bool:
        """Every row is valid (each row is checked, so each shows its own errors)."""
        return self.is_bound and all([form.is_valid() for form in self.forms])

    def save(self, roles) -> None:
        """Store edited rows on every role of ``roles`` (a create may make one per league).
        A row added since the page opened has neither a posted value nor a hidden initial
        value, so it counts as unchanged too.

        The same diff-and-write loop as ``core.people.qualification_service.save_values``, but
        here ``""`` is a stored minimum (a required yes/no) and ``None`` means none; there,
        ``""`` means not given."""
        changed = [form for form in self.forms if form.has_changed()]
        if not changed:
            return
        for role in roles:
            current = {r.qualification_id: r for r in role.requirements.all()}
            for form in changed:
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
