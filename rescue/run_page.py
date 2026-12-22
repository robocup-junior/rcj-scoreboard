"""The Rescue run page (#553): one run's time, field, map and judge, the team's day around it and
the small calendar, opened from the calendar (double-click or Enter on a run) and the stage's runs.

Saving a new time, field or judge goes through the calendar's own run move check and write
(``rescue.calendar_moves.check_run_change`` and ``commit_run_move``): the same refusals, amber
clashes with a confirmation, the stronger one for a played run, the version check (409) and the
archive lock (423). Results are entered on the judge screens and the run's result form.
"""

from __future__ import annotations

import copy
import datetime
import zoneinfo

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views.generic import View

from core.archive import TournamentArchived
from core.concurrency import Stale, token_for, token_matches
from core.forms.datetime import localize_datetime_fields
from core.mixins import CapabilityRequiredMixin, StageScopedMixin, archived_response
from core.models import Field, User
from core.numbering import order_choices_naturally
from core.people import service as people
from core.roles import Cap
from core.web.nav import safe_next_url
from core.web.widgets import PickList
from rescue.calendar_moves import (
    PLAYED,
    check_run_change,
    commit_run_move,
)
from rescue.judge import flow, signing
from rescue.models import MAP_STAGE_TYPES, RescueRun, RunPerson
from rescue.rules import rescore
from rescue.rules.service import time_limits
from rescue.views.guards import _require_rescue_stage, _require_run_stage

#: The status badge's colour (``.pill`` variants).
STATUS_PILL = {
    RescueRun.Status.PENDING: "mute",
    RescueRun.Status.RUNNING: "warn",
    RescueRun.Status.SCORED: "ok",
    RescueRun.Status.SIGNED: "ok",
    RescueRun.Status.NO_SHOW: "warn",
}


def run_url(run) -> str:
    league = run.stage.league
    return reverse(
        "rescue:stage_run",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": run.stage_id,
            "run_pk": run.pk,
        },
    )


class RunPageForm(forms.Form):
    """Time, field, map and judge of one run. ``version`` is the run's version the page was
    opened at (the calendar's token)."""

    start_time = forms.DateTimeField(required=False, label="Time")
    field = forms.ModelChoiceField(
        queryset=Field.objects.none(),
        label="Field",
        widget=PickList(single=True, rows=8, label="Field"),
    )
    map = forms.ModelChoiceField(
        queryset=None, label="Map", widget=PickList(single=True, label="Map")
    )
    judge = forms.ChoiceField(
        required=False, label="Judge", widget=PickList(single=True, rows=8, label="Judge")
    )
    version = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, *args, run, **kwargs):
        judge = RunPerson.objects.filter(run=run, role=people.JUDGE).first()
        initial = {
            "start_time": run.start_time,
            "field": run.field_id,
            "map": run.map_id,
            "judge": f"user:{judge.user_id}" if judge else "",
            "version": token_for(run),
        }
        super().__init__(*args, initial=initial, **kwargs)
        self.run = run
        league = run.stage.league
        tournament = league.tournament
        localize_datetime_fields(self, tournament, "start_time")
        self.fields["start_time"].label = "Time"
        self.fields[
            "start_time"
        ].help_text = (
            f"Runs {int(run.length.total_seconds() // 60)} minutes. Empty: off the calendar."
        )
        # A field the league may no longer use stays listed while the run is on it; saving
        # there is refused by the move check, which says why.
        self.fields["field"].queryset = Field.objects.filter(
            Q(pk__in=Field.usable_by(league).values("pk")) | Q(pk=run.field_id)
        )
        order_choices_naturally(self.fields["field"])
        if run.stage.stage_type in MAP_STAGE_TYPES:
            self.fields["map"].queryset = run.stage.rescue_maps.all()
            self.fields["map"].label_from_instance = lambda obj: obj.name
            order_choices_naturally(self.fields["map"])
        else:
            del self.fields["map"]  # Simulation runs have no map.
        choices = [("", "Nobody yet")]
        choices += [(p.key, p.name) for p in people.candidates(tournament, people.JUDGE)]
        if judge is not None and f"user:{judge.user_id}" not in dict(choices):
            # No longer holds the role: still shown as picked.
            name = people.user_names(tournament, [judge.user_id]).get(judge.user_id, "")
            choices.append((f"user:{judge.user_id}", name or f"user:{judge.user_id}"))
        self.fields["judge"].choices = choices
        self.fields["judge"].help_text = "People holding the Rescue judge role."

    def judge_id(self) -> int | None:
        found = people.split_key(self.cleaned_data.get("judge") or "")
        return found[1] if found and found[0] == "user" else None


def _confirmed(post) -> set[str]:
    """The kinds the confirm button posted back: amber kinds with the amber button; the played
    run only with the stronger one."""
    kinds = set(post.getlist("confirm_kinds"))
    if post.get("confirm_red") == "1":
        return kinds
    if post.get("confirm_blocked") == "1":
        return kinds - {PLAYED}
    return set()


def _minute(moment):
    return moment.replace(second=0, microsecond=0) if moment is not None else None


def team_day(run, staff) -> list[dict]:
    """What the run's team has on the run's day, in time order: its runs and the calendar items
    for it (those the team does not see marked staff only), the run itself marked current. A
    rescue team plays no matches (a match's teams are of its soccer league). Calendar items
    follow the calendar's draft rule: a viewer who may not see drafts gets the published items
    as published (``core.team_events.feed``)."""
    from core.team_events.display import calendar_events, events_for_team, published_view
    from core.team_events.service import can_edit_event, can_see_drafts, editable_leagues

    if not run.team_id or run.start_time is None:
        return []
    team = run.team
    tournament = run.stage.league.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    local = run.start_time.astimezone(tz)
    day_start = datetime.datetime.combine(local.date(), datetime.time(), tz)
    day_end = day_start + datetime.timedelta(days=1)
    rows = []
    runs = RescueRun.objects.filter(
        team=team, start_time__gte=day_start, start_time__lt=day_end
    ).select_related("stage__league__tournament", "field", "map", "round")
    runs = list(runs)
    limits = time_limits({other.stage_id for other in runs})
    for other in runs:
        rows.append(
            {
                "start": other.start_time,
                "end": other.start_time + other.length_with(limits[other.stage_id]),
                "kind": "Run",
                "title": f"#{other.reference} · {other.stage.name}"
                + (f" · Round {other.round.name}" if other.round_id else ""),
                "where": other.field.name,
                "url": run_url(other),
                "current": other.pk == run.pk,
            }
        )
    seen = {event.pk for event in events_for_team(team, public=False)}
    events = list(calendar_events(tournament, team=team, start=day_start, end=day_end))
    if not can_see_drafts(staff, editable=editable_leagues(staff, tournament)):
        events = published_view([event for event in events if not event.is_draft])
    for event in events:
        if event.is_venue or not (day_start < event.ends_at and event.starts_at < day_end):
            continue
        rows.append(
            {
                "start": event.starts_at,
                "end": event.ends_at,
                "kind": "Calendar item",
                "title": event.name,
                "where": event.place_label,
                "staff_only": event.pk not in seen,
                "cancelled": event.is_cancelled,
                "url": reverse(
                    "tournament:team_event_edit", kwargs={"slug": tournament.slug, "pk": event.pk}
                )
                if can_edit_event(staff, event)
                else None,
            }
        )
    rows.sort(key=lambda row: (row["start"], not row.get("current")))
    return rows


def mini_for(run, staff) -> dict:
    """The small calendar beside the run page, around the run's saved time and field (it then
    follows the form); the run's own card hidden (the page draws it as the one to move)."""
    from core.calendar.component import mini_context

    tournament = run.stage.league.tournament
    where = {"held": [run.field_id]}
    if run.start_time:
        start = run.start_time.astimezone(zoneinfo.ZoneInfo(tournament.timezone))
        minutes = start.hour * 60 + start.minute
        where.update(
            day=start.date().isoformat(),
            start=minutes,
            end=minutes + int(run.length.total_seconds() // 60),
        )
    return mini_context(tournament, staff, hide=f"run:{run.pk}", **where)


class RescueRunView(CapabilityRequiredMixin, StageScopedMixin, View):
    """The run page: anyone planning the league sees it, schedule editors save it."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}
    template_name = "rescue/run.html"

    def get_run(self):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        return get_object_or_404(
            RescueRun.objects.select_related(
                "stage__league__tournament", "team", "field", "map", "round"
            ),
            pk=self.kwargs["run_pk"],
            stage=stage,
        )

    def get(self, request, *args, **kwargs):
        run = self.get_run()
        return self.render_page(run, RunPageForm(run=run))

    def post(self, request, *args, **kwargs):
        run = self.get_run()
        form = RunPageForm(request.POST, run=run)
        if not form.is_valid():
            errors = [
                f"{form.fields[name].label or name}: {error}" if name in form.fields else error
                for name, field_errors in form.errors.items()
                for error in field_errors
            ]
            return self.render_page(run, form, errors=errors, status=400)
        data = form.cleaned_data
        if not token_matches(token_for(run), data["version"]):
            return self._stale(run, form)
        start, location, judge = data["start_time"], data["field"], form.judge_id()
        if _minute(start) == _minute(run.start_time):
            start = run.start_time  # the form shows minutes; seconds stored stay as they are
        current = RunPerson.objects.filter(run=run, role=people.JUDGE).first()
        rescue_map = data.get("map", run.map)
        map_changed = getattr(rescue_map, "pk", None) != run.map_id
        moved = (
            start != run.start_time
            or location.pk != run.field_id
            or judge != (current.user_id if current else None)
            # A played run's map is part of its result: changing it asks like a move.
            # With no round, the map sets how long the run holds its field, team and judge.
            or (map_changed and (run.status in RescueRun.PLAYED_STATUSES or run.round_id is None))
        )
        if moved:
            judges = {user.pk: user for user in User.objects.filter(pk=judge)} if judge else {}
            # Check the run as it will be: with the new map, so with its new length.
            proposed = copy.copy(run)
            proposed.map = rescue_map
            verdict, ask = check_run_change(
                proposed,
                start,
                location,
                _confirmed(request.POST),
                judges=judges,
                resized=proposed.length != run.length,
            )
            if verdict.refused:
                return self.render_page(run, form, errors=verdict.refused, status=400)
            if ask:
                return self.render_page(run, form, ask=ask, status=400)
        try:
            commit_run_move(
                run,
                data["version"],
                start,
                location,
                rescue_map=rescue_map,
                judge=judge,
            )
        except Stale:
            return self._stale(run, form)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        except ValidationError as exc:
            return self.render_page(run, form, errors=exc.messages, status=400)
        messages.success(request, "Run saved.")
        url = run_url(run)
        nxt = safe_next_url(request)
        return redirect(f"{url}?{urlencode({'next': nxt})}" if nxt else url)

    def _stale(self, run, form):
        return self.render_page(
            run,
            form,
            errors=["Someone changed this run after you opened it. Nothing was saved."],
            stale=True,
            status=409,
        )

    def render_page(self, run, form, *, errors=(), ask=None, stale=False, status=200):
        league = run.stage.league
        caps = self.staff.caps(league)
        return render(
            self.request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": league,
                "stage": run.stage,
                "run": run,
                "form": form,
                "status_pill": STATUS_PILL.get(run.status, "mute"),
                "rescored": rescore.after_signing(run),
                "disputed": signing.is_disputed(run),
                "withdrawn_signatures": signing.withdrawn(run),
                # The committee hands a finished run back to the judge (never the seated judge).
                "can_reopen": Cap.LEAGUE_CONFIGURE in caps
                and not self.tournament.is_archived
                and run.stage.stage_type in MAP_STAGE_TYPES
                and run.status in flow.REOPENABLE,
                "can_edit": Cap.SCHEDULE_EDIT in caps and not self.tournament.is_archived,
                "errors": list(errors),
                "ask": ask,
                "ask_kinds": sorted(ask["kinds"]) if ask else [],
                "stale": stale,
                "day": team_day(run, self.staff),
                "run_minutes": int(run.length.total_seconds() // 60),
                "next_url": safe_next_url(self.request),
                "return_url": safe_next_url(self.request)
                or reverse(
                    "rescue:stage_runs",
                    kwargs={
                        "slug": self.tournament.slug,
                        "abbrev": league.abbrev,
                        "pk": run.stage_id,
                    },
                ),
                **mini_for(run, self.staff),
            },
            status=status,
        )
