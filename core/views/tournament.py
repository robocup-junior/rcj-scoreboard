"""Home page plus tournament dashboard / create / edit / delete views."""

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.views.generic import TemplateView, View
from django.views.generic.edit import FormView, UpdateView

from core import setup_checklist
from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.tournament import (
    ScheduleTemplateForm,
    TournamentCreateForm,
    TournamentUpdateForm,
)
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, RegionAdminRequiredMixin
from core.models import Tournament, TournamentMembership, VolunteerRequest
from core.schedule import partition_assignments, referee_assignments_qs
from core.scopes import (
    can_create_tournaments,
    can_edit_tournament,
    reviewable_requests,
    tournaments_visible_to,
)
from core.views.join import join_link
from core.views.volunteer import volunteer_link


class HomeView(TemplateView):
    """``/``: the caller's visible tournaments, upcoming referee duties and a create button."""

    template_name = "home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx["visible_tournaments"] = (
            tournaments_visible_to(user).select_related("region").order_by("-start_date")[:20]
        )
        ctx["can_create_tournament"] = can_create_tournaments(user)
        if user.is_authenticated:
            if ctx["can_create_tournament"]:
                ctx["requests_to_review"] = reviewable_requests(user).count()
            else:
                ctx["has_organizer_requests"] = user.organizer_requests.exists()
        ctx["my_upcoming"] = []
        if user.is_authenticated:
            referee_ids = list(user.referee_records.values_list("pk", flat=True))
            if referee_ids:
                upcoming, _unscheduled, _past = partition_assignments(
                    referee_assignments_qs(referee_ids)
                )
                ctx["my_upcoming"] = upcoming
        return ctx


class TournamentDashboardView(PublicOrMemberMixin, TemplateView):
    template_name = "tournament/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["leagues"] = self.tournament.leagues.order_by("order", "name")
        ctx["is_catigoal_import"] = bool(
            (self.tournament.external_ref or {}).get("catigoal", {}).get("slug")
        )
        if can_edit_tournament(self.request.user, self.tournament):
            steps = setup_checklist.checklist(self.tournament)
            if not setup_checklist.is_complete(steps):
                ctx["setup_incomplete"] = True
                if not self.tournament.setup_checklist_hidden:
                    ctx["setup_steps"] = steps
                    ctx["setup_done"] = sum(step.done for step in steps)
            ctx["pending_volunteer_requests"] = self.tournament.volunteer_requests.filter(
                status=VolunteerRequest.Status.PENDING
            ).count()
        ctx["join_link"] = self._member_join_link()
        ctx["volunteer_link"] = volunteer_link(self.request, self.tournament)
        return ctx

    def _member_join_link(self):
        """Any member may recruit referees, if the hosts allow it; never shown publicly."""
        tournament, user = self.tournament, self.request.user
        if (
            not tournament.show_join_link_to_members
            or tournament.is_archived
            or not tournament.join_code
            or not user.is_authenticated
            or not tournament.memberships.filter(user=user).exists()
        ):
            return None
        return join_link(self.request, tournament)


class SetupChecklistToggleView(HostRequiredMixin, View):
    """POST ``hidden=1`` dismisses the dashboard checklist; anything else shows it again."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        self.tournament.setup_checklist_hidden = request.POST.get("hidden") == "1"
        self.tournament.save(update_fields=["setup_checklist_hidden", "updated_at"])
        return redirect("tournament:dashboard", slug=self.tournament.slug)


SLUG_RACE_MESSAGE = "A tournament with this slug was just created. Try a different slug."


def create_tournament(form: TournamentCreateForm, host) -> Tournament:
    """Save ``form`` and make ``host`` (unless None) its Host, atomically.

    Raises ``IntegrityError`` when a concurrent create took the slug:
    validate_unique catches the usual duplicate, but two creates can both pass
    it and race at the UNIQUE constraint.
    """
    with transaction.atomic():
        tournament = form.save()
        if host is not None:
            TournamentMembership.objects.create(
                user=host, tournament=tournament, role=TournamentMembership.Role.HOST
            )
    return tournament


class TournamentCreateView(RegionAdminRequiredMixin, FormView):
    """The creating region admin becomes host; site admins get no redundant membership.

    Signed-in users who administer no region are sent to the organizer request form.
    """

    template_name = "tournament/create.html"
    form_class = TournamentCreateForm

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not can_create_tournaments(request.user):
            return redirect("core:organizer_request_create")
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def form_valid(self, form):
        user = self.request.user
        try:
            tournament = create_tournament(form, None if user.is_superuser else user)
        except IntegrityError:
            form.add_error("slug", SLUG_RACE_MESSAGE)
            return self.form_invalid(form)
        return redirect("tournament:dashboard", slug=tournament.slug)


class TournamentUpdateView(HostRequiredMixin, FormPageMixin, UniqueRaceMixin, UpdateView):
    form_class = TournamentUpdateForm
    submit_label = "Save changes"
    integrity_error_field = "slug"
    integrity_error_message = "A tournament with this slug already exists. Try a different slug."

    def get_object(self, queryset=None):
        return self.tournament

    def get_form_title(self):
        return "Edit tournament"

    def get_success_url(self):
        return self.url("tournament:dashboard", slug=self.object.slug)

    def get_cancel_url(self):
        return self.url("tournament:dashboard")


class ScheduleSettingsView(HostRequiredMixin, FormPageMixin, UpdateView):
    form_class = ScheduleTemplateForm
    submit_label = "Save changes"

    def get_object(self, queryset=None):
        return self.tournament.schedule_template

    def get_form_title(self):
        return "Schedule settings"

    def get_success_url(self):
        return self.url("tournament:dashboard")


class TournamentDeleteView(HostRequiredMixin, ConfirmDeleteView):
    confirm_field = "confirm_slug"
    submit_label = "Confirm delete"
    success_url = "/"
    protected_message = (
        "This tournament cannot be deleted because it contains stage entries that "
        "reference teams with protected relationships. Withdraw or remove stage "
        "entries first, or archive the tournament instead."
    )

    def get_object(self, queryset=None):
        return self.tournament

    def get_confirm_value(self):
        return self.object.slug

    def get_confirm_heading(self):
        return f"Delete {self.object.name}?"

    def get_confirm_warning(self):
        return (
            "Deleting this tournament will also delete all attached leagues, stages, teams, "
            "matches, and memberships. Make sure you have any needed backup before proceeding."
        )

    def get_cancel_url(self):
        return self.url("tournament:dashboard")

    def on_protected(self):
        messages.error(self.request, self.protected_message)
        return redirect(self.get_cancel_url())
