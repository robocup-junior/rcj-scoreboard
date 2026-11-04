"""Host scheduling controls with live previews and all-or-nothing batch shifts."""

import datetime
import zoneinfo
from urllib.parse import urlencode

from django.contrib import messages
from django.db.models import F
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.nav import safe_next_url
from core.roles import Cap
from soccer import warnings as registry
from soccer.assignments import needs_referee, required_referees
from soccer.schedule_changes import (
    KEEP_SLOT,
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
    overlapping_matches,
    resolve_match,
)
from soccer.schedule_forms import BatchShiftForm, MatchScheduleForm
from soccer.scheduling import effective_match_duration
from soccer.services.match_writes import parse_version
from soccer.views.match_edit import MatchMixin


def schedule_url(match):
    return reverse(
        "soccer:match_schedule",
        kwargs={"slug": match.stage.league.tournament.slug, "code": match.code},
    )


def stage_schedule_url(stage):
    return reverse(
        "soccer:stage_schedule",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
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
                saved_end=(match.scheduled_start + effective_match_duration(match))
                if match.scheduled_start
                else None,
                return_url=safe_next_url(self.request) or stage_schedule_url(match.stage),
                next_url=safe_next_url(self.request),
                calendar_pick_url=calendar_pick_url(match),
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
                    resolve_match(self.get_match(), version=version, actor=request.user)
                except ScheduleChangeError as exc:
                    errors, stale = exc.errors, exc.stale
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
                from soccer.scheduling import PlannedPlacement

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
            )
        messages.success(request, f"Schedule updated for {self.get_match().code}.")
        return redirect(safe_next_url(request) or stage_schedule_url(self.get_match().stage))


def _confirmed_kinds(post):
    """The warning kinds a confirmation covers: those posted back with the confirm button.

    The amber button (``confirm_blocked``) covers amber kinds only. A red kind (a team in two
    places at once) needs the stronger button (``confirm_red``). A bare confirmation without
    posted kinds accepts nothing, so only warnings the host was shown are ever waved through.
    """
    posted = frozenset(post.getlist("confirm_kinds"))
    if post.get("confirm_red") == "1":
        return posted & registry.CONFIRMABLE_KINDS
    if post.get("confirm_blocked") == "1":
        return posted & registry.AMBER_KINDS
    return frozenset()


class StageScheduleView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    required_caps = Cap.SCHEDULE_EDIT

    def get_matches(self):
        return list(
            self.stage.matches.filter(is_bye=False)
            .select_related("stage__league__tournament", "home_team", "away_team", "field")
            .prefetch_related("match_referees__referee")
            .order_by(F("scheduled_start").asc(nulls_first=True), "sequence", "id")
        )

    def render_page(
        self,
        *,
        batch_form=None,
        errors=(),
        status=200,
        needs_confirm=False,
        confirm_kinds=frozenset(),
        level=None,
    ):
        manage_refs = Cap.REFEREES_MANAGE in self.staff.caps(self.league)
        selected = (
            set(self.request.POST.getlist("matches")) if self.request.method == "POST" else set()
        )
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        required = required_referees(self.stage)
        rows = []
        for match in self.get_matches():
            can_shift = (
                match.status == "scheduled"
                and match.scheduled_start is not None
                and match.field_id is not None
            )
            rows.append(
                {
                    "match": match,
                    "form": MatchScheduleForm(match=match, can_manage_referees=manage_refs),
                    "url": schedule_url(match),
                    "day": match.scheduled_start.astimezone(tz).date()
                    if match.scheduled_start
                    else None,
                    "end": match.scheduled_start + effective_match_duration(match)
                    if match.scheduled_start
                    else None,
                    "can_shift": can_shift,
                    "needs_referee": needs_referee(
                        match, len(match.match_referees.all()), required
                    ),
                    "selected": can_shift and str(match.pk) in selected,
                    "submitted_version": self.request.POST.get(f"version_{match.pk}", match.version)
                    if status == 409
                    else match.version,
                }
            )
        # Matches still to be played without a time come first, under "Not scheduled";
        # cancelled or finished ones without a time follow under their own heading.
        rows.sort(
            key=lambda row: 0 if row["match"].is_unscheduled else 1 if row["day"] is None else 2
        )
        return render(
            self.request,
            "soccer/stage_schedule.html",
            self.get_context_data(
                rows=rows,
                batch_form=batch_form or BatchShiftForm(),
                schedule_errors=errors,
                schedule_stale=status == 409,
                schedule_needs_confirm=needs_confirm,
                schedule_confirm_kinds=sorted(confirm_kinds),
                schedule_level=level,
                can_manage_referees=manage_refs,
                shiftable_count=sum(row["can_shift"] for row in rows),
                selected_count=sum(row["selected"] for row in rows),
                unscheduled_count=sum(row["match"].is_unscheduled for row in rows),
                needs_referee_count=sum(row["needs_referee"] for row in rows),
                changes_count=sum(row["match"].publish_state == "changed" for row in rows),
            ),
            status=status,
        )

    def get(self, request, *args, **kwargs):
        return self.render_page()

    def post(self, request, *args, **kwargs):
        form = BatchShiftForm(request.POST)
        errors = []
        stale = False
        needs_confirm = False
        confirm_kinds = frozenset()
        level = None
        if form.is_valid():
            selected = request.POST.getlist("matches")
            matches = {str(match.pk): match for match in self.get_matches()}
            if (
                not selected
                or len(selected) != len(set(selected))
                or any(pk not in matches for pk in selected)
            ):
                errors = ["Select one or more matches from this stage, each only once."]
            else:
                changes = []
                for pk in selected:
                    match = matches[pk]
                    version = parse_version({"version": request.POST.get(f"version_{pk}")})
                    if version is None or match.scheduled_start is None or match.field_id is None:
                        errors.append(
                            f"{match.code}: only scheduled matches with a kickoff and field can be shifted. Reload if this changed."
                        )
                    else:
                        changes.append(
                            ScheduleChange(
                                match,
                                version,
                                match.scheduled_start
                                + datetime.timedelta(minutes=form.cleaned_data["minutes"]),
                                match.field,
                            )
                        )
                if not errors:
                    try:
                        change_schedule(
                            changes,
                            actor=request.user,
                            confirmed_kinds=_confirmed_kinds(request.POST),
                            check_five_minutes=True,
                        )
                    except ScheduleChangeError as exc:
                        errors, stale, needs_confirm = exc.errors, exc.stale, exc.needs_confirm
                        confirm_kinds, level = exc.confirm_kinds, exc.level
        else:
            errors = [str(error) for field_errors in form.errors.values() for error in field_errors]
        if errors:
            return self.render_page(
                batch_form=form,
                errors=errors,
                status=409 if stale else 400,
                needs_confirm=needs_confirm,
                confirm_kinds=confirm_kinds,
                level=level,
            )
        messages.success(
            request, f"Shifted {len(changes)} matches by {form.cleaned_data['minutes']} minutes."
        )
        return redirect(stage_schedule_url(self.stage))
