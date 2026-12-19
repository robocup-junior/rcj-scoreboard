"""Who may open the role pages.

The Roles page opens to organizers and to the committee of any sport: a committee member sees
the roles and edits those of their sport (``core.people.role_edit``). A role's edit form opens
to organizers and to the committee of that role's sport; a committee member gets only the
description (``RoleRulesForm``) and the requirements (``core.views.role_requirements``),
organizers the whole role form. Creating and deleting
roles stays organizers-only (``RoleEditGate``).
"""

from core.archive_views import TournamentLockedPostMixin
from core.forms.volunteer import RoleRulesForm, VolunteerRoleForm
from core.mixins import RoleRequiredMixin
from core.people.models import Role
from core.people.role_edit import editable_role_ids, may_edit_any_role, may_edit_role
from core.people.service import may_edit_roles


class RoleEditGate:
    """Creating and deleting roles: organizers only (``core.people.service.may_edit_roles``)."""

    def has_required_role(self, user, tournament) -> bool:
        return super().has_required_role(user, tournament) and may_edit_roles(user, tournament)


class RolesPageGate(RoleRequiredMixin):
    """The Roles page: organizers, and the committee of any sport."""

    required_role = "organizers and a sport's committee"

    def has_required_role(self, user, tournament) -> bool:
        return may_edit_any_role(user, tournament)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["organizer"] = may_edit_roles(self.request.user, self.tournament)
        ctx["editable_role_ids"] = editable_role_ids(self.request.user, self.tournament)
        return ctx


class RoleRulesGate(TournamentLockedPostMixin, RoleRequiredMixin):
    """One role's edit form: organizers, and the committee of the role's sport. Its POST runs
    under the tournament lock (``TournamentLockedPostMixin``), so a stale edit is refused there."""

    required_role = "organizers and the role's sport committee"

    def has_required_role(self, user, tournament) -> bool:
        role = (
            Role.objects.select_related("league")
            .filter(tournament=tournament, pk=self.kwargs["pk"])
            .first()
        )
        if role is None:  # no such role: organizers get the 404, anyone else is refused
            return may_edit_roles(user, tournament)
        return may_edit_role(user, tournament, role)

    def get_form_class(self):
        if may_edit_roles(self.request.user, self.tournament):
            return VolunteerRoleForm
        return RoleRulesForm
