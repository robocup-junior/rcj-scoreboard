"""Volunteer setup views: the setup page and its custom roles and past events."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView
from django.views.generic.edit import CreateView, FormView, UpdateView

from core.forms.volunteer import VolunteerEventForm, VolunteerRoleCreateForm, VolunteerRoleForm
from core.models import Volunteer, VolunteerEvent, VolunteerRole
from core.roles import ROLES
from core.views.volunteer import _notify, _VolunteerManagerMixin
from core.volunteers.builtin_roles import merge_into_builtin
from core.web.crud import ConfirmDeleteView, FormPageMixin


class VolunteerSetupView(_VolunteerManagerMixin, TemplateView):
    """The host-configurable vocabulary every volunteer form and import resolves against."""

    template_name = "volunteer/setup.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Leagues come from the tournament itself; this page only owns roles and events.
        ctx["leagues"] = self.tournament.leagues.all()
        ctx["builtin_roles"] = list(ROLES.values())
        ctx["volunteer_roles"] = self.tournament.volunteer_roles.select_related("league")
        ctx["volunteer_events"] = self.tournament.volunteer_events.all()
        return ctx


class _SetupObjectMixin(_VolunteerManagerMixin):
    """Roles and past events: tournament-scoped rows that all return to the setup page."""

    model = None
    noun = ""

    def get_object(self, queryset=None):
        return get_object_or_404(self.model, pk=self.kwargs["pk"], tournament=self.tournament)

    def get_success_url(self):
        return self.url("tournament:volunteer_setup")


class _SetupFormMixin(FormPageMixin, _SetupObjectMixin):
    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_form_title(self):
        return f"Edit {self.noun}: {self.object}" if self.object else f"New {self.noun}"


class _SetupDeleteMixin(_SetupObjectMixin):
    def get_confirm_heading(self):
        return f"Delete {self.noun} {self.object}?"


class VolunteerRoleCreateView(_SetupFormMixin, FormView):
    """A custom role: one name ticked across several leagues becomes one role per league."""

    form_class = VolunteerRoleCreateForm
    submit_label = "Create"

    def get_form_title(self):
        return "New volunteer role"

    def form_valid(self, form):
        roles = form.save()
        messages.success(self.request, f"Created {', '.join(role.label for role in roles)}.")
        return redirect(self.get_success_url())


class VolunteerRoleUpdateView(_SetupFormMixin, UpdateView):
    form_class = VolunteerRoleForm
    model = VolunteerRole
    noun = "volunteer role"

    def form_valid(self, form):
        key = form.cleaned_data.get("merge_into")
        if not key:
            return super().form_valid(form)
        if self.request.POST.get("confirm_replace") != "1":
            return self.render_to_response(
                self.get_context_data(form=form, replace_confirm=self.merge_confirm(key))
            )
        # The stored role, not the form's edited copy: nothing else is saved on a replace.
        role = VolunteerRole.objects.select_related("league").get(pk=self.object.pk)
        label = role.label
        try:
            with transaction.atomic():
                granted = merge_into_builtin(role, key, granted_by=self.request.user)
        except ValidationError as exc:
            form.add_error("merge_into", exc)
            return self.form_invalid(form)
        _notify(self.request, granted)
        messages.success(
            self.request,
            f"{label} replaced by {ROLES[key].label}; "
            f"{len(granted)} volunteer(s) holding it now hold the built-in role.",
        )
        return redirect(self.get_success_url())

    def merge_confirm(self, key) -> dict:
        """What replacing this custom role by the built-in role ``key`` takes and gives."""
        role = VolunteerRole.objects.select_related("league").get(pk=self.object.pk)
        holders = list(
            Volunteer.objects.filter(assignments__role=role).distinct().order_by("last_name")
        )
        names = ", ".join(v.full_name for v in holders[:8])
        if len(holders) > 8:
            names += f" and {len(holders) - 8} more"
        if holders:
            who = f"held by {len(holders)} volunteer{'s' if len(holders) != 1 else ''} ({names})"
        else:
            who = "held by nobody"
        built_in = ROLES[key].label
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


class VolunteerRoleDeleteView(_SetupDeleteMixin, ConfirmDeleteView):
    """Custom roles only: the built-in roles belong to the app and are not stored here."""

    model = VolunteerRole
    noun = "volunteer role"

    def get_confirm_warning(self):
        return f"This also deletes {self.object.assignments.count()} assignment(s) of this role."


class VolunteerEventCreateView(_SetupFormMixin, CreateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent
    noun = "past tournament"
    submit_label = "Create"


class VolunteerEventUpdateView(_SetupFormMixin, UpdateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent
    noun = "past tournament"


class VolunteerEventDeleteView(_SetupDeleteMixin, ConfirmDeleteView):
    model = VolunteerEvent
    noun = "past tournament"

    def get_confirm_warning(self):
        return f"{self.object.volunteers.count()} volunteer(s) have this past tournament ticked."
