"""Who may open the role pages.

The Roles page opens to organizers, to the committee of any sport and, in international mode, to
the junior execs: a committee member sees the roles and edits those of their sport, a junior exec
edits every role (``core.people.role_edit``). A role's edit form opens to organizers, to the
committee of that role's sport and to the junior execs; a committee member gets only the
description (``RoleRulesForm``) and the requirements (``core.views.role_requirements``), a junior
exec only the description (``RoleDescriptionForm``), organizers the whole role form. Creating and
deleting roles stays organizers-only (``RoleEditGate``).
"""

from django.utils.functional import cached_property

from core.archive_views import TournamentLockedPostMixin
from core.forms.volunteer import RoleDescriptionForm, RoleRulesForm, VolunteerRoleForm
from core.mixins import RoleRequiredMixin
from core.people.models import Role
from core.people.role_edit import (
    editable_role_ids,
    is_junior_exec,
    may_edit_requirements,
    may_edit_role,
    opens_roles_page,
)
from core.people.service import may_edit_roles
from core.scopes import staff_snapshot


class RoleEditGate:
    """Creating and deleting roles: organizers only (``core.people.service.may_edit_roles``)."""

    def has_required_role(self, user, tournament) -> bool:
        return super().has_required_role(user, tournament) and may_edit_roles(user, tournament)


class RolesPageGate(RoleRequiredMixin):
    """The Roles page: organizers, the committee of any sport, and the junior execs."""

    required_role = "organizers, a sport's committee and the junior execs"

    def has_required_role(self, user, tournament) -> bool:
        return opens_roles_page(staff_snapshot(user, tournament)) or is_junior_exec(
            user, tournament
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["organizer"] = may_edit_roles(self.request.user, self.tournament)
        ctx["editable_role_ids"] = editable_role_ids(self.request.user, self.tournament)
        return ctx


class RoleRulesGate(TournamentLockedPostMixin, RoleRequiredMixin):
    """One role's edit form: organizers, the committee of the role's sport, and the junior
    execs. Its POST runs under the tournament lock (``TournamentLockedPostMixin``), so a stale
    edit is refused there."""

    required_role = "organizers, the role's sport committee and the junior execs"

    def has_required_role(self, user, tournament) -> bool:
        role = (
            Role.objects.select_related("league")
            .filter(tournament=tournament, pk=self.kwargs["pk"])
            .first()
        )
        if role is None:  # no such role: organizers get the 404, anyone else is refused
            return may_edit_roles(user, tournament)
        return may_edit_role(user, tournament, role)

    @cached_property
    def edits_requirements(self) -> bool:
        """Whether the caller changes the requirements too, not only the description."""
        return may_edit_requirements(self.request.user, self.tournament, self.object)

    def get_form_class(self):
        if may_edit_roles(self.request.user, self.tournament):
            return VolunteerRoleForm
        return RoleRulesForm if self.edits_requirements else RoleDescriptionForm
