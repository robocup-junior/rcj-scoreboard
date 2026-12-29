"""The Roles page and its forms, and the past tournaments: adding, editing and deleting them."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import redirect
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views.generic import TemplateView
from django.views.generic.edit import CreateView, FormView, UpdateView

from core.forms.role_requirements import RequirementFormSet
from core.forms.volunteer import (
    RoleDescriptionForm,
    RoleRulesForm,
    VolunteerEventForm,
    VolunteerRoleCreateForm,
    VolunteerRoleForm,
)
from core.mixins import RoleRequiredMixin, TournamentLockedPostMixin
from core.models import Person, Role, VolunteerEvent
from core.people.applications import rename_role_wishes
from core.people.names import shown_role, shown_role_label, shown_role_name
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
from core.roles import CAP_LABELS, ROLES, SPORTS_ORDERED, Cap, Sport
from core.scopes import staff_snapshot
from core.views.people import _notify, _PeopleManagerMixin
from core.web.crud import ConfirmDeleteView, TournamentFormViewMixin, TournamentObjectMixin
from core.web.ui import tab_items

ROLES_TABS = (
    ("roles", gettext_lazy("Roles"), "tournament:roles"),
    ("qualifications", gettext_lazy("Qualifications"), "tournament:qualifications"),
    ("permissions", gettext_lazy("Permissions"), "tournament:role_permissions"),
)

#: The delete page's question, by ``noun``.
_DELETE_HEADINGS = {
    "past tournament": gettext_lazy("Delete past tournament %(name)s?"),
    "qualification": gettext_lazy("Delete qualification %(name)s?"),
    "volunteer role": gettext_lazy("Delete volunteer role %(name)s?"),
}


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
    execs. Its POST runs under the tournament lock (``TournamentLockedPostMixin``)."""

    required_role = "organizers, the role's sport committee and the junior execs"

    def has_required_role(self, user, tournament) -> bool:
        role = (
            Role.objects.select_related("league")
            .filter(tournament=tournament, pk=self.kwargs["pk"])
            .first()
        )
        if role is None:
            return may_edit_roles(user, tournament)
        return may_edit_role(user, tournament, role)

    @cached_property
    def edits_requirements(self) -> bool:
        return may_edit_requirements(self.request.user, self.tournament, self.object)

    def get_form_class(self):
        if may_edit_roles(self.request.user, self.tournament):
            return VolunteerRoleForm
        return RoleRulesForm if self.edits_requirements else RoleDescriptionForm


class RoleRequirementsMixin:
    """A role form's Requirements: one row per qualification (``requirements`` in context)."""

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
            form.add_error(None, _("Check the requirements below."))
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


class RolesTabsMixin:
    """Puts the Roles tab bar in context; Qualifications tab is organizers-only."""

    active_tab = ""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        organizer = may_edit_roles(self.request.user, self.tournament)
        spec = [t for t in ROLES_TABS if organizer or t[0] != "qualifications"]
        ctx["tabs"] = tab_items(self.request, spec, self.active_tab, slug=self.tournament.slug)
        return ctx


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
                "roles": [
                    {"name": shown_role_name(names[r.key]), "summary": r.summary, "caps": r.caps}
                    for r in ROLES.values()
                    if r.sport == sport
                ],
            }
            for sport in SPORTS_ORDERED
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
                "name": shown_role(stored[key], self.tournament)
                if key in stored
                else shown_role_name(preset.display_label),
                "sport": preset.sport.label,
                "summary": preset.summary,
                "role": stored.get(key),
            }
            for key, preset in ROLES.items()
        ] + [
            {
                "name": shown_role(referee, self.tournament)
                if referee
                else shown_role_name(REFEREE_ROLE),
                "sport": Sport.SOCCER.label,
                "summary": REFEREE_SUMMARY,
                "role": referee,
            }
        ]
        # Roles carrying a permission, and the referee role, are the built-in roles above.
        ctx["volunteer_roles"] = roles.filter(permission="", is_referee=False)
        return ctx


class _SetupObjectMixin(_PeopleManagerMixin, TournamentObjectMixin):
    """Roles and past events: tournament-scoped rows that return to the setup page."""

    list_url_name = "tournament:roles"


class _SetupFormMixin(TournamentFormViewMixin, _SetupObjectMixin):
    pass


class _SetupDeleteMixin(_SetupObjectMixin):
    def get_confirm_heading(self):
        return _DELETE_HEADINGS[self.noun] % {"name": self.object}


class RoleCreateView(RoleEditGate, RoleRequirementsMixin, _SetupFormMixin, FormView):
    """A custom role: one name ticked across several leagues becomes one role per league."""

    form_class = VolunteerRoleCreateForm
    submit_label = gettext_lazy("Create")

    def get_form_title(self):
        return _("New volunteer role")

    def form_valid(self, form):
        with transaction.atomic():
            roles = form.save()
            self.save_requirements(roles)
        names = ", ".join(shown_role_label(role, self.tournament) for role in roles)
        messages.success(self.request, _("Created %(names)s.") % {"names": names})
        return redirect(self.get_success_url())


class RoleUpdateView(RoleRulesGate, RoleRequirementsMixin, _SetupFormMixin, UpdateView):
    """Any role of the tournament. Organizers may change all of it; the committee of its sport
    only its description and requirements (``RoleRulesGate``). A built-in role (with a
    permission, or the referee role) keeps what it carries: a replace ignores the requirements."""

    model = Role

    def get_form_title(self):
        name = shown_role_label(self.object, self.tournament)
        return _("Edit role: %(name)s") % {"name": name}

    def form_valid(self, form):
        key = form.cleaned_data.get("merge_into")
        if not key:
            # The stored name and league: the form has already put the new ones on the instance.
            old_name, old_league = Role.objects.values_list("name", "league__name").get(
                pk=self.object.pk
            )
            with transaction.atomic():
                response = super().form_valid(form)
                rename_role_wishes(self.object, old_name, old_league)
                self.save_requirements([self.object])
            return response
        if self.request.POST.get("confirm_replace") != "1":
            return self.render_to_response(
                self.get_context_data(form=form, replace_confirm=self.merge_confirm(key))
            )
        # The stored role, not the form's edited copy: nothing else is saved on a replace.
        role = Role.objects.select_related("league").get(pk=self.object.pk)
        label = shown_role_label(role, self.tournament)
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
            _(
                "%(role)s replaced by %(new)s; %(count)s volunteer(s) holding it now hold the "
                "built-in role."
            )
            % {
                "role": label,
                "new": shown_role_name(role_names(self.tournament)[key]),
                "count": len(granted),
            },
        )
        return redirect(self.get_success_url())

    def merge_confirm(self, key) -> dict:
        """What replacing this custom role by the built-in role ``key`` takes and gives."""
        role = Role.objects.select_related("league").get(pk=self.object.pk)
        holders = list(
            Person.objects.filter(assignments__role=role).distinct().order_by("last_name")
        )
        names = ", ".join(v.full_name for v in holders[:8])
        if len(holders) > 8:
            names = _("%(names)s and %(count)s more") % {"names": names, "count": len(holders) - 8}
        if holders:
            replaces = ngettext(
                "the custom role %(role)s, held by %(count)s volunteer (%(names)s). The role is "
                "deleted with its assignments.",
                "the custom role %(role)s, held by %(count)s volunteers (%(names)s). The role is "
                "deleted with its assignments.",
                len(holders),
            )
            by = _(
                "the built-in role %(role)s: each of those volunteers gets it, with its permissions"
            )
        else:
            replaces = _(
                "the custom role %(role)s, held by nobody. The role is deleted with its assignments."
            )
            by = _(
                "the built-in role %(role)s: nobody gets it, because nobody holds the custom role"
            )
        built_in = shown_role_name(role_names(self.tournament)[key])
        label = shown_role_label(role, self.tournament)
        return {
            "replaces": replaces % {"role": label, "count": len(holders), "names": names},
            "by": by % {"role": built_in},
            "confirm": _("Yes, replace %(role)s by %(new)s") % {"role": label, "new": built_in},
        }


class RoleDeleteView(RoleEditGate, _SetupDeleteMixin, ConfirmDeleteView):
    """Custom roles only: the built-in roles (with a permission, or the referee role) stay."""

    model = Role
    lookup = {"permission": "", "is_referee": False}
    noun = "volunteer role"

    def get_confirm_heading(self):
        name = shown_role_label(self.object, self.tournament)
        return _DELETE_HEADINGS[self.noun] % {"name": name}

    def get_confirm_warning(self):
        return _("This also deletes %(count)s assignment(s) of this role.") % {
            "count": self.object.assignments.count()
        }


class _PastEventMixin:
    """Past tournaments live on the Settings tab of Volunteer applications."""

    noun = "past tournament"
    list_url_name = "tournament:applications_settings"


class PastEventCreateView(_PastEventMixin, _SetupFormMixin, CreateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent
    submit_label = gettext_lazy("Create")


class PastEventUpdateView(_PastEventMixin, _SetupFormMixin, UpdateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent


class PastEventDeleteView(_PastEventMixin, _SetupDeleteMixin, ConfirmDeleteView):
    model = VolunteerEvent

    def get_confirm_warning(self):
        return _("%(count)s volunteer(s) have this past tournament ticked.") % {
            "count": self.object.volunteers.count()
        }
