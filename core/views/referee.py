"""Referee, availability and conflict views (tournament-scoped).

Mutations need ``referees.manage``; a conflict's ``reason`` is host-only
(``tournament.referees.conflict_reasons``).
"""

import zoneinfo
from functools import cached_property

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import FormView, ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.crud import ConfirmDeleteView, FormPageMixin
from core.default_roles import assignable_keys, grant_default_roles
from core.forms.referee import (
    RefereeAvailabilityForm,
    RefereeConflictAddForm,
    RefereeConflictReasonForm,
    RefereeForm,
    RefereePlanSettingsForm,
)
from core.ical.views import referee_calendar
from core.mixins import (
    CapabilityRequiredMixin,
    LoginRequiredVisibleMixin,
    PublicOrMemberMixin,
    TournamentScopedMixin,
)
from core.models import Team, VolunteerRequest
from core.nav import NextUrlMixin, safe_next_url
from core.notifications.optin import own_toggle
from core.roles import Cap, Sport
from core.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    league_cleaner,
    resolve_filters,
)
from core.schedule import partition_assignments, published_assignments, referee_assignments_qs
from core.views.join import join_links, link_role_ticks
from core.volunteer_requests import add_role_ticks
from soccer.assignments import UnassignNeedsConfirmation
from soccer.conflict_alerts import notify_new_conflicts, referee_notices
from soccer.conflicts import KIND_NOTE, conflict_map
from soccer.models import Referee, RefereePlanSettings
from soccer.past_events import counts_for


def _full_name(referee) -> str:
    return f"{referee.first_name} {referee.last_name}"


class _RefereeScopedMixin(TournamentScopedMixin):
    capability_sport = Sport.SOCCER

    @cached_property
    def referee(self) -> Referee:
        # Scoped to the URL tournament so a foreign referee pk 404s.
        return get_object_or_404(self.tournament.referees, pk=self.kwargs["pk"])

    def referee_detail_url(self) -> str:
        return self.url("tournament:referee_detail", pk=self.referee.pk)

    def staff_sees_reasons(self) -> bool:
        """Hosts and admins: a conflict's reason may describe a family or school relationship."""
        return Cap.TOURNAMENT_REFEREE_CONFLICT_REASONS in self.staff.caps(None, Sport.SOCCER)


STATUS_LABELS = {"active": "Active", "inactive": "Inactive"}


class RefereeListView(NextUrlMixin, PublicOrMemberMixin, ListView):
    capability_sport = Sport.SOCCER
    template_name = "referee/list.html"
    context_object_name = "referees"

    @cached_property
    def filter_spec(self) -> FilterSpec:
        return FilterSpec(
            key="referees",
            fields={
                "league": league_cleaner(self.tournament),
                "q": clean_text,
                "status": lambda raw: raw if raw in STATUS_LABELS else None,
            },
        )

    @cached_property
    def filter_state(self):
        return resolve_filters(self.request, self.tournament, self.filter_spec)

    def get_queryset(self):
        # annotate() drops Meta.ordering, so re-apply it (nulls_last keeps SQLite
        # and Postgres ordering NULL positions the same way).
        referees = (
            # distinct: two to-many joins in one query multiply each other's rows.
            self.tournament.referees.annotate(
                availability_count=Count("availability", distinct=True),
                conflict_count=Count("conflicts", distinct=True),
            ).prefetch_related("league_eligibilities__league")
        )
        if Cap.REFEREES_MANAGE in self.staff.caps(None, Sport.SOCCER):
            referees = referees.order_by(
                F("experience_level").desc(nulls_last=True), "last_name", "first_name", "id"
            )
        else:
            # Staff only: the order must not reveal the experience ranking.
            referees = referees.order_by("last_name", "first_name", "id")
        values = self.filter_state.values
        if "league" in values:
            referees = referees.filter(league_eligibilities__league=values["league"])
        if "q" in values:
            # Every word must appear in the first or last name, so "Mia Schulz" and
            # "Schulz, Mia" both find her.
            for term in values["q"].replace(",", " ").split():
                referees = referees.filter(
                    Q(first_name__icontains=term) | Q(last_name__icontains=term)
                )
        if "status" in values:
            referees = referees.filter(active=values["status"] == "active")
        return referees

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            filter_bar_context(
                self.filter_spec,
                self.filter_state,
                shown=len(ctx["referees"]),
                total=self.tournament.referees.count(),
                noun="referee",
                choices=(("status", "Status", STATUS_LABELS),),
                next_url=ctx.get("next_url"),
            ),
            leagues=self.tournament.leagues.order_by("order", "abbrev"),
            status_choices=list(STATUS_LABELS.items()),
        )
        if Cap.TOURNAMENT_SETTINGS in self.staff.caps():
            ctx["host_join_panel"] = True
            ctx["join_links"] = join_links(self.request, self.tournament, only_active=False)
            allowed = assignable_keys(self.request.user, self.tournament)
            ctx["new_link_ticks"] = link_role_ticks(
                self.tournament, self.request.user, allowed=allowed
            )
            for entry in ctx["join_links"]:
                entry["ticks"] = link_role_ticks(
                    self.tournament, self.request.user, entry["link"], allowed=allowed
                )
            # A requester may have joined meanwhile (join link, a host linking them).
            already_referee = Exists(self.tournament.referees.filter(user=OuterRef("user")))
            ctx["volunteer_requests"] = add_role_ticks(
                self.request.user,
                self.tournament,
                self.staff,
                self.tournament.volunteer_requests.filter(status=VolunteerRequest.Status.PENDING)
                .annotate(already_referee=already_referee)
                .select_related("user", "join_link")
                .prefetch_related("leagues", "can_leagues")
                .order_by("created_at", "id"),
            )
        return ctx


class RefereeDetailView(NextUrlMixin, PublicOrMemberMixin, _RefereeScopedMixin, TemplateView):
    template_name = "referee/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        referee = self.referee
        ctx["referee"] = referee
        ctx["eligible_leagues"] = [
            elig.league for elig in referee.league_eligibilities.select_related("league")
        ]
        # Availability is private: roster managers and the referee themself only (#198).
        manages = Cap.REFEREES_MANAGE in self.staff.caps(None, Sport.SOCCER)
        ctx["can_see_availability"] = manages or (
            self.request.user.is_authenticated and referee.user_id == self.request.user.pk
        )
        if ctx["can_see_availability"]:
            ctx["availability"] = referee.availability.order_by("starts_at")
        if manages:
            ctx["past_events"] = counts = counts_for(referee)
            # A stored number that differs from our records: ask which to take, never replace.
            ctx["past_events_choices"] = (
                [counts.suggested]
                if referee.past_events is not None
                and counts.suggested is not None
                and counts.suggested != referee.past_events
                else []
            )
            ctx["derived_conflicts"] = derived_conflicts(self.tournament, referee)
            # Inline "add window" form; errors re-render the dedicated create page.
            ctx["availability_form"] = RefereeAvailabilityForm(referee=referee)
            ctx["can_see_reasons"] = can_see_reasons = self.staff_sees_reasons()
            ctx["conflicts"] = referee.conflicts.select_related("team__league").order_by(
                "team__league__order", "team__league__abbrev", "team__name", "id"
            )
            ctx["conflict_form"] = RefereeConflictAddForm(
                referee=referee, can_see_reasons=can_see_reasons
            )
        return ctx


class RefereePastEventsView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, _RefereeScopedMixin, View
):
    """Set the number of past events to one the host chose (never decided for them)."""

    required_caps = Cap.REFEREES_MANAGE

    def post(self, request, *args, **kwargs):
        referee = self.referee
        raw = (request.POST.get("past_events") or "").strip()
        if raw.isdigit() and int(raw) <= 32767:
            referee.past_events = int(raw)
            referee.save(update_fields=["past_events"])
            messages.success(request, f"Past events set to {raw}.")
        else:
            messages.error(request, "Choose a whole number of past events.")
        return redirect(self.referee_detail_url())


def derived_conflicts(tournament, referee) -> list[dict]:
    """Teams this referee conflicts with through a shared organization or region.

    Derived when read, as the planner and the picker see them (the switches on the
    schedule settings apply); the recorded ones are listed on their own.
    """
    teams = list(
        Team.objects.filter(league__tournament=tournament)
        .select_related("league")
        .order_by("league__order", "league__abbrev", "name")
    )
    found = conflict_map([referee.pk], [t.pk for t in teams], tournament_id=tournament.pk).get(
        referee.pk, {}
    )
    rows = []
    for team in teams:
        kinds = found.get(team.pk, frozenset())
        notes = [KIND_NOTE[kind] for kind in KIND_NOTE if kind in kinds]
        if notes:
            rows.append({"team": team, "why": ", ".join(notes)})
    return rows


class _ScheduleMixin:
    template_name = "referee/matches.html"
    title_prefix = ""

    def get_referee(self) -> Referee:
        raise NotImplementedError

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        referee = self.get_referee()
        assignments = list(referee_assignments_qs([referee.pk]))
        if not self.sees_working_values():
            assignments = published_assignments(assignments)
        upcoming, unscheduled, past = partition_assignments(assignments)
        ctx.update(
            referee=referee,
            schedule_title=self.title_prefix + _full_name(referee),
            upcoming=upcoming,
            unscheduled=unscheduled,
            past=past,
            events=self.staff_events(referee),
            league_rounds=self.league_rounds(assignments),
        )
        return ctx

    def league_rounds(self, assignments):
        """The overall round schedule of the leagues this referee works in (D-W-20)."""
        from soccer.round_schedule import league_round_schedules

        leagues = {a.match.stage.league_id: a.match.stage.league for a in assignments}
        ordered = sorted(leagues.values(), key=lambda lg: (lg.order, lg.abbrev))
        return league_round_schedules(ordered, working=self.sees_working_values())

    def sees_working_values(self) -> bool:
        """A referee's own list follows the published version (P-3); only the staff pages do not."""
        return False

    def staff_events(self, referee):
        """Events this referee runs, linked on the event; drafts only on their own page."""
        from core.team_events import events_for_staff

        own = getattr(self, "request", None) and self.request.user == referee.user
        return list(
            events_for_staff(
                referee.tournament,
                referee_ids=[referee.pk],
                user=self.request.user if own else None,
                include_draft=bool(own),
            )
        )


class RefereeMatchesView(_ScheduleMixin, PublicOrMemberMixin, _RefereeScopedMixin, TemplateView):
    def get_referee(self):
        return self.referee

    def sees_working_values(self) -> bool:
        """Someone who can edit the schedule sees what the scheduling pages show."""
        return Cap.SCHEDULE_EDIT in self.staff.caps(None, Sport.SOCCER)


class MyMatchesView(_ScheduleMixin, LoginRequiredVisibleMixin, TemplateView):
    """The logged-in user's own schedule in this tournament."""

    title_prefix = "My matches — "

    def get_referee(self):
        referee = self.tournament.referees.filter(user=self.request.user).first()
        if referee is None:
            raise Http404("You are not a referee in this tournament.")
        return referee

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["conflict_notices"] = referee_notices(ctx["referee"])
        ctx["notify"] = own_toggle(self.request.user, self.tournament)
        ctx["calendar"] = referee_calendar(self.request, ctx["referee"])
        ctx["calendar_action_url"] = self.url("tournament:my_matches_calendar")
        return ctx


# Referee and conflict writes re-check the archive on the locked tournament row (#213).
class _RefereeFormMixin(
    TournamentLockedPostMixin, FormPageMixin, NextUrlMixin, CapabilityRequiredMixin
):
    template_name = "referee/form.html"
    form_class = RefereeForm
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "recorded_by": self.request.user,
        }

    def form_valid(self, form):
        before = form.instance.user_id
        try:
            # The mixin locked the tournament before anything else, the order the CSV
            # import locks in: saving first would let an edit and an import deadlock on
            # Postgres. The savepoint undoes a save that then asks to confirm unassigning.
            with transaction.atomic():
                self.object = form.save()
                form.sync_eligibility(self.object)
                form.sync_conflicts(self.object)
                form.sync_affiliation(self.object)
                form.save_initial_availability(self.object)
                form.record_notification_choice(self.object)
                if self.object.user_id not in (None, before):
                    # An existing account was linked just now: it gets the default roles the
                    # person saving may grant, as on the other add forms. After the conflict
                    # sync, so a confirm-only post (which raises there) grants nothing, and
                    # inside the block, so a failed save leaves neither the link nor the grants.
                    grant_default_roles(
                        self.request,
                        self.tournament,
                        self.object.user,
                        actor=self.request.user,
                        granted_by=self.request.user,
                        keys=form.chosen_roles,
                    )
        except UnassignNeedsConfirmation as exc:
            # Nothing was saved: show the matches and ask before unassigning.
            form.ask_unassign(exc)
            return self.render_to_response(self.get_context_data(form=form))
        notify_new_conflicts(self.tournament)
        return redirect(self.get_success_url())

    def get_success_url(self):
        # A new referee still needs a window, so the detail page carries ``next`` on.
        return self.with_next(self.url("tournament:referee_detail", pk=self.object.pk))

    def get_cancel_url(self):
        return self.with_next(self.url("tournament:referee_list"))


class RefereeCreateView(_RefereeFormMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return "New referee"


class RefereeUpdateView(_RefereeFormMixin, _RefereeScopedMixin, UpdateView):
    def get_object(self, queryset=None):
        return self.referee

    def get_form_title(self):
        return f"Edit referee: {_full_name(self.object)}"


class RefereeDeleteView(CapabilityRequiredMixin, _RefereeScopedMixin, ConfirmDeleteView):
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER
    protected_message = (
        "This referee cannot be deleted because they are assigned to one or more "
        "matches. Remove those assignments first."
    )

    def get_object(self, queryset=None):
        return self.referee

    def get_success_url(self):
        return self.url("tournament:referee_list")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        assignments = self.object.match_assignments.count()
        if assignments:
            warning = (
                f"This referee is assigned to {assignments} match(es); remove those "
                "assignments first or the delete will be refused."
            )
        else:
            warning = (
                "Their league eligibility, availability windows and conflicts of interest "
                "will be removed too."
            )
        ctx.update(
            confirm_heading=f"Delete referee: {_full_name(self.object)}",
            confirm_warning=warning,
            submit_label="Delete referee",
        )
        return ctx


class _RefereeAvailabilityMixin(CapabilityRequiredMixin, _RefereeScopedMixin):
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER
    pk_url_kwarg = "aid"
    context_object_name = "window"

    def get_queryset(self):
        return self.referee.availability.all()

    def get_success_url(self):
        return self.referee_detail_url()

    def get_context_data(self, **kwargs):
        return super().get_context_data(referee=self.referee, **kwargs)


class _RefereeAvailabilityFormMixin(FormPageMixin, _RefereeAvailabilityMixin):
    form_class = RefereeAvailabilityForm
    template_name = "referee/availability_form.html"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "referee": self.referee}

    def get_cancel_url(self):
        return self.referee_detail_url()


class RefereeAvailabilityCreateView(NextUrlMixin, _RefereeAvailabilityFormMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return f"New window for {_full_name(self.referee)}"

    def get_cancel_url(self):
        return self.with_next(self.referee_detail_url())

    def get_success_url(self):
        # Adding a window completes the round-trip: consume ``next``.
        return safe_next_url(self.request) or self.referee_detail_url()


class RefereeAvailabilityUpdateView(_RefereeAvailabilityFormMixin, UpdateView):
    def get_form_title(self):
        return "Edit availability window"


class RefereeAvailabilityDeleteView(_RefereeAvailabilityMixin, ConfirmDeleteView):
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        starts = self.object.starts_at.astimezone(tz)
        ends = self.object.ends_at.astimezone(tz)
        ctx.update(
            confirm_heading=(
                f"Delete availability window on {starts:%Y-%m-%d} ({starts:%H:%M}-{ends:%H:%M})"
            ),
            confirm_warning="The referee will lose this window of availability.",
            submit_label="Delete window",
        )
        return ctx


class RefereeConflictCreateView(
    TournamentLockedPostMixin, FormPageMixin, CapabilityRequiredMixin, _RefereeScopedMixin, FormView
):
    """Add conflicts with several teams; the detail page posts here, errors render here."""

    form_class = RefereeConflictAddForm
    template_name = "referee/conflict_form.html"
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER
    submit_label = "Add conflicts"

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "referee": self.referee,
            "can_see_reasons": self.staff_sees_reasons(),
        }

    def get_form_title(self):
        return f"Conflicts of interest for {_full_name(self.referee)}"

    def get_success_url(self):
        return self.referee_detail_url()

    def get_context_data(self, **kwargs):
        return super().get_context_data(referee=self.referee, **kwargs)

    def form_valid(self, form):
        try:
            form.save()
        except UnassignNeedsConfirmation as exc:
            form.ask_unassign(exc)
            return self.render_to_response(self.get_context_data(form=form))
        return redirect(self.get_success_url())


class _RefereeConflictMixin(
    TournamentLockedPostMixin, CapabilityRequiredMixin, _RefereeScopedMixin
):
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER
    pk_url_kwarg = "cid"
    context_object_name = "conflict"

    def get_queryset(self):
        return self.referee.conflicts.select_related("team")

    def get_success_url(self):
        return self.referee_detail_url()

    def get_context_data(self, **kwargs):
        return super().get_context_data(referee=self.referee, **kwargs)


class RefereeConflictReasonView(FormPageMixin, _RefereeConflictMixin, UpdateView):
    """Host-only: the reason is the one private part of a conflict."""

    required_caps = Cap.TOURNAMENT_REFEREE_CONFLICT_REASONS
    form_class = RefereeConflictReasonForm

    def get_form_title(self):
        return f"Conflict reason: {_full_name(self.referee)} and {self.object.team.name}"


class RefereeConflictDeleteView(_RefereeConflictMixin, ConfirmDeleteView):
    submit_label = "Remove conflict"

    def get_confirm_heading(self):
        return f"Remove conflict: {_full_name(self.referee)} and {self.object.team.name}"

    def get_confirm_warning(self):
        warning = (
            f"Auto-place may then pick {_full_name(self.referee)} for "
            f"{self.object.team.name}'s matches, and assigning them by hand no longer asks "
            "for a confirmation."
        )
        if self.object.reason:
            # Named but never shown: a manager without the reason capability removes it too.
            warning += (
                " A reason was recorded for this conflict (only hosts and admins see it). "
                "It is deleted too."
            )
        return warning


class RefereePlanSettingsView(
    TournamentLockedPostMixin, FormPageMixin, CapabilityRequiredMixin, UpdateView
):
    """Referee planning settings (#382): the "experienced" levels and the planner weights.

    POST runs under the tournament lock first (and re-checks the archive on it); the row is
    created on the first save, so a GET writes nothing. The write is audited."""

    form_class = RefereePlanSettingsForm
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER
    submit_label = "Save settings"

    def get_object(self, queryset=None):
        found = RefereePlanSettings.objects.filter(tournament=self.tournament).first()
        return found or RefereePlanSettings(tournament=self.tournament)

    def get_form_title(self):
        return "Referee planning settings"

    def get_success_url(self):
        return self.url("tournament:referee_list")

    def get_cancel_url(self):
        return self.url("tournament:referee_list")
