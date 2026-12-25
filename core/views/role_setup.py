"""The Roles area (one tab bar over Roles, Qualifications and Permissions), a role's forms, and
the past tournaments: adding, editing and deleting them.

The area opens to organizers, to the committee of any sport and, in international mode, to the
junior execs. A role's edit form opens to organizers, to the committee of that role's sport and to
the junior execs; a committee member gets only the description (``RoleRulesForm``) and the
requirements, a junior exec only the description (``RoleDescriptionForm``), organizers the whole
form. Creating and deleting roles and everything about qualifications
(``core.views.qualifications``) stays organizers-only (``RoleEditGate``).
"""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect
from django.utils.functional import cached_property
from django.views.generic import TemplateView

from core.forms.role_requirements import RequirementFormSet
from core.forms.roles import (
    RoleDescriptionForm,
    RoleRulesForm,
    VolunteerRoleCreateForm,
    VolunteerRoleForm,
)
from core.forms.volunteer import VolunteerEventForm
from core.mixins import RoleRequiredMixin
from core.models import Person, Role, VolunteerEvent
from core.people.role_edit import (
    editable_role_ids,
    is_junior_exec,
    may_edit_requirements,
    may_edit_role,
    opens_roles_page,
)
from core.people.role_rules import requirements_prefetch
from core.people.role_tokens import merge_into_builtin, role_names
from core.people.service import REFEREE_ROLE, REFEREE_SUMMARY, may_edit_roles, permission_role
from core.people.wishes import rename_role_wishes
from core.roles import CAP_LABELS, ROLES, Cap, Sport
from core.text import listed
from core.views.people import _notify, _PeopleManagerMixin
from core.web.crud import RowDeleteView, RowEditView
from core.web.ui import tab_items

# (key, label, view name), in tab order.
ROLES_TABS = (
    ("roles", "Roles", "tournament:roles"),
    ("qualifications", "Qualifications", "tournament:qualifications"),
    ("permissions", "Permissions", "tournament:role_permissions"),
)


class RolesTabsMixin:
    """Puts the tab bar in the context; ``active_tab`` is the key of the page's own tab.
    Qualifications are organizers-only (``RoleEditGate``), so only organizers get that tab."""

    active_tab = ""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        organizer = may_edit_roles(self.request.user, self.tournament)
        spec = [t for t in ROLES_TABS if organizer or t[0] != "qualifications"]
        ctx["tabs"] = tab_items(self.request, spec, self.active_tab, slug=self.tournament.slug)
        return ctx


class RoleEditGate:
    """Creating and deleting roles: organizers only (``core.people.service.may_edit_roles``)."""

    def has_required_role(self) -> bool:
        return super().has_required_role() and may_edit_roles(self.request.user, self.tournament)


class RolesPageGate(RoleRequiredMixin):
    """The Roles page: organizers, the committee of any sport, and the junior execs."""

    required_role = "organizers, a sport's committee and the junior execs"

    def has_required_role(self) -> bool:
        return opens_roles_page(self.staff) or is_junior_exec(self.request.user, self.tournament)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["organizer"] = may_edit_roles(self.request.user, self.tournament)
        ctx["editable_role_ids"] = editable_role_ids(self.request.user, self.tournament)
        return ctx


class RoleRequirementsMixin:
    """A role form's Requirements: one row per qualification (``requirements`` in the
    context). A bad row makes the role's form invalid too; the view saves the rows with
    :meth:`save_requirements` once its form is valid. On an archived tournament the page is
    read-only: every input, the requirement rows too, is disabled and there is no Save. A caller
    who edits only the description (``edits_requirements`` false) sees the rows disabled, and
    they are not saved."""

    template_name = "people/role_form.html"
    edits_requirements = True

    @cached_property
    def requirements(self) -> RequirementFormSet:
        formset = RequirementFormSet(
            self.request.POST if self.request.method == "POST" else None,
            qualifications=self.tournament.qualifications.all(),
            role=getattr(self, "object", None),
        )
        if self.tournament.is_archived or not self.edits_requirements:
            for row in formset:
                row.fields["minimum"].disabled = True
        return formset

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if self.tournament.is_archived:
            for field in form.fields.values():
                field.disabled = True
        if self.request.method == "POST" and form.is_valid() and not self.requirements.is_valid():
            form.add_error(None, "Check the requirements below.")
        return form

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["requirements"] = self.requirements
        ctx["read_only"] = self.tournament.is_archived
        ctx["organizer"] = may_edit_roles(self.request.user, self.tournament)
        return ctx

    def save_requirements(self, roles) -> None:
        if self.edits_requirements:
            self.requirements.save(roles)


class RolePermissionsView(RolesPageGate, RolesTabsMixin, TemplateView):
    """What each built-in role can do, generated from the roles defined in code."""

    template_name = "people/permissions.html"
    active_tab = "permissions"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        names = role_names(self.tournament)
        role_groups = [
            {
                "sport": sport.label,
                # By the name each has here (organizers may rename them on the Roles tab).
                "roles": [
                    {"name": names[r.key], "summary": r.summary, "caps": r.caps}
                    for r in ROLES.values()
                    if r.sport == sport
                ],
            }
            for sport in Sport.ordered()
        ]
        ctx["role_groups"] = role_groups
        ctx["capability_rows"] = [
            {
                "label": CAP_LABELS[cap],
                "cells": [cap in role["caps"] for group in role_groups for role in group["roles"]],
            }
            for cap in Cap
        ]
        return ctx


class RolesView(RolesPageGate, RolesTabsMixin, TemplateView):
    """The Roles tab: the roles every form, import and the Everyone page resolve against. Past
    tournaments are on Volunteer applications, Settings."""

    template_name = "people/setup.html"
    active_tab = "roles"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Leagues come from the tournament itself; this page only owns roles.
        ctx["leagues"] = self.tournament.leagues.all()
        # Each built-in role with the tournament's row carrying it, which organizers may rename;
        # the referee role last: a built-in role that carries no permission set.
        roles = self.tournament.roles.select_related("league").prefetch_related(
            requirements_prefetch()
        )
        stored = {role.permission: role for role in roles.filter(permission__in=list(ROLES))}
        referee = roles.filter(is_referee=True, league=None).first()
        ctx["builtin_roles"] = [
            {
                "name": stored[key].name if key in stored else preset.display_label,
                "sport": preset.sport.label,
                "summary": preset.summary,
                "role": stored.get(key),
            }
            for key, preset in ROLES.items()
        ] + [
            {
                "name": referee.name if referee else REFEREE_ROLE,
                "sport": Sport.SOCCER.label,
                "summary": REFEREE_SUMMARY,
                "role": referee,
            }
        ]
        # Roles carrying a permission, and the referee role, are the built-in roles above.
        ctx["volunteer_roles"] = roles.filter(permission="", is_referee=False)
        return ctx


class RoleCreateView(RoleEditGate, RoleRequirementsMixin, _PeopleManagerMixin, RowEditView):
    """A custom role: one name ticked across several leagues becomes one role per league."""

    form_class = VolunteerRoleCreateForm
    noun = "volunteer role"
    back = "tournament:roles"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        del kwargs["instance"]  # a plain form: it creates any number of rows
        return kwargs

    def save_row(self, form):
        self.roles = form.save()
        self.save_requirements(self.roles)

    def saved_message(self, created):
        return f"Created {', '.join(role.label for role in self.roles)}."


class RoleUpdateView(RoleRequirementsMixin, _PeopleManagerMixin, RowEditView):
    """Any role of the tournament. Organizers may change all of it, the committee of its sport
    only its description and requirements, the junior execs its description. A built-in role
    (with a permission, or the referee role) keeps what it carries: a replace ignores the
    requirements."""

    model = Role
    noun = "role"
    back = "tournament:roles"

    def has_required_role(self) -> bool:
        role = (
            Role.objects.select_related("league")
            .filter(tournament=self.tournament, pk=self.kwargs["pk"])
            .first()
        )
        if role is None:  # no such role: organizers get the 404, anyone else is refused
            return may_edit_roles(self.request.user, self.tournament)
        return may_edit_role(self.request.user, self.tournament, role)

    @cached_property
    def edits_requirements(self) -> bool:
        """Whether the caller changes the requirements too, not only the description."""
        return may_edit_requirements(self.request.user, self.tournament, self.object)

    def get_form_class(self):
        if may_edit_roles(self.request.user, self.tournament):
            return VolunteerRoleForm
        return RoleRulesForm if self.edits_requirements else RoleDescriptionForm

    def save_row(self, form):
        # The stored name and league: the form has already put the new ones on the instance.
        old = Role.objects.values_list("name", "league__name").get(pk=self.object.pk)
        super().save_row(form)
        rename_role_wishes(self.object, *old)
        self.save_requirements([self.object])

    def form_valid(self, form):
        key = form.cleaned_data.get("merge_into")
        if not key:
            return super().form_valid(form)
        if self.request.POST.get("confirm_replace") != "1":
            return self.render_to_response(
                self.get_context_data(form=form, replace_confirm=self.merge_confirm(key))
            )
        # The stored role, not the form's edited copy: nothing else is saved on a replace.
        role = Role.objects.select_related("league").get(pk=self.object.pk)
        label = role.label
        try:
            with transaction.atomic():
                league = role.league.name if role.league_id else None
                builtin = permission_role(self.tournament, key)
                rename_role_wishes(role, role.name, league, to=builtin)
                granted = merge_into_builtin(role, key, by=self.request.user)
        except ValidationError as exc:
            form.add_error("merge_into", exc)
            return self.form_invalid(form)
        _notify(granted)
        messages.success(
            self.request,
            f"{label} replaced by {role_names(self.tournament)[key]}; "
            f"{len(granted)} volunteer(s) holding it now hold the built-in role.",
        )
        return redirect(self.get_success_url())

    def merge_confirm(self, key) -> dict:
        """What replacing this custom role by the built-in role ``key`` takes and gives."""
        role = Role.objects.select_related("league").get(pk=self.object.pk)
        holders = list(
            Person.objects.filter(assignments__role=role).distinct().order_by("last_name")
        )
        names = listed([v.full_name for v in holders], 8)
        if holders:
            who = f"held by {len(holders)} volunteer{'s' if len(holders) != 1 else ''} ({names})"
        else:
            who = "held by nobody"
        built_in = role_names(self.tournament)[key]
        return {
            "replaces": f"the custom role {role.label}, {who}. The role is deleted with its assignments.",
            "by": (
                f"the built-in role {built_in}: "
                + (
                    "each of those volunteers gets it, with its permissions"
                    if holders
                    else "nobody gets it, because nobody holds the custom role"
                )
            ),
            "confirm": f"Yes, replace {role.label} by {built_in}",
        }


class RoleDeleteView(RoleEditGate, _PeopleManagerMixin, RowDeleteView):
    """Custom roles only: the built-in roles (with a permission, or the referee role) stay."""

    model = Role
    noun = "volunteer role"
    back = "tournament:roles"

    def get_queryset(self):
        return super().get_queryset().filter(permission="", is_referee=False)

    def get_confirm_warning(self):
        return f"This also deletes {self.object.assignments.count()} assignment(s) of this role."


class _PastEventRow(_PeopleManagerMixin):
    """Past tournaments live on the Settings tab of Volunteer applications."""

    model = VolunteerEvent
    noun = "past tournament"
    back = "tournament:applications_settings"


class PastEventEditView(_PastEventRow, RowEditView):
    form_class = VolunteerEventForm


class PastEventDeleteView(_PastEventRow, RowDeleteView):
    def get_confirm_warning(self):
        return f"{self.object.volunteers.count()} volunteer(s) have this past tournament ticked."
