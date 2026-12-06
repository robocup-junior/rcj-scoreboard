"""Referee, availability and conflict views (tournament-scoped).

Mutations need ``referees.manage``; a conflict's ``reason`` is host-only
(``tournament.referees.conflict_reasons``).
"""

from functools import cached_property

from django.contrib import messages
from django.db.models import Count, F, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import FormView, ListView, TemplateView
from django.views.generic.edit import UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.forms.referee import (
    RefereeConflictAddForm,
    RefereeConflictReasonForm,
    RefereePlanSettingsForm,
)
from core.ical.views import referee_calendar
from core.mixins import (
    CapabilityRequiredMixin,
    LoginRequiredVisibleMixin,
    PublicOrMemberMixin,
    TournamentScopedMixin,
)
from core.notifications.optin import own_toggle
from core.people.models import Person
from core.people.service import take_referee_roles
from core.referees.schedule import (
    partition_assignments,
    published_assignments,
    referee_assignments_qs,
)
from core.roles import Cap, Sport
from core.web.crud import ConfirmDeleteView, FormPageMixin
from core.web.nav import NextUrlMixin, append_next, safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
)
from soccer.models import Referee, RefereePlanSettings
from soccer.referees.assignments import UnassignNeedsConfirmation
from soccer.referees.conflict_alerts import referee_notices


def _full_name(referee) -> str:
    return referee.person.full_name


class _RefereeScopedMixin(TournamentScopedMixin):
    capability_sport = Sport.SOCCER

    @cached_property
    def referee(self) -> Referee:
        # Scoped to the URL tournament so a foreign referee pk 404s.
        return get_object_or_404(self.tournament.referees, pk=self.kwargs["pk"])

    def referee_page_url(self, next_url=None) -> str:
        """The person's page, at the Referee card: there is one page per person."""
        url = self.url("tournament:person_edit", pk=self.referee.person_id)
        return append_next(url, next_url) + "#referee"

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
                "league": leagues_cleaner(self.tournament),
                "q": clean_text,
                "status": lambda raw: raw if raw in STATUS_LABELS else None,
            },
            multi=frozenset({"league"}),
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
                availability_count=Count("person__availability", distinct=True),
                conflict_count=Count("conflicts", distinct=True),
            )
            .select_related("person")
            .prefetch_related("league_eligibilities__league")
        )
        if Cap.REFEREES_MANAGE in self.staff.caps(None, Sport.SOCCER):
            referees = referees.order_by(
                F("experience_level").desc(nulls_last=True),
                "person__last_name",
                "person__first_name",
                "id",
            )
        else:
            # Staff only: the order must not reveal the experience ranking.
            referees = referees.order_by("person__last_name", "person__first_name", "id")
        values = self.filter_state.values
        if "league" in values:
            referees = referees.filter(league_eligibilities__league__in=values["league"]).distinct()
        if "q" in values:
            # Every word must appear in the first or last name, so "Mia Schulz" and
            # "Schulz, Mia" both find her.
            for term in values["q"].replace(",", " ").split():
                referees = referees.filter(
                    Q(person__first_name__icontains=term) | Q(person__last_name__icontains=term)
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
        # The join links live on the People Join links page; this page only points there.
        ctx["may_edit_join_links"] = (
            Cap.TOURNAMENT_SETTINGS in self.staff.caps() and not self.tournament.uses_slot_manager
        )
        return ctx


class RefereeReadonlyPage(NextUrlMixin, PublicOrMemberMixin, _RefereeScopedMixin, TemplateView):
    """What anyone without ``referees.manage`` sees on a referee's page."""

    template_name = "referee/readonly.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        referee = self.referee
        ctx["referee"] = referee
        ctx["eligible_leagues"] = [
            elig.league for elig in referee.league_eligibilities.select_related("league")
        ]
        # Availability is private: roster managers and the referee themself only (#198).
        ctx["can_see_availability"] = (
            self.request.user.is_authenticated and referee.person.user_id == self.request.user.pk
        )
        return ctx


class RefereeDetailView(PublicOrMemberMixin, _RefereeScopedMixin, View):
    """A referee's page. Whoever may manage referees goes to the person's page, which holds the
    Referee card (one page per person); anyone else who may see the tournament gets the
    read-only rendering."""

    http_method_names = ["get", "head", "options"]  # nothing to save here: the person's page does

    def get(self, request, *args, **kwargs):
        if Cap.REFEREES_MANAGE in self.staff.caps(None, Sport.SOCCER):
            return redirect(self.referee_page_url(safe_next_url(request)))
        return RefereeReadonlyPage.as_view()(request, *args, **kwargs)


class RefereeEditRedirect(CapabilityRequiredMixin, _RefereeScopedMixin, View):
    """The retired edit URL: the person's page, with the Referee card."""

    required_caps = Cap.REFEREES_MANAGE
    http_method_names = ["get"]

    def get(self, request, *args, **kwargs):
        return redirect(self.referee_page_url(safe_next_url(request)))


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
            messages.success(request, f"Past tournaments set to {raw}.")
        else:
            messages.error(request, "Choose a whole number of past tournaments.")
        return redirect(self.referee_page_url())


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
        from soccer.schedule.rounds import league_round_schedules

        leagues = {a.match.stage.league_id: a.match.stage.league for a in assignments}
        ordered = sorted(leagues.values(), key=lambda lg: (lg.order, lg.abbrev))
        return league_round_schedules(ordered, working=self.sees_working_values())

    def sees_working_values(self) -> bool:
        """A referee's own list follows the published version (P-3); only the staff pages do not."""
        return False

    def staff_events(self, referee):
        """Events this referee runs, linked on the event; drafts only on their own page."""
        from core.team_events.display import events_for_staff

        own = getattr(self, "request", None) and self.request.user == referee.person.user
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
        referee = self.tournament.referees.filter(
            person__user=self.request.user, person__status=Person.Status.APPROVED
        ).first()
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

    def form_valid(self, form):
        # The person stays, with their other roles; only the referee role goes with the add-on.
        # Inside the delete's transaction: a delete refused for its matches gives the role back.
        take_referee_roles(self.object.person)
        return super().form_valid(form)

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
                "Their league eligibility and conflicts of interest will be removed too, and "
                "they lose the referee role. The person stays, with their availability and "
                "other roles."
            )
        ctx.update(
            confirm_heading=f"Delete referee: {_full_name(self.object)}",
            confirm_warning=warning,
            submit_label="Delete referee",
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
        return self.referee_page_url()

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
        return self.referee_page_url()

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
            f"Automatic scheduling may then pick {_full_name(self.referee)} for "
            f"{self.object.team.name}'s matches, and assigning them by hand no longer asks "
            "for a confirmation."
        )
        if self.object.reason:
            # Named but never shown: a manager without the reason capability removes it too.
            warning += (
                " A reason was recorded for this conflict (only organizers and admins see it). "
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
    submit_label = "Save"

    def get_object(self, queryset=None):
        found = RefereePlanSettings.objects.filter(tournament=self.tournament).first()
        return found or RefereePlanSettings(tournament=self.tournament)

    def get_form_title(self):
        return "Referee planning settings"

    def get_success_url(self):
        return self.url("tournament:referee_list")

    def get_cancel_url(self):
        return self.url("tournament:referee_list")
