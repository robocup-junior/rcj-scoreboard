"""Auto-place action (``schedule.edit``): confirm page with a dry-run preview, POST fills the schedule."""

import datetime
import zoneinfo
from dataclasses import dataclass, field
from typing import NamedTuple

from django.contrib import messages
from django.shortcuts import redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse

from core.actions import (
    ActionPlan,
    SessionReportMixin,
    StageActionView,
    StageReportView,
    fix_link,
    match_count,
    stage_type_label,
    stage_url,
)
from core.nav import append_next
from core.roles import Cap
from soccer.models import Match, Referee, ScheduleTemplate
from soccer.scheduling import UnplacedReason, autoplace_stage, predict_autoplace

_UNPLACED_REASON_LABELS = {
    UnplacedReason.TEAMS_NOT_RESOLVED.value: "Teams not yet resolved",
    UnplacedReason.NO_VALID_SLOT.value: "No valid field + time slot",
    UnplacedReason.INSUFFICIENT_REFEREES.value: "Not enough eligible referees",
}


class _ProposedRow(NamedTuple):
    match_code: str
    start_iso: str
    field_name: str
    referee_names: str


class _UnplacedRow(NamedTuple):
    match_code: str
    reason_label: str
    detail_text: str


def _unplaced_detail_text(reason: str, detail: dict) -> str:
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
    proposed_placed: list[_ProposedRow] = field(default_factory=list)
    proposed_unplaced: list[_UnplacedRow] = field(default_factory=list)

    @property
    def can_run(self) -> bool:
        return self.pending_match_count > 0 and super().can_run

    @property
    def summary(self):
        windows = self.field_window_count
        return [
            ("Stage type", self.stage_type_display),
            ("Matches to place", f"{self.pending_match_count} / {self.total_match_count}"),
            (
                "Field availability",
                f"{windows} window{pluralize(windows)}, {self.field_window_hours:.1f} h total",
            ),
            ("Referees per match", self.required_referee_count),
            ("Eligible referees", self.eligible_referee_count),
        ]


@dataclass
class _AutoplaceReport:
    placed_count: int = 0
    unplaced: list[dict] = field(default_factory=list)


def _eligible_referee_count(stage) -> int:
    return (
        Referee.objects.filter(
            tournament=stage.league.tournament,
            active=True,
            league_eligibilities__league=stage.league,
            availability__isnull=False,
        )
        .distinct()
        .count()
    )


def _field_window_summary(stage) -> tuple[int, float]:
    """(window count, total hours) over fields open to the stage's league (none listed = all)."""
    count = 0
    seconds = 0.0
    for pitch in stage.league.tournament.fields.prefetch_related("leagues", "availability"):
        league_ids = [league.id for league in pitch.leagues.all()]
        if league_ids and stage.league_id not in league_ids:
            continue
        for window in pitch.availability.all():
            count += 1
            start = datetime.datetime.combine(window.date, window.starts_at)
            end = datetime.datetime.combine(window.date, window.ends_at)
            seconds += (end - start).total_seconds()
    return count, seconds / 3600.0


def build_plan(stage) -> AutoplacePlan:
    """Pure read; the dry-run preview only runs once every precondition passes."""
    tournament = stage.league.tournament
    matches = Match.objects.filter(stage=stage)
    total = matches.count()
    windows, hours = _field_window_summary(stage)
    referees = _eligible_referee_count(stage)
    plan = AutoplacePlan(
        stage_type_display=stage_type_label(stage),
        pending_match_count=matches.filter(
            scheduled_start__isnull=True, status=Match.Status.SCHEDULED
        ).count(),
        total_match_count=total,
        field_window_count=windows,
        field_window_hours=hours,
        eligible_referee_count=referees,
    )
    checks = plan.preconditions
    scope = {"slug": tournament.slug, "abbrev": stage.league.abbrev}
    autoplace_url = stage_url(stage, "tournament:stage_autoplace_confirm")
    # Only the field/referee/schedule-settings pages honour ``next`` (validated in
    # core.nav), so only their fix links promise a round-trip back here.
    generate = fix_link(stage, "tournament:stage_generate_fixtures_confirm", "Generate fixtures")

    checks.check(
        stage.entries.filter(frozen_at__isnull=False).exists(),
        "Stage frozen",
        fail_detail="Generate fixtures first; auto-placement runs after generation.",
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
        plan.required_referee_count = template.referees_per_match
        checks.check(
            template.autoplace_enabled,
            "Auto-placement enabled",
            fail_detail="Enable auto-placement on the tournament's schedule template.",
            fix_url=append_next(
                reverse("tournament:schedule_settings", kwargs={"slug": tournament.slug}),
                autoplace_url,
            ),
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
    checks.check(
        windows > 0,
        "Field availability present",
        f"{windows} window{pluralize(windows)}.",
        "No field windows in the stage's date range; add availability rows.",
        fix_url=append_next(reverse("tournament:field_list", kwargs=scope), autoplace_url),
        fix_label="Add field availability",
        fix_cap=Cap.TOURNAMENT_FIELDS_MANAGE,
    )
    checks.check(
        referees >= (template.referees_per_match if template else 1),
        "Referee availability present",
        f"{referees} eligible referee{pluralize(referees)}.",
        "Not enough active league-eligible referees with availability. "
        "Set Referees per match to 0 in schedule settings to place matches without referees.",
        fix_url=append_next(
            reverse("tournament:referee_list", kwargs={"slug": tournament.slug}), autoplace_url
        ),
        fix_label="Add referees",
    )
    if not checks.passes:
        return plan

    # No ValueError guard: every input predict_autoplace rejects is gated above, and a
    # drift should 500 loudly rather than show a green button that fails on POST.
    preview = predict_autoplace(stage)
    plan.proposed_placed = [
        _ProposedRow(
            match_code=placement.match.code,
            start_iso=placement.start.isoformat(timespec="minutes"),
            field_name=placement.field.name,
            referee_names=", ".join(
                f"{ref.first_name} {ref.last_name}" for ref, _role in placement.assignments
            ),
        )
        for placement in preview.placed
    ]
    plan.proposed_unplaced = [_unplaced_row(u) for u in preview.unplaced]
    return plan


class StageAutoplaceView(StageActionView, SessionReportMixin):
    template_name = "stage/autoplace_confirm.html"
    title = "Auto-place schedule"
    error_title = "Auto-place failed."
    submit_label = "Auto-place"
    post_url_name = "tournament:stage_autoplace_confirm"
    session_key_prefix = "autoplace_report_"

    def build_plan(self):
        return build_plan(self.stage)

    def post(self, request, *args, **kwargs):
        try:
            result = autoplace_stage(self.stage, mode="fill", actor=request.user)
        except ValueError as exc:
            return self.render_error(str(exc))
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
            )
        )
        placed = f"Auto-placed {match_count(result.placed_count)}"
        if result.unplaced:
            messages.warning(request, f"{placed}; {len(result.unplaced)} couldn't be placed.")
        else:
            messages.success(request, f"{placed}.")
        return redirect(self.url("tournament:stage_autoplace_report"))


class StageAutoplaceReportView(StageReportView):
    template_name = "stage/autoplace_report.html"
    session_key_prefix = "autoplace_report_"
    report_class = _AutoplaceReport
