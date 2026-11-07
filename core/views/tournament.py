"""Home page plus tournament dashboard / create / edit / delete / archive views."""

from datetime import datetime

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.generic import TemplateView, View
from django.views.generic.edit import FormView, UpdateView

from core import setup_checklist, setup_templates, wizard
from core.archive import TournamentArchived, lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.contact_retention import archive_tournament, contacts_to_purge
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
from core.mixins import (
    CapabilityRequiredMixin,
    PublicOrMemberMixin,
    RegionAdminRequiredMixin,
    archived_response,
)
from core.models import (
    NotificationSettings,
    Team,
    Tournament,
    TournamentMembership,
    VolunteerRequest,
    tournament_tz,
)
from core.nav import NextUrlMixin
from core.notifications.archive import purge_for_archive as purge_notifications_for_archive
from core.roles import Cap
from core.schedule import partition_assignments, published_assignments, referee_assignments_qs
from core.scopes import (
    can_create_tournaments,
    reviewable_requests,
    tournaments_editable_by,
    tournaments_visible_to,
)
from core.setup_apply import apply_template
from core.setup_copy import copy_setup
from core.team_contacts import linked_teams
from core.todo import TodoContext, build_panel, tournament_todo
from core.views.join import join_links
from core.views.volunteer_request import volunteer_link
from core.volunteer_peers import may_manage_peers, peer_rows, viewer_columns
from core.volunteer_requests import decidable_requests


class HomeView(TemplateView):
    """``/``: the caller's visible tournaments, upcoming referee duties and a create button."""

    template_name = "home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx["visible_tournaments"] = tournaments_visible_to(user).order_by("-start_date")[:20]
        ctx["can_create_tournament"] = can_create_tournaments(user)
        if user.is_authenticated:
            if ctx["can_create_tournament"]:
                ctx["requests_to_review"] = reviewable_requests(user).count()
            else:
                ctx["has_organizer_requests"] = user.organizer_requests.exists()
        ctx["my_upcoming"] = []
        ctx["pending_requests"] = []
        ctx["has_my_teams"] = linked_teams(user).exists()
        if user.is_authenticated:
            # A request someone has not decided yet stays visible here (W-24).
            ctx["pending_requests"] = list(
                user.volunteer_requests.filter(status=VolunteerRequest.Status.PENDING)
                .select_related("tournament", "join_link")
                .order_by("-created_at")
            )
            ctx["pending_tournament_ids"] = {r.tournament_id for r in ctx["pending_requests"]}
            referee_ids = list(user.referee_records.values_list("pk", flat=True))
            if referee_ids:
                upcoming, _unscheduled, _past = partition_assignments(
                    published_assignments(list(referee_assignments_qs(referee_ids)))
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
        from core.team_events import public_events

        ctx["other_events"] = list(public_events(self.tournament))
        # A past event (a rerun, or a copy with last year's dates): every dated task is overdue.
        ctx["dates_in_past"] = (
            self.tournament.end_date < datetime.now(tournament_tz(self.tournament)).date()
        )
        catigoal_slug = (self.tournament.external_ref or {}).get("catigoal", {}).get("slug")
        ctx["is_catigoal_import"] = bool(catigoal_slug)
        if catigoal_slug and Cap.TOURNAMENT_CATIGOAL_REFRESH in self.staff.caps():
            ctx["catigoal_refresh_note"] = catigoal_refresh_note_for(self.tournament, catigoal_slug)
        if Cap.TOURNAMENT_SETTINGS in self.staff.caps():
            # A tournament with a setup wizard shows its banner and to-dos instead of the
            # older getting-started checklist.
            ctx["wizard_enabled"] = wizard.enabled(self.tournament)
            ctx["wizard_open"] = wizard.open_count(self.tournament)
            if not ctx["wizard_enabled"]:
                steps = setup_checklist.checklist(self.tournament)
                if not setup_checklist.is_complete(steps):
                    ctx["setup_incomplete"] = True
                    if not self.tournament.setup_checklist_hidden:
                        ctx["setup_steps"] = steps
                        ctx["setup_done"] = sum(step.done for step in steps)
            ctx["pending_volunteer_requests"] = self.tournament.volunteer_requests.filter(
                status=VolunteerRequest.Status.PENDING
            ).count()
        elif self.request.user.is_authenticated:
            # Committees and other volunteers who may decide requests see them here.
            ctx["decidable_requests"] = decidable_requests(
                self.request.user, self.tournament, self.staff
            )
            if may_manage_peers(self.request.user, self.tournament, self.staff):
                ctx["peer_rows"] = peer_rows(self.request.user, self.tournament)
                ctx["peer_columns"] = viewer_columns(self.request.user, self.tournament)
        ctx["join_links"] = self._member_join_links()
        ctx["volunteer_link"] = volunteer_link(self.request, self.tournament)
        ctx["notify"] = self.staff_notify_toggle()
        return ctx

    def _member_join_links(self):
        """Any staff member or referee may recruit referees, if the hosts allow it; never public."""
        tournament, user = self.tournament, self.request.user
        if (
            not tournament.show_join_link_to_members
            or tournament.is_archived
            or not user.is_authenticated
            or not self.has_staff_role
        ):
            return []
        return join_links(self.request, tournament)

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
            panel = build_panel(
                items,
                staff=self.staff,
                now=todo_ctx.now,
                started=started,
                read_only=self.tournament.is_archived,
            )
            if not panel.empty:
                label = league.name if league else "Whole tournament"
                groups.append(
                    {
                        "key": league.abbrev if league else "tournament",
                        "label": label,
                        "abbrev": league.abbrev if league else "",
                        "tournament_wide": league is None,
                        "panel": panel,
                    }
                )
        if all(group["panel"].all_done for group in groups):
            return []
        # A group with nothing open must not claim "Everything is done" while another has tasks.
        total_open = sum(group["panel"].open_count for group in groups)
        for group in groups:
            group["others_open"] = total_open - group["panel"].open_count
        return groups

    def staff_notify_toggle(self):
        """The own schedule-email switch for a staff or volunteer account that can run team
        events (#435); ``None`` for everyone else, and where #184 is not part of the build."""
        user = self.request.user
        if not user.is_authenticated:
            return None
        try:
            from core.notifications.audience import has_extra_role
            from core.notifications.optin import own_toggle
        except ImportError:
            return None
        return own_toggle(user, self.tournament) if has_extra_role(user, self.tournament) else None


def catigoal_refresh_note_for(tournament, slug) -> str:
    """What the dashboard's "Refresh from CatiGoal" replaces, in numbers (D-V1-15): only
    matches that came from CatiGoal and are still scheduled are overwritten from the feed."""
    from soccer.models import Match

    matches = Match.objects.filter(stage__league__tournament=tournament)
    imported = matches.filter(external_ref__has_key="catigoal")
    overwritable = imported.filter(status=Match.Status.SCHEDULED).count()
    played = imported.exclude(status=Match.Status.SCHEDULED).count()
    own = matches.exclude(external_ref__has_key="catigoal").count()
    return (
        f"Refresh from CatiGoal ({slug})? Times, tables and teams of {overwritable} "
        f"imported match{'es' if overwritable != 1 else ''} that are still scheduled are replaced "
        f"with the current CatiGoal values. {played} played or closed imported "
        f"match{'es' if played != 1 else ''} and {own} match{'es' if own != 1 else ''} added here "
        "are not touched. New CatiGoal matches are added. You see the counts of what changed afterwards."
    )


class SetupChecklistToggleView(CapabilityRequiredMixin, View):
    """POST ``hidden=1`` dismisses the dashboard checklist; anything else shows it again."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        # Under the row lock, so an archive that committed since dispatch refuses (#213).
        try:
            with transaction.atomic():
                tournament = lock_tournament(self.tournament.pk)
                tournament.setup_checklist_hidden = request.POST.get("hidden") == "1"
                tournament.save(update_fields=["setup_checklist_hidden", "updated_at"])
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        return redirect("tournament:dashboard", slug=self.tournament.slug)


class TournamentVisibilityView(CapabilityRequiredMixin, View):
    """POST ``public=1`` makes the tournament public, anything else makes it private (W-29)."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        make_public = request.POST.get("public") == "1"
        try:
            with transaction.atomic():
                tournament = lock_tournament(self.tournament.pk)
                if tournament.is_public != make_public:
                    tournament.is_public = make_public
                    tournament.save(update_fields=["is_public", "updated_at"])
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        messages.success(
            request,
            "The tournament is now public: anyone with the link can see it."
            if make_public
            else "The tournament is now private: only signed-in people can see it.",
        )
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
        # Notifications and public follow are ON for a new tournament (Q6, 2026-11-03). They only
        # ever concern published items, and the welcome mail waits for the first publish.
        NotificationSettings.objects.get_or_create(
            tournament=tournament,
            defaults={
                "enabled": True,
                "public_follow_enabled": True,
                "enabled_at": timezone.now(),
                "enabled_by": host,
            },
        )
        # The "Start from" template (#310): its tournament-level defaults, then the wizard.
        source_slug = form.cleaned_data.get("copy_from", "")
        template = setup_templates.load(form.cleaned_data.get("start_from", ""))
        if source_slug:
            # Copy the setup of an earlier tournament instead (#310 W7): never the people.
            source = tournaments_editable_by(form._user).get(slug=source_slug)
            form.copy_report = copy_setup(source, tournament)
        elif template is not None:
            apply_template(
                tournament, template, keep_hours=bool(form.cleaned_data.get("day_starts_at"))
            )
        wizard.enable(tournament, steps={"basics": wizard.DONE})
        wizard.go(tournament, wizard.Position("leagues"))
    return tournament


class TournamentCreateView(RegionAdminRequiredMixin, FailedSaveStatusMixin, FormView):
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
        report = getattr(form, "copy_report", None)
        if report is not None:
            messages.info(self.request, report.summary())
        # On to the setup wizard (#310): the create form was its Basics step, so it opens on
        # the Leagues step.
        return redirect(wizard.page_url(tournament, wizard.position(tournament)))


# The form saves the tournament loaded at dispatch, is_archived included: under the
# lock, an archive that committed since refuses instead of being written back (#213).
class TournamentUpdateView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, FormPageMixin, UniqueRaceMixin, UpdateView
):
    required_caps = Cap.TOURNAMENT_SETTINGS
    form_class = TournamentUpdateForm
    template_name = "tournament/edit.html"
    submit_label = "Save changes"
    integrity_error_field = "slug"
    integrity_error_message = "A tournament with this slug already exists. Try a different slug."

    def get_object(self, queryset=None):
        return self.tournament

    def get_form_title(self):
        return "Edit tournament"

    def get_success_url(self):
        if wizard.on_step(self.request, self.tournament, "basics"):
            # In the wizard the host stays on the step; Continue in the bar goes on.
            return self.url("tournament:edit", slug=self.object.slug)
        return self.url("tournament:dashboard", slug=self.object.slug)

    def get_cancel_url(self):
        return self.url("tournament:dashboard")


class ScheduleSettingsView(CapabilityRequiredMixin, NextUrlMixin, FormPageMixin, UpdateView):
    """Honours ``next`` so auto-place's "Auto-placement enabled" fix link returns there."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    form_class = ScheduleTemplateForm
    template_name = "tournament/schedule_settings.html"
    submit_label = "Save changes"

    def get_object(self, queryset=None):
        return self.tournament.schedule_template

    def form_valid(self, form):
        response = super().form_valid(form)
        if any(name in form.changed_data for name in form.CONFLICT_RULE_FIELDS):
            # Switching a conflict rule on can put assigned referees in conflict (D-V1-14).
            from soccer.conflict_alerts import notify_new_conflicts

            notify_new_conflicts(self.tournament)
        return response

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

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["purge_count"] = contacts_to_purge(self.tournament).count()
        return ctx

    def post(self, request, *args, **kwargs):
        target = {"1": True, "0": False}.get(request.POST.get("archive"))
        if target is None:
            return HttpResponseBadRequest("Missing archive direction.")
        with transaction.atomic():
            tournament, purged = archive_tournament(
                self.tournament.pk, actor=request.user, archived=target
            )
            if target and tournament.archive_changed:
                purge_notifications_for_archive(tournament)
            if not target and tournament.archive_changed:
                # Teams made or left without a portal while archived get one now.
                from documents.portal import ensure_portal

                for team in Team.objects.filter(league__tournament=tournament).select_related(
                    "league__tournament"
                ):
                    ensure_portal(team)
        if target:
            message = "Tournament archived; it is now read-only."
            if purged:
                message += f" Deleted the Discord handles and phone numbers of {purged} contacts."
        else:
            message = "Tournament unarchived; editing is enabled again."
        messages.success(request, message)
        return redirect(self.url("tournament:dashboard"))
