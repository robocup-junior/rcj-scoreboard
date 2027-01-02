"""Referee, availability and conflict views (tournament-scoped).

Mutations need ``referees.manage``; a conflict's ``reason`` is host-only
(``tournament.referees.conflict_reasons``).
"""

from functools import cached_property

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, F, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import ListView, RedirectView, TemplateView
from django.views.generic.edit import UpdateView

from core.forms.referee import (
    RefereeConflictReasonForm,
    RefereePlanSettingsForm,
)
from core.ical.views import referee_calendar
from core.mixins import (
    CapabilityRequiredMixin,
    LoginRequiredVisibleMixin,
    PublicOrMemberMixin,
    TournamentLockedPostMixin,
    TournamentScopedMixin,
)
from core.models import League
from core.notifications.optin import own_toggle
from core.people.models import Person
from core.people.seats import JUDGE
from core.referees.schedule import (
    partition_assignments,
    published_assignments,
    referee_assignments_qs,
)
from core.roles import Cap, Sport
from core.web.crud import FormPageMixin
from core.web.landing import post_login_url, refereed_tournament
from core.web.nav import NextUrlMixin, append_next, safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
)
from core.web.ui import tab_list
from rescue.judge import schedule as rescue_schedule
from soccer.models import Match, Referee, RefereePlanSettings
from soccer.permissions import active_assignments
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
        if self.sees_working_values():
            assignments = list(referee_assignments_qs([referee.pk]))
        else:
            assignments = published_assignments([referee.pk])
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
    """The logged-in user's own schedule in this tournament: a tab per role they hold, "Soccer
    matches" for a referee and "Rescue runs" for a Rescue judge (no tab bar for one role)."""

    title_prefix = "My schedule — "
    TABS = {"soccer": "Soccer matches", "rescue": "Rescue runs"}

    @cached_property
    def referee(self) -> Referee | None:
        return self.tournament.referees.filter(
            person__user=self.request.user, person__status=Person.Status.APPROVED
        ).first()

    def get_referee(self):
        return self.referee

    @cached_property
    def filter_spec(self) -> FilterSpec:
        return FilterSpec(
            key="rescue_runs",
            fields={"show": lambda raw: raw if raw in rescue_schedule.SHOWS else None},
            carry=("tab",),
        )

    def get_context_data(self, **kwargs):
        roles = {"soccer": self.referee is not None, "rescue": JUDGE in self.staff.grants}
        available = [key for key, held in roles.items() if held]
        if not available:
            raise Http404("You are not a referee or a Rescue judge in this tournament.")
        tab = self.request.GET.get("tab")
        tab = tab if tab in available else available[0]
        if tab == "soccer":
            ctx = super().get_context_data(**kwargs)
            # Only for the matches the list shows: an assignment not published yet has no notice.
            shown = {a.match_id for key in ("upcoming", "unscheduled", "past") for a in ctx[key]}
            ctx["conflict_notices"] = referee_notices(ctx["referee"], shown)
            self.add_app_links([*ctx["upcoming"], *ctx["unscheduled"]])
            ctx["notify"] = own_toggle(self.request.user, self.tournament)
            ctx["calendar"] = referee_calendar(self.request, ctx["referee"])
            ctx["calendar_action_url"] = self.url("tournament:my_matches_calendar")
        else:
            # A judge without a soccer record has none of the referee's lists: skip them.
            ctx = super(_ScheduleMixin, self).get_context_data(**kwargs)
            ctx.update(self.rescue_context())
        ctx["tab"] = tab
        if len(available) > 1:
            here = self.request.path
            ctx["tabs"] = tab_list(
                tab, [(key, self.TABS[key], f"{here}?tab={key}") for key in available]
            )
        return ctx

    def rescue_context(self):
        leagues = self.tournament.leagues.filter(league_type=League.Type.RESCUE)
        editable = {lg.pk for lg in leagues if Cap.SCHEDULE_EDIT in self.staff.caps(lg)}
        rows = rescue_schedule.runs_of(
            self.request.user, self.tournament, editable_leagues=editable
        )
        state = resolve_filters(self.request, self.tournament, self.filter_spec)
        show = state.values.get("show", rescue_schedule.DEFAULT_SHOW)
        shown = rescue_schedule.matching(rows, show)
        person = Person.objects.filter(
            tournament=self.tournament, user=self.request.user, status=Person.Status.APPROVED
        ).first()
        return {
            "schedule_title": self.title_prefix + (person.full_name if person else ""),
            "rescue_rows": shown,
            "rescue_total": len(rows),
            "show": show,
            "show_choices": list(rescue_schedule.SHOWS.items()),
            **filter_bar_context(
                self.filter_spec,
                state,
                shown=len(shown),
                total=len(rows),
                noun="run",
                choices=(("show", "Show", rescue_schedule.SHOWS),),
            ),
        }

    def add_app_links(self, assignments):
        """``app_url`` on each assignment whose match the user can open in the referee app now.

        By the working values, as the link itself decides: the list shows the published ones.
        """
        if self.tournament.is_archived:
            return
        numbers = dict(
            active_assignments(self.request.user)
            .filter(
                match__in=[a.match_id for a in assignments],
                match__status=Match.Status.SCHEDULED,
                match__number__isnull=False,
            )
            .values_list("match_id", "match__number")
        )
        for assignment in assignments:
            if number := numbers.get(assignment.match_id):
                assignment.app_url = self.url("soccer:match_referee_app_open", number=number)


class MyMatchesOldRedirect(LoginRequiredVisibleMixin, RedirectView):
    """The old "My matches" address: on to My schedule for whoever can see the tournament, so a
    private tournament answers it like any of its pages."""

    permanent = True
    http_method_names = ["get", "head"]  # an old link or bookmark; nothing posts here

    def get_redirect_url(self, *args, **kwargs):
        # The tournament mixin's url() shadows RedirectView.url, so build the address here.
        query = self.request.META.get("QUERY_STRING", "")
        target = self.url("tournament:my_matches")
        return f"{target}?{query}" if query else target


class AppStartView(LoginRequiredMixin, RedirectView):
    """``/app/``, the referee app's first page: My schedule in the tournament the user referees
    in now, else the page sign-in would lead to."""

    http_method_names = ["get", "head", "options"]

    def get_redirect_url(self, *args, **kwargs):
        if tournament := refereed_tournament(self.request.user):
            return reverse("tournament:my_matches", kwargs={"slug": tournament.slug})
        return post_login_url(self.request.user)


# Referee and conflict writes re-check the archive on the locked tournament row (#213).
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
