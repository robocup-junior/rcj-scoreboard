"""The Requirements rows of a role's form (#683): one per qualification of the tournament."""

from django.utils.functional import cached_property

from core.forms.role_requirements import RequirementFormSet
from core.people.service import may_edit_roles


class RoleRequirementsMixin:
    """A role form's Requirements: one row per qualification (``requirements`` in the
    context). A bad row makes the role's form invalid too; the view saves the rows with
    :meth:`save_requirements` once its form is valid."""

    template_name = "people/role_form.html"

    @cached_property
    def requirements(self):
        return RequirementFormSet(
            self.request.POST if self.request.method == "POST" else None,
            qualifications=self.tournament.qualifications.all(),
            role=getattr(self, "object", None),
        )

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if self.request.method == "POST" and form.is_valid() and not self.requirements.is_valid():
            form.add_error(None, "Check the requirements below.")
        return form

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["requirements"] = self.requirements
        ctx["organizer"] = may_edit_roles(self.request.user, self.tournament)
        return ctx

    def save_requirements(self, roles) -> None:
        self.requirements.save(roles)
