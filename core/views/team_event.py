"""Calendar events: the host list, the editor, the series generator and the publish step (#435).

Who may change an event (C-CAL-1): a host any event; anyone else who may edit the schedule of
some league any event except one for the whole competition (nothing selected in the scope),
which is host-only. Saving an event that touches leagues the caller may not schedule asks for
a confirmation first. The writes are services in ``core.team_events``; this module reads,
validates the form and shows the warnings.
"""

import datetime
import zoneinfo
from functools import cached_property

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView

from core.archive import TournamentArchived
from core.forms.team_event import SeriesForm, TeamEventForm
from core.mixins import CapabilityRequiredMixin, archived_response, role_denied_message
from core.models import Team
from core.nav import safe_next_url
from core.roles import Cap
from core.team_event_models import TeamEvent
from core.team_events import (
    TeamEventError,
    TeamEventNeedsConfirmation,
    audiences,
    can_edit_event,
    conflict_count,
    create_series,
    delete_team_event,
    event_league_ids,
    plan_series,
    publish_notice,
    save_team_event,
    scope_league_ids_of_data,
    scope_q,
    set_cancelled,
    set_visibility,
    summarise,
    unschedulable_leagues,
)


class _EventAccessMixin(CapabilityRequiredMixin):
    """Page gate: anyone who can see the schedule; writers need ``schedule.edit`` somewhere.
    ``can_edit`` is the per-event rule."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}

    @cached_property
    def editable_leagues(self):
        return [
            league
            for league in self.tournament.leagues.order_by("order", "abbrev")
            if Cap.SCHEDULE_EDIT in self.staff.caps(league)
        ]

    @cached_property
    def is_host(self) -> bool:
        return Cap.TOURNAMENT_SETTINGS in self.staff.caps()

    def can_edit(self, event) -> bool:
        return can_edit_event(self.staff, event, editable=self.editable_leagues)

    def event_queryset(self):
        return self.tournament.team_events.select_related("field").prefetch_related(
            "leagues", "teams__league", "staff_referees", "staff_users"
        )


def _archived(request, exc):
    return archived_response(request, exc.tournament)


# --- The list --------------------------------------------------------------------------


class TeamEventListView(_EventAccessMixin, TemplateView):
    template_name = "team_events/list.html"

    def _filters(self):
        get = self.request.GET
        return {
            "kind": get.get("kind", ""),
            "league": get.get("league", ""),
            "team": get.get("team", ""),
            "day": get.get("day", ""),
            "visibility": get.get("visibility", ""),
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tournament = self.tournament
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        filters = self._filters()
        events = self.event_queryset()
        if filters["kind"] in TeamEvent.Kind.values:
            events = events.filter(kind=filters["kind"])
        if filters["visibility"] in TeamEvent.Visibility.values:
            events = events.filter(visibility=filters["visibility"])
        if filters["league"].isdigit():
            league = tournament.leagues.filter(pk=filters["league"]).first()
            if league is not None:
                events = events.filter(scope_q(league=league)).distinct()
        if filters["team"].isdigit():
            team = Team.objects.filter(pk=filters["team"], league__tournament=tournament).first()
            if team is not None:
                events = events.filter(scope_q(team=team)).distinct()
        if filters["day"]:
            try:
                day = datetime.date.fromisoformat(filters["day"])
            except ValueError:
                day = None
            if day is not None:
                begin = datetime.datetime.combine(day, datetime.time(), tzinfo=tz)
                events = events.filter(
                    starts_at__gte=begin, starts_at__lt=begin + datetime.timedelta(days=1)
                )
        rows = list(events.order_by("starts_at", "pk"))
        members = audiences(rows)
        conflicts = conflict_count(tournament, rows)
        for event in rows:
            event.editable = self.can_edit(event)
            event.team_count = len(members[event.pk])
            event.conflicts = conflicts.get(event.pk, 0)
        groups, by_series = [], {}
        for event in rows:
            if event.series and event.series in by_series:
                by_series[event.series]["events"].append(event)
                continue
            group = {"series": event.series, "events": [event]}
            groups.append(group)
            if event.series:
                by_series[event.series] = group
        for group in groups:
            group["drafts"] = sum(1 for e in group["events"] if e.is_draft and e.editable)
        ctx.update(
            groups=groups,
            total=len(rows),
            filters=filters,
            leagues=list(tournament.leagues.order_by("order", "abbrev")),
            kinds=TeamEvent.Kind.choices,
            visibilities=TeamEvent.Visibility.choices,
            can_add=self.is_host or bool(self.editable_leagues),
            draft_count=sum(1 for e in rows if e.is_draft and e.editable),
            has_filters=any(filters.values()),
        )
        return ctx


# --- Create and edit -------------------------------------------------------------------


class _EventFormView(_EventAccessMixin, TemplateView):
    """GET shows the form; POST validates it, shows overlap warnings, then saves.

    The warnings page is the same form with a "Save anyway" button; the confirmation is
    logged on the event.
    """

    template_name = "team_events/form.html"
    required_caps = Cap.SCHEDULE_EDIT
    event = None
    form_title = ""

    def get_form(self):
        # Anyone who may schedule offers every league: one they cannot schedule asks for a
        # confirmation on save.
        offered = list(self.tournament.leagues.order_by("order", "abbrev"))
        kwargs = {
            "tournament": self.tournament,
            "leagues": offered,
            "can_global": self.is_host,
            "event": self.event,
        }
        if self.request.method == "POST":
            return TeamEventForm(self.request.POST, **kwargs)
        initial = self.initial()
        return TeamEventForm(initial=initial, **kwargs)

    def initial(self):
        event = self.event
        if event is None:
            return {}
        return {
            "name": event.name,
            "kind": event.kind,
            "starts_at": event.starts_at,
            "ends_at": event.ends_at,
            "place": event.place,
            "field": event.field_id,
            "disciplines": event.discipline_list,
            "leagues": list(event.leagues.all()),
            "teams": list(event.teams.all()),
            "info_only": event.info_only,
            "grid_after": event.grid_after,
            "custom_start": event.custom_start,
            "staff_referees": list(event.staff_referees.all()),
            "staff_users": list(event.staff_users.all()),
            "staff": event.staff,
            "visibility": event.visibility,
            "status": event.status,
            "reminder_lead_minutes": event.reminder_lead_minutes,
        }

    def render(self, form, *, status=200, warnings=(), errors=(), foreign=(), leagues_ok=False):
        ctx = self.get_context_data(
            foreign_leagues=list(foreign),
            leagues_confirmed=leagues_ok,
            form=form,
            form_title=self.form_title,
            warnings=summarise(list(warnings)),
            warning_count=len(warnings),
            service_errors=list(errors),
            cancel_url=safe_next_url(self.request) or self.url("tournament:team_event_list"),
            next_url=safe_next_url(self.request) or "",
            event=self.event,
        )
        response = self.render_to_response(ctx)
        response.status_code = status
        return response

    def get(self, request, *args, **kwargs):
        return self.render(self.get_form())

    def post(self, request, *args, **kwargs):
        form = self.get_form()
        if not form.is_valid():
            return self.render(form, status=400)
        confirm = request.POST.get("confirm_overlaps") == "1"
        data = form.service_data()
        # C-CAL-1: touching leagues the caller may not schedule asks for a confirmation first,
        # for the leagues the event had as well as those it gets.
        touched = scope_league_ids_of_data(self.tournament, data)
        if self.event is not None:
            touched |= event_league_ids(self.event)
        foreign = unschedulable_leagues(
            self.staff, self.tournament, touched, editable=self.editable_leagues
        )
        leagues_ok = request.POST.get("confirm_leagues") == "1"
        if foreign and not leagues_ok:
            return self.render(form, status=400, foreign=foreign)
        try:
            event = save_team_event(self.tournament, data, event=self.event, confirm=confirm)
        except TournamentArchived as exc:
            return _archived(request, exc)
        except TeamEventNeedsConfirmation as exc:
            return self.render(
                form, status=400, warnings=exc.warnings, leagues_ok=leagues_ok and bool(foreign)
            )
        except TeamEventError as exc:
            return self.render(
                form, status=400, errors=exc.errors, leagues_ok=leagues_ok and bool(foreign)
            )
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        messages.success(request, f"Saved {event.name}.")
        return redirect(safe_next_url(request) or self.url("tournament:team_event_list"))


class TeamEventCreateView(_EventFormView):
    """Anyone who can edit some league's schedule; the form offers the leagues they can edit."""

    form_title = "New event"

    def initial(self):
        """The calendar pre-fills an event from the range picked on it (``date``, ``start``,
        ``end`` as local times; optionally ``kind``, ``name`` and ``leagues``); the form
        validates every value."""
        get = self.request.GET
        initial = {}
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        try:
            day = datetime.date.fromisoformat(get["date"]) if get.get("date") else None
            if day is not None:
                begin = datetime.time.fromisoformat(get.get("start") or "09:00")
                finish = datetime.time.fromisoformat(get.get("end") or "10:00")
                initial["starts_at"] = datetime.datetime.combine(day, begin, tzinfo=tz)
                initial["ends_at"] = datetime.datetime.combine(day, finish, tzinfo=tz)
        except ValueError:
            initial.pop("starts_at", None)
        for param in ("kind", "name"):
            if get.get(param):
                initial[param] = get[param]
        if get.getlist("leagues"):
            initial["leagues"] = [v for v in get.getlist("leagues") if v.isdigit()]
        return initial


class _EventObjectMixin:
    """Edit, cancel and delete: the gate is the event's own scope."""

    required_caps = Cap.SCHEDULE_EDIT

    @cached_property
    def event(self):
        return get_object_or_404(self.event_queryset(), pk=self.kwargs["pk"])

    def has_required_role(self, user, tournament) -> bool:
        return self.can_edit(self.event) and super().has_required_role(user, tournament)

    def permission_denied_message(self) -> str:
        if self.event.is_competition_wide:
            return role_denied_message("hosts", self.tournament)
        return super().permission_denied_message()


class TeamEventUpdateView(_EventObjectMixin, _EventFormView):
    @property
    def form_title(self):
        return f"Edit event: {self.event.name}"


# --- Cancel and delete -----------------------------------------------------------------


class _EventConfirmView(_EventObjectMixin, _EventAccessMixin, TemplateView):
    template_name = "team_events/confirm.html"
    heading = ""
    warning = ""
    submit_label = ""
    danger = False

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            event=self.event,
            heading=self.heading,
            warning=self.warning,
            submit_label=self.submit_label,
            danger=self.danger,
            cancel_url=self.url("tournament:team_event_list"),
        )
        return ctx

    def apply(self):
        raise NotImplementedError

    def post(self, request, *args, **kwargs):
        try:
            self.apply()
        except TournamentArchived as exc:
            return _archived(request, exc)
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        return redirect(self.url("tournament:team_event_list"))


class TeamEventCancelView(_EventConfirmView):
    heading = "Cancel this event"
    warning = (
        "A cancelled event stays on the list and on the team's schedule as cancelled, and it "
        "stops blocking the teams' time and its table. You can reinstate it by editing it."
    )
    submit_label = "Cancel the event"

    def apply(self):
        set_cancelled(self.tournament, self.event, cancelled=True)


class TeamEventDeleteView(_EventConfirmView):
    heading = "Delete this event"
    warning = (
        "The event disappears for good (the change stays in the Activity log). Teams that were "
        "told about it are not told it is gone: cancel it instead if they have seen it."
    )
    submit_label = "Delete the event"
    danger = True

    def apply(self):
        delete_team_event(self.tournament, self.event)


# --- Series ----------------------------------------------------------------------------


class TeamEventSeriesView(_EventAccessMixin, TemplateView):
    """One slot per team, N minutes apart: preview first, then create (all draft)."""

    template_name = "team_events/series_form.html"
    required_caps = Cap.SCHEDULE_EDIT

    def get_form(self):
        leagues = self.editable_leagues if not self.is_host else list(self.tournament.leagues.all())
        if self.request.method == "POST":
            return SeriesForm(self.request.POST, tournament=self.tournament, leagues=leagues)
        return SeriesForm(tournament=self.tournament, leagues=leagues)

    def render(self, form, *, status=200, plan=None, warnings=(), errors=()):
        ctx = self.get_context_data(
            form=form,
            plan=plan,
            warnings=summarise(list(warnings)),
            warning_count=len(warnings),
            service_errors=list(errors),
            cancel_url=self.url("tournament:team_event_list"),
        )
        response = self.render_to_response(ctx)
        response.status_code = status
        return response

    def get(self, request, *args, **kwargs):
        return self.render(self.get_form())

    def post(self, request, *args, **kwargs):
        form = self.get_form()
        if not form.is_valid():
            return self.render(form, status=400)
        data = form.cleaned_data
        teams = form.team_list()
        options = {
            "start": data["start"],
            "slot_minutes": data["slot_minutes"],
            "gap_minutes": data["gap_minutes"],
            "field": data["field"] or None,
            "staff_referees": list(data["staff_referees"]),
            "staff_users": list(data["staff_users"]),
        }
        creating = request.POST.get("create") == "1" or request.POST.get("confirm_overlaps") == "1"
        if not creating:
            try:
                plan = plan_series(self.tournament, teams, **options)
            except TeamEventError as exc:
                return self.render(form, status=400, errors=exc.errors)
            plan.rows = [
                (team, start, end, summarise(plan.warnings.get(i, []), 3))
                for i, (team, start, end) in enumerate(plan.slots)
            ]
            return self.render(form, plan=plan, warnings=plan.flat_warnings)
        try:
            created = create_series(
                self.tournament,
                teams,
                name=data["name"],
                kind=data["kind"],
                place=data["place"],
                staff=data["staff"],
                reminder_lead_minutes=data["reminder_lead_minutes"],
                confirm=request.POST.get("confirm_overlaps") == "1",
                **options,
            )
        except TournamentArchived as exc:
            return _archived(request, exc)
        except TeamEventNeedsConfirmation as exc:
            plan = plan_series(self.tournament, teams, **options)
            plan.rows = [
                (team, start, end, summarise(plan.warnings.get(i, []), 3))
                for i, (team, start, end) in enumerate(plan.slots)
            ]
            return self.render(form, status=400, plan=plan, warnings=exc.warnings)
        except TeamEventError as exc:
            return self.render(form, status=400, errors=exc.errors)
        messages.success(
            self.request, f"Created {len(created)} draft events. Publish them when they are final."
        )
        return redirect(self.url("tournament:team_event_list"))


# --- Publish ---------------------------------------------------------------------------


def _publishable(event) -> bool:
    """Somewhere (a place or a table) and not cancelled (the service checks the same)."""
    return bool(event.is_venue or event.place or event.field_id) and not event.is_cancelled


class TeamEventPublishView(_EventAccessMixin, TemplateView):
    """Show draft events to teams (or to everyone) after a counts page.

    The scope is every draft the caller may edit, narrowed by ``?series=`` or ``?league=``.
    """

    template_name = "team_events/publish_confirm.html"
    required_caps = Cap.SCHEDULE_EDIT

    def scope_events(self):
        events = self.event_queryset().filter(visibility=TeamEvent.Visibility.DRAFT)
        series = self.request.GET.get("series") or self.request.POST.get("series")
        league = self.request.GET.get("league") or self.request.POST.get("league")
        if series:
            events = events.filter(series=series)
        league_row = self.tournament.leagues.filter(pk=league).first() if league else None
        if league_row is not None:
            events = events.filter(scope_q(league=league_row)).distinct()
        # Publishing in bulk stays with the caller's own leagues, even though one event at a
        # time may be edited across leagues (with a confirmation): a host publishes any draft,
        # anyone else the drafts that touch a league they schedule.
        mine = {league.pk for league in self.editable_leagues}
        return [
            e
            for e in events.order_by("starts_at", "pk")
            if self.can_edit(e) and (self.is_host or event_league_ids(e) & mine)
        ]

    def target(self) -> str:
        wanted = self.request.POST.get("visibility") or self.request.GET.get("visibility")
        return wanted if wanted in ("teams", "public") else TeamEvent.Visibility.TEAMS

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        events = self.scope_events()
        members = audiences(events)
        ready = [e for e in events if _publishable(e)]
        refused = [e for e in events if e not in ready]
        teams = set().union(*(members[e.pk] for e in ready)) if ready else set()
        notify = publish_notice(self.tournament, ready, self.target()) if ready else None
        ctx.update(
            events=events,
            ready=ready,
            refused=refused,
            team_total=len(teams),
            notify=notify,
            target=self.target(),
            series=self.request.GET.get("series", ""),
            league=self.request.GET.get("league", ""),
            cancel_url=self.url("tournament:team_event_list"),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        ready = [e for e in self.scope_events() if _publishable(e)]
        try:
            published = set_visibility(self.tournament, ready, self.target())
        except TournamentArchived as exc:
            return _archived(request, exc)
        except TeamEventError as exc:
            messages.error(request, " ".join(exc.errors))
            return redirect(self.url("tournament:team_event_list"))
        messages.success(request, f"Published {len(published)} events.")
        return redirect(self.url("tournament:team_event_list"))
