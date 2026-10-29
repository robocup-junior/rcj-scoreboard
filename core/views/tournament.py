"""Home page plus tournament dashboard / create / edit / delete / archive views."""

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView
from django.views.generic.edit import FormView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.crud import (
    ConfirmDeleteView,
    FailedSaveStatusMixin,
    FormPageMixin,
    UniqueRaceMixin,
)
from core.forms.tournament import (
    ScheduleTemplateForm,
    TournamentCreateForm,
    TournamentUpdateForm,
)
from core.mixins import CapabilityRequiredMixin, PublicOrMemberMixin, RegionAdminRequiredMixin
from core.models import Team, Tournament, TournamentMembership
from core.nav import NextUrlMixin
from core.roles import Cap
from core.schedule import partition_assignments, referee_assignments_qs
from core.scopes import tournaments_visible_to
from core.team_contacts import linked_teams
from core.todo import TodoContext, build_panel, tournament_todo


class HomeView(TemplateView):
    """``/``: the caller's visible tournaments, upcoming referee duties and a create button."""

    template_name = "home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx["visible_tournaments"] = tournaments_visible_to(user).order_by("-start_date")[:20]
        ctx["my_upcoming"] = []
        ctx["has_my_teams"] = linked_teams(user).exists()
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

    def get(self, request, *args, **kwargs):
        if request.GET.get("team"):
            try:
                team_pk = int(request.GET["team"])
            except ValueError:
                raise Http404 from None
            team = get_object_or_404(Team, pk=team_pk, league__tournament=self.tournament)
            return redirect(
                "tournament:team_schedule",
                slug=self.tournament.slug,
                abbrev=team.league.abbrev,
                team_pk=team.pk,
            )
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["leagues"] = self.tournament.leagues.order_by("order", "name")
        # Staff reach a team's schedule from the Teams lists and the team page (#384);
        # the finder is for teams and visitors. ``?team=`` still redirects for everyone.
        ctx["schedule_teams"] = (
            Team.objects.none()
            if self.has_staff_role
            else Team.objects.filter(league__tournament=self.tournament)
            .select_related("league")
            .order_by("league__order", "name")
        )
        ctx["todo_groups"] = self._todo_groups() if self.has_staff_role else []
        ctx["todo_can_dismiss"] = (
            Cap.TOURNAMENT_SETTINGS in self.staff.caps() and not self.tournament.is_archived
        )
        ctx["is_catigoal_import"] = bool(
            (self.tournament.external_ref or {}).get("catigoal", {}).get("slug")
        )
        return ctx

    def _todo_groups(self):
        """Per league: what is left, what is done and what was dismissed (#386).

        Leaves the dashboard only when every item of every league is done.
        """
        todo_ctx = TodoContext.load(self.tournament, staff=self.staff)
        started = todo_ctx.now >= todo_ctx.event_start
        groups = []
        for league, items in tournament_todo(
            self.tournament, staff=self.staff, ctx=todo_ctx
        ).items():
            panel = build_panel(items, staff=self.staff, now=todo_ctx.now, started=started)
            if not panel.empty:
                label = league.name if league else "Whole tournament"
                groups.append(
                    {
                        "key": league.abbrev if league else "tournament",
                        "label": label,
                        "abbrev": league.abbrev if league else "",
                        "panel": panel,
                    }
                )
        if all(group["panel"].all_done for group in groups):
            return []
        return groups


class TournamentCreateView(RegionAdminRequiredMixin, FailedSaveStatusMixin, FormView):
    """The creating region admin becomes host; site admins get no redundant membership."""

    template_name = "tournament/create.html"
    form_class = TournamentCreateForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def form_valid(self, form):
        # validate_unique catches the usual duplicate slug; two concurrent
        # creates can still both pass it and race at the UNIQUE constraint.
        try:
            with transaction.atomic():
                tournament = form.save()
                if not self.request.user.is_superuser:
                    TournamentMembership.objects.create(
                        user=self.request.user,
                        tournament=tournament,
                        role=TournamentMembership.Role.HOST,
                    )
        except IntegrityError:
            form.add_error(
                "slug", "A tournament with this slug was just created. Try a different slug."
            )
            return self.form_invalid(form)
        return redirect("tournament:dashboard", slug=tournament.slug)


# The form saves the tournament loaded at dispatch, is_archived included: under the
# lock, an archive that committed since refuses instead of being written back (#213).
class TournamentUpdateView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, FormPageMixin, UniqueRaceMixin, UpdateView
):
    required_caps = Cap.TOURNAMENT_SETTINGS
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


class ScheduleSettingsView(CapabilityRequiredMixin, NextUrlMixin, FormPageMixin, UpdateView):
    """Honours ``next`` so auto-place's "Auto-placement enabled" fix link returns there."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    form_class = ScheduleTemplateForm
    submit_label = "Save changes"

    def get_object(self, queryset=None):
        return self.tournament.schedule_template

    def get_form_title(self):
        return "Schedule settings"

    def get_success_url(self):
        return self.get_next_url() or self.url("tournament:dashboard")


# The delete re-checks the archive on the locked tournament row (#213).
class TournamentDeleteView(TournamentLockedPostMixin, CapabilityRequiredMixin, ConfirmDeleteView):
    required_caps = Cap.TOURNAMENT_SETTINGS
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


class TournamentArchiveView(CapabilityRequiredMixin, TemplateView):
    """GET confirms, POST sets the posted direction; auditlog records the toggle.

    The form posts the target state rather than "toggle", so a stale second tab
    cannot flip an archive straight back.
    """

    required_caps = Cap.TOURNAMENT_SETTINGS
    template_name = "tournament/archive_confirm.html"
    allow_when_archived = True  # the unarchive switch must stay reachable

    def post(self, request, *args, **kwargs):
        target = {"1": True, "0": False}.get(request.POST.get("archive"))
        if target is None:
            return HttpResponseBadRequest("Missing archive direction.")
        with transaction.atomic():
            tournament = Tournament.objects.select_for_update().get(pk=self.tournament.pk)
            if tournament.is_archived != target:
                tournament.is_archived = target
                tournament.save(update_fields=["is_archived", "updated_at"])
        messages.success(
            request,
            "Tournament archived; it is now read-only."
            if target
            else "Tournament unarchived; editing is enabled again.",
        )
        return redirect(self.url("tournament:dashboard"))
