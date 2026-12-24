"""The Roles page and its forms, and the past tournaments: adding, editing and deleting them."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView
from django.views.generic.edit import CreateView, FormView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.forms.volunteer import VolunteerEventForm, VolunteerRoleCreateForm
from core.models import Person, Role, VolunteerEvent
from core.people.applications import rename_role_wishes
from core.people.role_rules import requirements_prefetch
from core.people.role_tokens import merge_into_builtin, role_names
from core.people.service import REFEREE_ROLE, REFEREE_SUMMARY, permission_role
from core.roles import ROLES, Sport
from core.views.people import _notify, _PeopleManagerMixin
from core.views.role_gates import RoleEditGate, RoleRulesGate, RolesPageGate
from core.views.role_requirements import RoleRequirementsMixin
from core.views.role_tabs import RolesTabsMixin
from core.web.crud import ConfirmDeleteView, FormPageMixin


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


class _SetupObjectMixin(_PeopleManagerMixin):
    """Roles and past events: tournament-scoped rows that all return to the setup page."""

    model = None
    noun = ""
    #: Extra filters on the row (roles: only custom ones, never those carrying a permission).
    lookup: dict = {}

    def get_object(self, queryset=None):
        return get_object_or_404(
            self.model, pk=self.kwargs["pk"], tournament=self.tournament, **self.lookup
        )

    def get_success_url(self):
        return self.url("tournament:roles")


class _SetupFormMixin(FormPageMixin, _SetupObjectMixin):
    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_form_title(self):
        return f"Edit {self.noun}: {self.object}" if self.object else f"New {self.noun}"


class _SetupDeleteMixin(_SetupObjectMixin):
    def get_confirm_heading(self):
        return f"Delete {self.noun} {self.object}?"


class RoleCreateView(RoleEditGate, RoleRequirementsMixin, _SetupFormMixin, FormView):
    """A custom role: one name ticked across several leagues becomes one role per league."""

    form_class = VolunteerRoleCreateForm
    submit_label = "Create"

    def get_form_title(self):
        return "New volunteer role"

    def form_valid(self, form):
        with transaction.atomic():
            roles = form.save()
            self.save_requirements(roles)
        messages.success(self.request, f"Created {', '.join(role.label for role in roles)}.")
        return redirect(self.get_success_url())


class RoleUpdateView(RoleRulesGate, RoleRequirementsMixin, _SetupFormMixin, UpdateView):
    """Any role of the tournament. Organizers may change all of it; the committee of its sport
    only its description and requirements (``RoleRulesGate``). A built-in role (with a
    permission, or the referee role) keeps what it carries: a replace ignores the requirements."""

    model = Role
    noun = "role"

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
        names = ", ".join(v.full_name for v in holders[:8])
        if len(holders) > 8:
            names += f" and {len(holders) - 8} more"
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


class RoleDeleteView(RoleEditGate, _SetupDeleteMixin, ConfirmDeleteView):
    """Custom roles only: the built-in roles (with a permission, or the referee role) stay."""

    model = Role
    lookup = {"permission": "", "is_referee": False}
    noun = "volunteer role"

    def get_confirm_warning(self):
        return f"This also deletes {self.object.assignments.count()} assignment(s) of this role."


class _PastEventMixin:
    """Past tournaments live on the Settings tab of Volunteer applications."""

    noun = "past tournament"

    def get_success_url(self):
        return self.url("tournament:applications_settings")


class PastEventCreateView(_PastEventMixin, _SetupFormMixin, CreateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent
    submit_label = "Create"


class PastEventUpdateView(TournamentLockedPostMixin, _PastEventMixin, _SetupFormMixin, UpdateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent


class PastEventDeleteView(_PastEventMixin, _SetupDeleteMixin, ConfirmDeleteView):
    model = VolunteerEvent

    def get_confirm_warning(self):
        return f"{self.object.volunteers.count()} volunteer(s) have this past tournament ticked."
