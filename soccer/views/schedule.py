"""Host scheduling controls with live previews and all-or-nothing batch shifts."""

import datetime
import zoneinfo
from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.roles import Cap
from core.web.nav import safe_next_url
from soccer.schedule import warnings as registry
from soccer.schedule.autoplace import effective_match_duration
from soccer.schedule.changes import (
    KEEP_SLOT,
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
    overlapping_matches,
    resolve_match,
)
from soccer.schedule.forms import MatchScheduleForm
from soccer.schedule.table_hours import table_hours
from soccer.services.match_writes import parse_version
from soccer.views.match_edit import MatchMixin


def schedule_url(match):
    return reverse(
        "soccer:match_schedule",
        kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
    )


def stage_schedule_url(stage):
    """Where a stage's schedule is worked on: the calendar on its fixtures page."""
    return (
        reverse(
            "tournament:entry_list",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        )
        + "#fx-calendar"
    )


def calendar_pick_url(match):
    """The calendar's day view with ``match`` picked: free slots offered around the schedule."""
    tz = zoneinfo.ZoneInfo(match.stage.league.tournament.timezone)
    day = (
        match.scheduled_start.astimezone(tz).date()
        if match.scheduled_start
        else match.stage.league.tournament.start_date
    )
    query = urlencode({"view": "day", "date": day.isoformat(), "pick": match.code})
    return (
        reverse("tournament:calendar", kwargs={"slug": match.stage.league.tournament.slug})
        + "?"
        + query
    )


def _change(form):
    data = form.cleaned_data
    return ScheduleChange(
        form.match,
        data["version"],
        data["scheduled_start"],
        data["field"],
        list(data["referees"]),
        data["slot_minutes"],
        data["importance"],
    )


class MatchScheduleView(MatchMixin, CapabilityRequiredMixin, View):
    required_caps = Cap.SCHEDULE_EDIT
    match_select_related = ("stage__league__tournament", "home_team", "away_team", "field")

    def capability_league(self):
        return self.get_match().stage.league

    def get_form(self, data=None):
        match = self.get_match()
        if match.stage.league_app != "soccer":
            raise Http404
        form = MatchScheduleForm(
            data,
            match=match,
            can_manage_referees=Cap.REFEREES_MANAGE in self.staff.caps(match.stage.league),
        )
        if data is None:
            self._prefill_from_calendar(form, match)
        return form

    def _prefill_from_calendar(self, form, match):
        """The calendar's slot buttons open this form with ``start`` (local ISO) and ``field``."""
        tz = zoneinfo.ZoneInfo(match.stage.league.tournament.timezone)
        try:
            start = datetime.datetime.fromisoformat(self.request.GET.get("start", ""))
        except ValueError:
            start = None
        if start is not None:
            form.initial["scheduled_start"] = start.replace(tzinfo=tz)
        field = self.request.GET.get("field", "")
        if field.isdigit() and form.fields["field"].queryset.filter(pk=int(field)).exists():
            form.initial["field"] = int(field)

    def render_form(
        self,
        form,
        *,
        errors=(),
        status=200,
        checked=False,
        needs_confirm=False,
        confirm_kinds=frozenset(),
        level=None,
        resolved_placement=None,
    ):
        match = self.get_match()
        return render(
            self.request,
            "soccer/match_schedule.html",
            self.get_context_data(
                match=match,
                form=form,
                schedule_errors=errors,
                schedule_stale=status == 409,
                schedule_needs_confirm=needs_confirm,
                schedule_confirm_kinds=sorted(confirm_kinds),
                schedule_level=level,
                schedule_checked=checked,
                resolved_placement=resolved_placement,
                saved_end=(match.scheduled_start + effective_match_duration(match))
                if match.scheduled_start
                else None,
                return_url=safe_next_url(self.request) or stage_schedule_url(match.stage),
                next_url=safe_next_url(self.request),
                calendar_pick_url=calendar_pick_url(match),
                table_hours=table_hours(match.stage.league),
                can_manage_referees=Cap.REFEREES_MANAGE in self.staff.caps(match.stage.league),
            ),
            status=status,
        )

    def get(self, request, *args, **kwargs):
        return self.render_form(self.get_form())

    def post(self, request, *args, **kwargs):
        inline_preview = (
            request.POST.get("action") == "preview" and request.GET.get("preview") != "1"
        )
        preview = request.GET.get("preview") == "1" or inline_preview
        form = self.get_form(request.POST)
        errors = []
        stale = False
        needs_confirm = False
        confirm_kinds = frozenset()
        level = None
        resolved_placement = None
        if request.POST.get("action") == "resolve" and not preview:
            # Resolve submits only its action/version, not the editing fields.
            # Keep the persisted schedule visible if automatic placement fails.
            form = self.get_form()
            version = parse_version(request.POST)
            if version is None:
                errors = ["Reload this page before trying again."]
            elif Cap.REFEREES_MANAGE not in self.staff.caps(self.get_match().stage.league):
                # Auto-resolve replaces referees as well as kickoff/field.
                errors = ["Managing referee assignments is required to resolve automatically."]
            else:
                try:
                    resolve_match(
                        self.get_match(),
                        version=version,
                        actor=request.user,
                        confirmed_kinds=_confirmed_kinds(request.POST),
                    )
                except ScheduleChangeError as exc:
                    errors, stale, needs_confirm = exc.errors, exc.stale, exc.needs_confirm
                    confirm_kinds, level = exc.confirm_kinds, exc.level
                    resolved_placement = exc.proposed_placement
        elif form.is_valid():
            try:
                change_schedule(
                    [_change(form)],
                    actor=request.user,
                    persist=not preview,
                    confirmed_kinds=_confirmed_kinds(request.POST),
                    check_grid=True,
                )
            except ScheduleChangeError as exc:
                errors, stale, needs_confirm = exc.errors, exc.stale, exc.needs_confirm
                confirm_kinds, level = exc.confirm_kinds, exc.level
        else:
            errors = [
                f"{form.fields[name].label or name}: {error}"
                for name, field_errors in form.errors.items()
                for error in field_errors
            ]
        if inline_preview:
            return self.render_form(
                form,
                errors=errors,
                checked=not errors,
                status=409 if stale else 400 if errors else 200,
                needs_confirm=needs_confirm,
                confirm_kinds=confirm_kinds,
                level=level,
            )
        if preview:
            overlaps = []
            if form.is_valid():
                change = _change(form)
                if change.duration is not KEEP_SLOT:
                    change.match.duration = change.duration  # unsaved: the overlap check sees it
                from soccer.schedule.autoplace import PlannedPlacement

                placement = PlannedPlacement(
                    change.match,
                    change.start,
                    change.field,
                    [(ref, "main") for ref in change.referees],
                )
                overlaps = [
                    {"code": other.code, "url": schedule_url(other)}
                    for other in overlapping_matches(placement)
                ]
            return JsonResponse(
                {
                    "valid": not errors,
                    "errors": errors,
                    "overlaps": overlaps,
                    "needs_confirm": needs_confirm,
                    "level": level,
                },
                status=200,
            )
        if errors:
            return self.render_form(
                form,
                errors=errors,
                status=409 if stale else 400,
                needs_confirm=needs_confirm,
                confirm_kinds=confirm_kinds,
                level=level,
                resolved_placement=resolved_placement,
            )
        messages.success(request, f"Schedule updated for {self.get_match().code}.")
        return redirect(safe_next_url(request) or stage_schedule_url(self.get_match().stage))


def _confirmed_kinds(post):
    """The warning kinds a confirmation covers (see ``registry.confirmed_from_post``)."""
    return registry.confirmed_from_post(post)


class StageScheduleView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    """The old stage schedule page. Its batch box and per-row editors are gone: selecting
    matches and dragging them on the calendar replaces them (CONCEPT2-3 b), so the page sends
    everyone to the fixtures page's calendar."""

    required_caps = Cap.SCHEDULE_EDIT

    def get(self, request, *args, **kwargs):
        return redirect(stage_schedule_url(self.stage))

    def post(self, request, *args, **kwargs):
        return redirect(stage_schedule_url(self.stage))
