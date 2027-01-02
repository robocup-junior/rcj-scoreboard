"""Auto-place action (``schedule.edit``): confirm page with a dry-run preview, POST fills the schedule.

A run lands on the stage's Progress page, which shows the placed matches and the next step
(#376); the old report URL redirects there.
"""

import datetime
import zoneinfo
from dataclasses import dataclass, field
from typing import NamedTuple

from auditlog.models import LogEntry
from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils import dateformat
from django.utils.functional import cached_property
from django.utils.http import urlencode
from django.views.generic import View

from core.activity.audit import log_change
from core.calendar.hours import TournamentHours, tournament_days
from core.forms.datetime import localize_datetime_fields
from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.models import Field
from core.roles import Cap
from core.web.actions import (
    ActionPlan,
    SessionReportMixin,
    StageActionView,
    fix_link,
    stage_type_label,
    stage_url,
)
from core.web.nav import append_next, safe_next_url
from soccer.importance import ImportanceContext, match_importance
from soccer.models import Match, MatchReferee, Referee, ScheduleTemplate, SoccerStageConfig
from soccer.schedule import warnings as registry
from soccer.schedule.autoplace import _lock_tournament_rows, autoplace_stage, predict_autoplace
from soccer.schedule.changes import ScheduleChangeError, rest_minutes
from soccer.schedule.report import UnplacedReason
from soccer.schedule.timing import referees_per_match_for

_UNPLACED_REASON_LABELS = {
    UnplacedReason.TEAMS_NOT_RESOLVED.value: "Teams not yet resolved",
    UnplacedReason.NO_VALID_SLOT.value: "No valid field + time slot",
    UnplacedReason.INSUFFICIENT_REFEREES.value: "Not enough eligible referees",
    UnplacedReason.WAITS_FOR_SCHEDULE.value: "Waits for earlier matches to get a time",
    UnplacedReason.TEAM_REST.value: registry.get(registry.TEAM_REST).unplaced,
    UnplacedReason.TEAM_EVENT.value: registry.get(registry.TEAM_EVENT_OVERLAP).unplaced,
    UnplacedReason.OUTSIDE_WINDOW.value: "No free slot in the times you picked",
}


SESSION_KEY_PREFIX = "autoplace_report_"
TIME_FORMAT = "D j M H:i T"  # as on Progress: "Fri 1 May 10:30 CEST"

# ``action`` values the confirm page can post besides a plain Auto-place.
ACTION_RESET = "reset"
ACTION_WITHOUT_REFEREES = "without_referees"
ACTION_USE_DEFAULT_REFEREES = "default_referees"

# The query parameters of the time window: "Not before" and "Not after".
WINDOW_PARAMS = ("from", "until")
# "Show": preview what was picked, without scheduling.
ACTION_SHOW = "show"
# The page's main form; controls elsewhere on the page join it by this id.
FORM_ID = "action-confirm-form"


class _WindowForm(forms.Form):
    """The optional time window of a run, typed on the tournament's clock."""

    def __init__(self, data, tournament):
        super().__init__(data)
        # Built here: ``from`` cannot be a class attribute.
        for name, label in zip(WINDOW_PARAMS, ("Not before", "Not after"), strict=True):
            self.fields[name] = forms.DateTimeField(required=False, label=label)
        localize_datetime_fields(self, tournament, *WINDOW_PARAMS)
        for name in WINDOW_PARAMS:
            self.fields[name].widget.attrs["form"] = FORM_ID

    def clean(self):
        cleaned = super().clean()
        start, end = (cleaned.get(name) for name in WINDOW_PARAMS)
        if start and end and end <= start:
            self.add_error("until", "“Not after” must be later than “Not before”.")
        return cleaned

    @property
    def window(self):
        """``(start, end)`` of a valid form, None where that side is open."""
        return tuple(self.cleaned_data[name] for name in WINDOW_PARAMS)


class _ProposedRow(NamedTuple):
    match_code: str
    start_iso: str
    field_name: str
    referee_names: str
    time_label: str = ""
    # "1 of 2 referees" when the match was placed with fewer referees than asked for.
    staffing_label: str = ""
    match_pk: int = 0
    # How much the match matters to the referee planner, 0 to 1 (read-only, #382), and why.
    importance: str = ""
    importance_why: str = ""
    # "placed in a soft block: Lunch meeting" when the second pass used a soft block (#411).
    warning_label: str = ""
    match_number: int | None = None


def _time_label(start: datetime.datetime, tz_name: str) -> str:
    return dateformat.format(start.astimezone(zoneinfo.ZoneInfo(tz_name)), TIME_FORMAT)


def _no_referees_yet(tournament) -> bool:
    """No active referee in the whole tournament: staffing is not started, not short."""
    return not Referee.objects.filter(tournament=tournament, active=True).exists()


def _proposed_row(
    placement, tz_name: str, ctx: ImportanceContext, *, quiet_staffing: bool = False
) -> _ProposedRow:
    importance = match_importance(placement.match, ctx)
    return _ProposedRow(
        match_code=placement.match.code,
        match_number=placement.match.number,
        start_iso=placement.start.isoformat(timespec="minutes"),
        field_name=placement.field.name,
        referee_names=", ".join(ref.person.full_name for ref, _role in placement.assignments),
        time_label=_time_label(placement.start, tz_name),
        staffing_label=(
            f"{len(placement.assignments)} of {placement.required} referees"
            if placement.understaffed and not quiet_staffing
            else ""
        ),
        match_pk=placement.match.pk,
        importance=f"{importance.value:.2f}",
        importance_why=importance.why,
        warning_label="; ".join(placement.warnings),
    )


class _UnplacedRow(NamedTuple):
    match_code: str
    reason_label: str
    detail_text: str


def _unplaced_detail_text(reason: str, detail: dict) -> str:
    if reason in (
        UnplacedReason.WAITS_FOR_SCHEDULE.value,
        UnplacedReason.TEAM_REST.value,
        UnplacedReason.TEAM_EVENT.value,
        UnplacedReason.OUTSIDE_WINDOW.value,
    ):
        return str(detail.get("message", ""))
    if reason != UnplacedReason.INSUFFICIENT_REFEREES.value:
        return ""
    iso = detail.get("attempted_start_iso", "")
    when = iso[:16].replace("T", " ")
    field_name = detail.get("attempted_field_name", "?")
    return (
        f"{detail.get('available', 0)} of {detail.get('required', 0)} needed "
        f"at {field_name} · {when}"
    )


def _unplaced_row(unplaced) -> _UnplacedRow:
    reason = unplaced.reason.value
    return _UnplacedRow(
        match_code=unplaced.match.code,
        reason_label=_UNPLACED_REASON_LABELS.get(reason, reason),
        detail_text=_unplaced_detail_text(reason, dict(unplaced.detail or {})),
    )


@dataclass(kw_only=True)
class AutoplacePlan(ActionPlan):
    stage_type_display: str
    pending_match_count: int
    total_match_count: int
    field_window_count: int
    field_window_hours: float
    eligible_referee_count: int
    required_referee_count: int = 1
    # Where ``required_referee_count`` comes from: "stage" (this stage's override) or "tournament".
    referee_count_source: str = "tournament"
    tournament_referee_count: int | None = None
    # Matches with no time that auto-place will never place: cancelled ones.
    cancelled_match_count: int = 0
    understaffed_warning: str = ""
    referee_list_url: str = ""
    # Matches with a time, and matches "Clear the schedule and re-run" would clear and re-place.
    timed_match_count: int = 0
    clearable_match_count: int = 0
    # The same matches by code, and how many referee assignments the reset removes with them.
    clearable_match_codes: list[str] = field(default_factory=list)
    clearable_referee_count: int = 0
    referee_settings_url: str = ""
    # ``[(round index, matches still to place)]`` when the stage has several rounds to place,
    # and the round the host picked (None: the whole stage).
    rounds: list[tuple[int, int]] = field(default_factory=list)
    selected_round: int | None = None
    window_form: _WindowForm | None = None
    proposed_placed: list[_ProposedRow] = field(default_factory=list)
    proposed_unplaced: list[_UnplacedRow] = field(default_factory=list)

    @property
    def round_choices(self) -> list[tuple[str, str]]:
        """The "What to schedule" pick list: the whole stage, or one round."""
        return [
            ("", f"The whole stage ({len(self.rounds)} rounds)"),
            *(
                (str(i), f"Round {i} only ({n} match{'es' if n != 1 else ''})")
                for i, n in self.rounds
            ),
        ]

    @property
    def window_refused(self) -> bool:
        return self.window_form is not None and not self.window_form.is_valid()

    @property
    def can_run(self) -> bool:
        return self.pending_match_count > 0 and not self.window_refused and super().can_run

    @property
    def nothing_to_place(self) -> bool:
        return self.total_match_count > 0 and self.pending_match_count == 0

    @property
    def reset_replaces(self) -> str:
        """What "Clear the schedule and re-run" removes, in words for the confirmation."""
        codes = self.clearable_match_codes
        shown = ", ".join(codes[:12]) + (f" and {len(codes) - 12} more" if len(codes) > 12 else "")
        n = len(codes)
        refs = self.clearable_referee_count
        return (
            f"the time and field of {n} match{'es' if n != 1 else ''} ({shown}) and "
            f"{refs} referee assignment{'s' if refs != 1 else ''} on them, including "
            "anything set by hand"
        )

    @property
    def can_reset(self) -> bool:
        return (
            self.nothing_to_place
            and self.clearable_match_count > 0
            and not self.window_refused
            and super().can_run
        )

    @property
    def blocked_reason(self) -> str:
        if not self.preconditions.passes:
            return super().blocked_reason
        if self.window_refused:
            return "Correct the times under “What to schedule”."
        if self.nothing_to_place:
            total = self.total_match_count
            cancelled = self.cancelled_match_count
            if cancelled and self.timed_match_count == 0 and cancelled == total:
                if total == 1:
                    return "The stage's only match is cancelled."
                return f"All {total} matches are cancelled."
            if cancelled:
                return f"All {total} matches already have a time or a result, or are cancelled."
            what = "a time" if self.timed_match_count == total else "a time or a result"
            if total == 1:
                return f"The stage's only match already has {what}."
            return f"All {total} matches already have {what}."
        return "There are no matches to schedule."

    @property
    def understaffed_rows(self) -> list[_ProposedRow]:
        return [row for row in self.proposed_placed if row.staffing_label]

    @property
    def summary(self):
        windows = self.field_window_count
        return [
            ("Stage type", self.stage_type_display),
            ("Matches to schedule", f"{self.pending_match_count} / {self.total_match_count}"),
            (
                "Field hours",
                f"{windows} window{pluralize(windows)}, {self.field_window_hours:.1f} h total",
            ),
            ("Eligible referees", self.eligible_referee_count),
        ]


@dataclass
class _AutoplaceReport:
    placed_count: int = 0
    unplaced: list[dict] = field(default_factory=list)
    # ``match_code`` / ``time_label`` / ``field_name`` / ``referee_names`` per placed match.
    placed: list[dict] = field(default_factory=list)
    reset: bool = False
    # Who has no free meal slot in a lunch window after the run.
    lunch_missed: list[str] = field(default_factory=list)
    # Event overlaps the run accepted, one line per overlap (flagged like the ripple preview).
    event_overlaps: list[str] = field(default_factory=list)
    # Events the run kept a match clear of, one line per match.
    event_notes: list[str] = field(default_factory=list)
    # ``[name, match count]`` per referee used: the workload the run leaves.
    referee_loads: list[list] = field(default_factory=list)
    # Matches with no time that were cancelled: why "nothing left to place" can be true.
    cancelled_remaining: int = 0

    @property
    def rest_clashes(self) -> int:
        """Unplaced matches that only fit by breaking a team's rest: the host decides (#388)."""
        return sum(
            1 for row in self.unplaced if row.get("reason") == UnplacedReason.TEAM_REST.value
        )

    @property
    def understaffed(self) -> list[dict]:
        """Placed matches that got fewer referees than the stage asked for."""
        return [row for row in self.placed if row.get("staffing_label")]

    @property
    def soft_placed(self) -> list[dict]:
        """Placed matches that sit in a soft block (the second pass, #411)."""
        return [row for row in self.placed if row.get("warning_label")]

    @property
    def all_waiting_for_teams(self) -> bool:
        """Every unplaced match waits for earlier results; none can be scheduled by hand yet."""
        return bool(self.unplaced) and all(
            row.get("reason")
            in (UnplacedReason.WAITS_FOR_SCHEDULE.value, UnplacedReason.TEAMS_NOT_RESOLVED.value)
            for row in self.unplaced
        )


def pop_report(request, stage) -> _AutoplaceReport | None:
    """The report the last auto-place POST stashed for ``stage``, consumed on first read."""
    from core.web.actions import pop_session_report

    return pop_session_report(request.session, f"{SESSION_KEY_PREFIX}{stage.pk}", _AutoplaceReport)


def _fields_page(tournament) -> str:
    """The Fields & rooms page on the soccer fields: where their hours are painted."""
    url = reverse("tournament:locations", kwargs={"slug": tournament.slug})
    return f"{url}?sport=soccer"


def unplaced_fixes(stage, report: _AutoplaceReport) -> list[dict]:
    """Fix links for the reasons in ``report``; the referee ones return to auto-place via
    ``next``."""
    tournament = stage.league.tournament
    back = stage_url(stage, "tournament:stage_autoplace_confirm")
    reasons = {row.get("reason") for row in report.unplaced}
    fixes = []
    if UnplacedReason.INSUFFICIENT_REFEREES.value in reasons:
        fixes.append(
            {
                "url": append_next(
                    reverse("tournament:referee_list", kwargs={"slug": tournament.slug}), back
                ),
                "label": "Add referees",
                "cap": Cap.REFEREES_MANAGE,
            }
        )
        fixes.append(
            {
                "url": append_next(
                    reverse("tournament:schedule_settings", kwargs={"slug": tournament.slug}),
                    back,
                ),
                "label": "Change referees per match",
                "cap": Cap.TOURNAMENT_SETTINGS,
            }
        )
    if UnplacedReason.NO_VALID_SLOT.value in reasons:
        fixes.append(
            {
                "url": _fields_page(tournament),
                "label": "Add field hours",
                "cap": Cap.TOURNAMENT_FIELDS_MANAGE,
            }
        )
    return fixes


def _eligible_referee_count(stage) -> int:
    return (
        Referee.objects.filter(
            tournament=stage.league.tournament,
            active=True,
            league_eligibilities__league=stage.league,
            person__availability__isnull=False,
        )
        .distinct()
        .count()
    )


def _field_window_summary(stage) -> tuple[int, float]:
    """(window count, total hours) over fields the stage's league may use."""
    count = 0
    seconds = 0.0
    tournament = stage.league.tournament
    fields = list(Field.usable_by(stage.league).filter(is_test=False))
    hours = TournamentHours(tournament, fields)
    for pitch in fields:
        for day in tournament_days(tournament):
            for starts_at, ends_at in hours.placement(pitch, stage.league, day):
                count += 1
                start = datetime.datetime.combine(day, starts_at)
                end = datetime.datetime.combine(day, ends_at)
                seconds += (end - start).total_seconds()
    return count, seconds / 3600.0


def _field_not_listing(league) -> Field | None:
    """A field of ``league``'s sport when such fields exist and none may host the league: each
    lists other leagues (``Field.usable_by``). ``None`` when a field may host it, or none
    exists."""
    if Field.usable_by(league).filter(is_test=False).exists():
        return None
    return Field.objects.filter(
        tournament_id=league.tournament_id, group=Field.group_for(league), is_test=False
    ).first()


def _pending_rounds(stage) -> list[tuple[int, int]]:
    """``[(round index, matches without a time)]`` of a stage that has more than one round."""
    rows = (
        Match.objects.filter(
            stage=stage,
            status=Match.Status.SCHEDULED,
            scheduled_start__isnull=True,
            stage_round__isnull=False,
        )
        .values_list("stage_round__index")
        .annotate(n=Count("pk"))
        .order_by("stage_round__index")
    )
    rounds = [(index, n) for index, n in rows]
    return rounds if len(rounds) > 1 else []


def build_plan(
    stage, round_index: int | None = None, window_form: _WindowForm | None = None
) -> AutoplacePlan:
    """Pure read; the dry-run preview only runs once every precondition passes.

    ``round_index`` limits what is placed (and previewed) to one round of the stage, a valid
    ``window_form`` to its time window. An invalid one refuses the run.
    """
    tournament = stage.league.tournament
    matches = Match.objects.filter(stage=stage)
    total = matches.count()
    rounds = _pending_rounds(stage)
    if round_index not in {index for index, _n in rounds}:
        round_index = None
    scoped = matches.filter(stage_round__index=round_index) if round_index is not None else matches
    windows, hours = _field_window_summary(stage)
    referees = _eligible_referee_count(stage)
    scheduled = scoped.filter(status=Match.Status.SCHEDULED)
    settings_url = append_next(
        reverse("tournament:schedule_settings", kwargs={"slug": tournament.slug}),
        stage_url(stage, "tournament:stage_autoplace_confirm"),
    )
    clearable = scheduled.filter(Q(scheduled_start__isnull=False) | Q(field__isnull=False))
    plan = AutoplacePlan(
        stage_type_display=stage_type_label(stage),
        pending_match_count=scheduled.filter(scheduled_start__isnull=True).count(),
        total_match_count=total,
        field_window_count=windows,
        field_window_hours=hours,
        eligible_referee_count=referees,
        timed_match_count=matches.filter(scheduled_start__isnull=False).count(),
        rounds=rounds,
        selected_round=round_index,
        window_form=window_form,
        cancelled_match_count=matches.filter(
            status=Match.Status.CANCELLED, scheduled_start__isnull=True
        ).count(),
        # Exactly what ``autoplace_stage(mode="reset")`` clears.
        clearable_match_count=clearable.count(),
        clearable_match_codes=list(
            clearable.order_by("scheduled_start", "id").values_list("code", flat=True)
        ),
        clearable_referee_count=MatchReferee.objects.filter(match__in=clearable).count(),
        referee_settings_url=settings_url,
        referee_list_url=append_next(
            reverse("tournament:referee_list", kwargs={"slug": tournament.slug}),
            stage_url(stage, "tournament:stage_autoplace_confirm"),
        ),
    )
    checks = plan.preconditions
    # Only the referee and schedule-settings pages honour ``next`` (validated in core.web.nav), so
    # only their fix links promise a round-trip back here.
    generate = fix_link(stage, "tournament:stage_generate_fixtures_confirm", "Generate fixtures")

    checks.check(
        stage.entries.filter(frozen_at__isnull=False).exists(),
        "Team list locked",
        fail_detail="Generate fixtures first; automatic scheduling runs after generation.",
        **generate,
    )
    checks.check(
        total > 0,
        "Stage has matches",
        f"{plan.pending_match_count} of {total} unscheduled.",
        "No matches in this stage; generate fixtures first.",
        **generate,
    )
    template = None
    try:
        template = tournament.schedule_template
    except ScheduleTemplate.DoesNotExist:
        checks.fail(
            "Schedule template configured",
            "Tournament has no schedule template. Re-create the tournament or check the "
            "post-save signal.",
        )
    else:
        checks.ok("Schedule template configured")
        plan.required_referee_count, plan.referee_count_source = referees_per_match_for(stage)
        plan.tournament_referee_count = template.referees_per_match
        checks.check(
            template.autoplace_enabled,
            "Automatic scheduling enabled",
            fail_detail="Enable automatic scheduling on the tournament's schedule template.",
            fix_url=settings_url,
            fix_label="Edit schedule settings",
            fix_cap=Cap.TOURNAMENT_SETTINGS,
        )
    try:
        zoneinfo.ZoneInfo(tournament.timezone)
        checks.ok("Timezone valid")
    except zoneinfo.ZoneInfoNotFoundError:
        checks.fail(
            "Timezone valid",
            f"Tournament timezone {tournament.timezone!r} is not recognised.",
            fix_url=reverse("tournament:edit", kwargs={"slug": tournament.slug}),
            fix_label="Edit tournament settings",
            fix_cap=Cap.TOURNAMENT_SETTINGS,
        )
    unlisted = None if windows else _field_not_listing(stage.league)
    if unlisted:
        # The fields may have hours, but none is this league's (a league added after them).
        checks.fail(
            "Field hours present",
            f"No field lists {stage.league.abbrev} under “Leagues that play here”, so this "
            f"league has no field hours. Open a field, for example {unlisted.name}, and pick "
            "the league there.",
            fix_url=f"{_fields_page(tournament)}&location={unlisted.pk}",
            fix_label="Pick the leagues of a field",
            fix_cap=Cap.TOURNAMENT_FIELDS_MANAGE,
        )
    else:
        checks.check(
            windows > 0,
            "Field hours present",
            f"{windows} window{pluralize(windows)}.",
            "No field hours in the stage's date range; add hours.",
            fix_url=_fields_page(tournament),
            fix_label="Add field hours",
            fix_cap=Cap.TOURNAMENT_FIELDS_MANAGE,
        )
    required = plan.required_referee_count
    quiet_staffing = _no_referees_yet(tournament)
    if quiet_staffing and required:
        # One hint for the whole tournament, not a warning on every match (W-26).
        plan.understaffed_warning = (
            "No referees have been added to this tournament yet, so the matches are scheduled "
            "without referees. Add referees (or approve join requests) and run the referee "
            "plan afterwards."
        )
        checks.warn("Referee availability present", plan.understaffed_warning)
    elif referees >= required:
        checks.ok(
            "Referee availability present", f"{referees} eligible referee{pluralize(referees)}."
        )
    else:
        # Not a blocker: auto-place still places the matches, with the referees available.
        plan.understaffed_warning = (
            f"{referees} active league-eligible referee{pluralize(referees)} with availability; "
            f"each match needs {required}. Matches are still scheduled, with the referees "
            "available, and listed as understaffed."
        )
        checks.warn("Referee availability present", plan.understaffed_warning)
    if not checks.passes or plan.window_refused:
        return plan

    # No ValueError guard: every input predict_autoplace rejects is gated above, and a
    # drift should 500 loudly rather than show a green button that fails on POST.
    window = None if window_form is None else window_form.window
    preview = predict_autoplace(stage, round_index=round_index, window=window)
    ctx = ImportanceContext()
    plan.proposed_placed = [
        _proposed_row(p, tournament.timezone, ctx, quiet_staffing=quiet_staffing)
        for p in preview.placed
    ]
    plan.proposed_unplaced = [_unplaced_row(u) for u in preview.unplaced]
    return plan


class StageAutoplaceView(StageActionView, SessionReportMixin):
    template_name = "stage/autoplace_confirm.html"
    title = "Schedule automatically"
    error_title = "Automatic scheduling failed."
    submit_label = "Auto-place"
    post_url_name = "tournament:stage_autoplace_confirm"
    session_key_prefix = SESSION_KEY_PREFIX

    def _typed(self, name: str) -> str:
        """``name`` from the posted body, else from the address. A posted blank stays blank."""
        source = self.request.POST if name in self.request.POST else self.request.GET
        return source.get(name, "")

    @property
    def round_index(self) -> int | None:
        """The round the host picked (``round=N``), None for the whole stage."""
        raw = self._typed("round")
        return int(raw) if raw.isdecimal() else None

    def _picked(self, round_index: int | None) -> dict[str, str]:
        """The round and time window as query parameters, blanks left out."""
        picked = {"round": str(round_index)} if round_index is not None else {}
        picked.update((name, value) for name, value in self.window_values.items() if value)
        return picked

    def _page_with(self, picked: dict[str, str]) -> str:
        url = self.url(self.post_url_name)
        return f"{url}?{urlencode(picked)}" if picked else url

    @cached_property
    def window_values(self) -> dict[str, str]:
        """The time window as typed (``from=…&until=…``)."""
        return {name: self._typed(name) for name in WINDOW_PARAMS}

    @cached_property
    def window_form(self) -> _WindowForm:
        return _WindowForm(self.window_values, self.tournament)

    def build_plan(self):
        return build_plan(self.stage, self.round_index, self.window_form)

    def get_context_data(self, plan=None, **kwargs):
        context = super().get_context_data(
            plan=plan,
            # Schedule settings are tournament-wide: checked outside the league, as that view does.
            can_change_settings=Cap.TOURNAMENT_SETTINGS in self.staff.caps(),
            **kwargs,
        )
        # Every form on the page (place, clear, referee setting) keeps what was picked.
        picked = self._picked(context["plan"].selected_round)
        context.update(
            picked=picked,
            post_url=self._page_with(picked),
            round_attrs={"form": FORM_ID},
            form_id=FORM_ID,
        )
        return context

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action", "")
        if action == ACTION_SHOW:
            picked = self._picked(self.round_index)
            if back := safe_next_url(request):
                picked["next"] = back
            return redirect(self._page_with(picked))
        if action in (ACTION_WITHOUT_REFEREES, ACTION_USE_DEFAULT_REFEREES):
            return self._set_stage_referees(0 if action == ACTION_WITHOUT_REFEREES else None)
        reset = action == ACTION_RESET
        if not self.window_form.is_valid():
            # The page shows what is wrong next to the inputs; nothing runs.
            return self.render_to_response(self.get_context_data())
        try:
            with transaction.atomic():
                # A stale confirm page must not run what the checks now refuse, plain or reset.
                plan, refused = self._refuse(reset=reset)
                if refused is not None:
                    return refused
                result = autoplace_stage(
                    self.stage,
                    mode=ACTION_RESET if reset else "fill",
                    actor=request.user,
                    round_index=plan.selected_round,
                    window=self.window_form.window,
                )
                lines = [
                    f"{p.match.code}: "
                    f"{registry.sentence(registry.SHORT_NOTICE, minutes=rest_minutes(p.match))}"
                    for p in result.short_notice
                ]
                if lines and registry.SHORT_NOTICE not in registry.confirmed_from_post(
                    request.POST
                ):
                    raise ScheduleChangeError(
                        lines,
                        needs_confirm=True,
                        confirm_kinds={registry.SHORT_NOTICE},
                        level=registry.AMBER,
                    )
                for placement in result.short_notice:
                    log_change(
                        placement.match,
                        action=LogEntry.Action.UPDATE,
                        actor=request.user,
                        changes={"confirmed_short_notice": ["", str(placement.start)]},
                    )
        except ScheduleChangeError as exc:
            # Leaving the transaction rolls back the whole fill/reset before asking.
            plan = self.build_plan()
            ctx = ImportanceContext()
            plan.proposed_placed = [
                _proposed_row(p, self.tournament.timezone, ctx) for p in result.placed
            ]
            plan.proposed_unplaced = [_unplaced_row(u) for u in result.unplaced]
            return self.render_to_response(
                self.get_context_data(
                    plan=plan,
                    autoplace_confirm={
                        "lines": exc.errors,
                        "kinds": sorted(exc.confirm_kinds),
                        "level": exc.level,
                        "action": ACTION_RESET if reset else "fill",
                    },
                )
            )
        except ValueError as exc:
            return self.render_error(str(exc))
        tz_name = self.stage.league.tournament.timezone
        ctx = ImportanceContext()
        quiet = _no_referees_yet(self.stage.league.tournament)
        self.stash_report(
            _AutoplaceReport(
                placed_count=result.placed_count,
                unplaced=[
                    {
                        **_unplaced_row(u)._asdict(),
                        "reason": u.reason.value,
                        "detail": dict(u.detail),
                    }
                    for u in result.unplaced
                ],
                placed=[
                    _proposed_row(p, tz_name, ctx, quiet_staffing=quiet)._asdict()
                    for p in result.placed
                ],
                reset=reset,
                lunch_missed=list(result.lunch_missed),
                event_overlaps=list(result.event_overlaps),
                event_notes=list(result.event_notes),
                referee_loads=[list(load) for load in result.referee_loads],
                cancelled_remaining=Match.objects.filter(
                    stage=self.stage, status=Match.Status.CANCELLED, scheduled_start__isnull=True
                ).count(),
            )
        )
        if back := safe_next_url(request):
            # Sent here from the stage's fixtures page: say what happened there, and go back.
            n_left = len(result.unplaced)
            text = f"Scheduled automatically {result.placed_count} match{pluralize(result.placed_count, 'es')}."
            if n_left:
                text += f" {n_left} could not be scheduled; schedule them by hand or see Progress."
            (messages.warning if n_left else messages.success)(request, text)
            return redirect(back)
        # Progress shows what was placed and what's next; no flash, the report panel says it.
        return redirect(self.url("soccer:stage_progress"))

    def _refuse(self, *, reset: bool):
        """The error page when a run may not go ahead, checked under the locks the run takes.

        A field window, referee or setting changed after the page loaded must not let a run
        place with what is gone (or a reset clear a schedule it cannot rebuild). The referee
        rows are locked with the schedule rows, so a referee deactivated meanwhile either
        waits for the run or is seen by this check. The schedule settings are locked and read
        again too: a save that turns auto-placement off either waits or is seen here.
        """
        _lock_tournament_rows(self.stage)
        list(
            Referee.objects.select_for_update(of=("self",))
            .filter(tournament=self.stage.league.tournament)
            .order_by("pk")
        )
        tournament = self.stage.league.tournament
        template = (
            ScheduleTemplate.objects.select_for_update().filter(tournament=tournament).first()
        )
        if template is not None:
            tournament.schedule_template = template  # the plan and the reset both read this one
        plan = self.build_plan()
        if reset:
            if plan.can_reset:
                return plan, None
            return plan, self.render_error(
                "Nothing was cleared: the schedule can only be re-run once every match "
                "has a time and the checks below pass.",
                plan=plan,
            )
        if plan.preconditions.passes:
            return plan, None
        return plan, self.render_error(
            "Nothing was scheduled: a check below no longer passes.", plan=plan
        )

    def _set_stage_referees(self, count: int | None):
        """Set (0) or clear (``None``) this stage's referees-per-match override.

        The tournament's schedule setting is untouched. The save is audit-logged, and runs
        under the schedule locks so it cannot interleave with a reset or a placement.
        """
        if Cap.TOURNAMENT_SETTINGS not in self.staff.caps():
            raise PermissionDenied("Only organizers can change referees per match.")
        with transaction.atomic():
            _lock_tournament_rows(self.stage)
            config = SoccerStageConfig.objects.select_for_update().filter(stage=self.stage).first()
            if config is None:
                return self.render_error("This stage has no soccer configuration to change.")
            if config.referees_per_match != count:
                config.referees_per_match = count
                config.save(update_fields=["referees_per_match"])
        if count is None:
            text = "This stage now uses the tournament's referees per match."
        else:
            text = (
                "This stage is set to 0 referees per match; other stages and the tournament "
                "setting are unchanged. Check the preview below, then schedule automatically. Assign "
                "referees per match later on the stage schedule."
            )
        messages.success(self.request, text)
        return redirect(self._page_with(self._picked(self.round_index)))


class StageAutoplaceReportView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    """The old report page: its content now sits on Progress, so old links land there.

    GET only, like the page it replaces (``RedirectView`` would also answer unsafe methods).
    """

    required_caps = Cap.SCHEDULE_EDIT

    def get(self, request, *args, **kwargs):
        return redirect(self.url("soccer:stage_progress"))
