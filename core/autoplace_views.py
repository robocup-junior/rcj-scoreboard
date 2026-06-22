"""Host-facing auto-place schedule UI (#55).

Two views, one URL space:

- :class:`StageAutoplaceView` — GET renders a confirm page with a
  precondition table; POST runs ``autoplace_stage(mode="fill")``,
  stashes the report on the session, and redirects to the report
  view.
- :class:`StageAutoplaceReportView` — GET pops the stashed
  ``_AutoplaceReport`` from the session and renders the per-match
  unplaced detail.

Precondition + view-model logic lives in this module, isolated from
``soccer.scheduling`` so the algorithm stays pure. Reason labels for
the unplaced rows are mapped server-side; templates render them
directly.
"""

from __future__ import annotations

import datetime
import zoneinfo
from dataclasses import dataclass, field
from typing import NamedTuple

from django.contrib import messages
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.nav import append_next
from soccer.models import Match
from soccer.scheduling import (
    AutoplaceReport,
    UnplacedReason,
    autoplace_stage,
    predict_autoplace,
)

_FAIL = "fail"
_WARN = "warn"
_OK = "ok"


_UNPLACED_REASON_LABELS = {
    UnplacedReason.TEAMS_NOT_RESOLVED.value: "Teams not yet resolved",
    UnplacedReason.NO_VALID_SLOT.value: "No valid venue + time slot",
    UnplacedReason.INSUFFICIENT_REFEREES.value: "Not enough eligible referees",
}


_SESSION_KEY_PREFIX = "autoplace_report_"


def _session_key(stage) -> str:
    return f"{_SESSION_KEY_PREFIX}{stage.pk}"


class _Precondition(NamedTuple):
    label: str
    status: str  # _OK | _WARN | _FAIL
    detail: str
    # Optional "fix this" deep-link rendered next to a failing row so the
    # host can jump straight to the page that resolves it (added for the
    # auto-place confirm view only).
    fix_url: str | None = None
    fix_label: str | None = None


class _ProposedRow(NamedTuple):
    match_code: str
    start_iso: str
    venue_name: str
    referee_names: str  # comma-joined


class _UnplacedRow(NamedTuple):
    match_code: str
    reason_label: str
    detail_text: str


@dataclass
class _AutoplacePlan:
    stage_type_display: str
    pending_match_count: int
    total_match_count: int
    venue_window_count: int
    venue_window_hours: float
    eligible_referee_count: int
    proposed_placed: list[_ProposedRow] = field(default_factory=list)
    proposed_unplaced: list[_UnplacedRow] = field(default_factory=list)
    preconditions: list[_Precondition] = field(default_factory=list)

    @property
    def can_run(self) -> bool:
        if self.pending_match_count == 0:
            return False
        return all(p.status != _FAIL for p in self.preconditions)


@dataclass
class _AutoplaceReport:
    placed_count: int = 0
    unplaced: list[dict] = field(default_factory=list)

    @classmethod
    def from_result(cls, result: AutoplaceReport) -> _AutoplaceReport:
        return cls(
            placed_count=result.placed_count,
            unplaced=[
                {
                    "match_code": u.match.code,
                    "reason": u.reason.value,
                    "reason_label": _UNPLACED_REASON_LABELS.get(u.reason.value, u.reason.value),
                    "detail_text": _format_unplaced_detail_text(u.reason.value, dict(u.detail)),
                    "detail": dict(u.detail),
                }
                for u in result.unplaced
            ],
        )

    def to_session(self) -> dict:
        return {
            "placed_count": self.placed_count,
            "unplaced": list(self.unplaced),
        }

    @classmethod
    def from_session(cls, payload) -> _AutoplaceReport | None:
        if payload is None:
            return None
        return cls(**payload)


def _display_stage_type(stage) -> str:
    """Human-readable label for ``stage.stage_type``. Mirrors
    ``core.fixture_generation_views._display_stage_type``."""
    return stage.stage_type.replace("_", " ").title()


def _eligible_referee_count(stage) -> int:
    """Count referees that are (a) active, (b) league-eligible for
    the stage's league, and (c) have at least one availability window.

    Same definition as the precondition check in :func:`_build_plan`,
    so the summary card and the precondition row are computed from
    one place.
    """
    from soccer.models import Referee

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


def _venue_window_summary(stage) -> tuple[int, float]:
    """Return (window_count, total_hours) across eligible venues for
    this stage's league. ``eligible`` mirrors
    ``soccer.scheduling._build_preload``: a venue with no league
    filter is universal; otherwise it must list this stage's league.
    """
    tournament = stage.league.tournament
    count = 0
    total_seconds = 0.0
    for venue in tournament.venues.prefetch_related("leagues", "availability"):
        league_ids = [lg.id for lg in venue.leagues.all()]
        if league_ids and stage.league_id not in league_ids:
            continue
        for window in venue.availability.all():
            count += 1
            start_dt = datetime.datetime.combine(window.date, window.starts_at)
            end_dt = datetime.datetime.combine(window.date, window.ends_at)
            total_seconds += (end_dt - start_dt).total_seconds()
    return count, total_seconds / 3600.0


def _format_proposed_row(placement) -> _ProposedRow:
    refs = ", ".join(f"{ref.first_name} {ref.last_name}" for ref, _role in placement.assignments)
    return _ProposedRow(
        match_code=placement.match.code,
        start_iso=placement.start.isoformat(timespec="minutes"),
        venue_name=placement.venue.name,
        referee_names=refs,
    )


def _format_unplaced_detail_text(reason: str, detail: dict) -> str:
    """Human-readable secondary line for an unplaced row.

    Empty for reasons that carry no per-row detail
    (TEAMS_NOT_RESOLVED, NO_VALID_SLOT). For
    INSUFFICIENT_REFEREES, render the venue name + slot start
    so a host can correlate the row with the schedule.
    """
    if reason != UnplacedReason.INSUFFICIENT_REFEREES.value:
        return ""
    detail = detail or {}
    iso = detail.get("attempted_start_iso", "")
    when = iso[:16].replace("T", " ") if iso else ""
    venue_name = detail.get("attempted_venue_name", "?")
    return (
        f"{detail.get('available', 0)} of {detail.get('required', 0)} needed "
        f"at {venue_name} · {when}"
    )


def _format_unplaced_row(unplaced) -> _UnplacedRow:
    label = _UNPLACED_REASON_LABELS.get(unplaced.reason.value, unplaced.reason.value)
    detail_text = _format_unplaced_detail_text(unplaced.reason.value, unplaced.detail or {})
    return _UnplacedRow(
        match_code=unplaced.match.code,
        reason_label=label,
        detail_text=detail_text,
    )


def _build_plan(stage) -> _AutoplacePlan:
    """Pure read; returns the view-model for the confirm page.

    Order of operations:

    1. Compute the cheap precondition checks first.
    2. If any precondition fails, return early with empty
       ``proposed_*`` lists — running the dry-run on a misconfigured
       stage would just produce all-unplaced rows with the same root
       cause. (Dry-run wiring lands in Task 7.)
    """
    from soccer.models import ScheduleTemplate

    tournament = stage.league.tournament
    pending_match_count = Match.objects.filter(
        stage=stage,
        scheduled_start__isnull=True,
        status=Match.Status.SCHEDULED,
    ).count()
    total_match_count = Match.objects.filter(stage=stage).count()
    venue_window_count, venue_window_hours = _venue_window_summary(stage)
    eligible_referee_count = _eligible_referee_count(stage)

    plan = _AutoplacePlan(
        stage_type_display=_display_stage_type(stage),
        pending_match_count=pending_match_count,
        total_match_count=total_match_count,
        venue_window_count=venue_window_count,
        venue_window_hours=venue_window_hours,
        eligible_referee_count=eligible_referee_count,
    )

    # The venue/referee "fix this" deep-links carry a ``next`` back to THIS
    # auto-place confirm page so the host loops back after resolving the
    # precondition (the guided "no dead-end" round-trip). Those destination
    # pages validate ``next`` against the current host before redirecting
    # (core.nav), so a crafted value cannot turn this into an open redirect.
    #
    # The generate-fixtures and tournament-edit links are deliberately NOT
    # given a ``next``: those views don't honor it yet (extending the
    # round-trip to them is tracked in #77). Generate-fixtures already
    # flashes an "Auto-place the schedule" link back after running, so it is
    # not a dead-end; promising a round-trip those views can't fulfil would
    # be worse than the honest soft-return.
    autoplace_url = reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )

    generate_fixtures_url = reverse(
        "tournament:stage_generate_fixtures_confirm",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )

    if not stage.entries.filter(frozen_at__isnull=False).exists():
        plan.preconditions.append(
            _Precondition(
                "Stage frozen",
                _FAIL,
                "Generate fixtures first; auto-placement runs after generation.",
                fix_url=generate_fixtures_url,
                fix_label="Generate fixtures",
            )
        )
    else:
        plan.preconditions.append(_Precondition("Stage frozen", _OK, ""))

    if total_match_count == 0:
        plan.preconditions.append(
            _Precondition(
                "Stage has matches",
                _FAIL,
                "No matches in this stage; generate fixtures first.",
                fix_url=generate_fixtures_url,
                fix_label="Generate fixtures",
            )
        )
    else:
        plan.preconditions.append(
            _Precondition(
                "Stage has matches",
                _OK,
                f"{pending_match_count} of {total_match_count} unscheduled.",
            )
        )

    template = None
    try:
        template = tournament.schedule_template
    except ScheduleTemplate.DoesNotExist:
        plan.preconditions.append(
            _Precondition(
                "Schedule template configured",
                _FAIL,
                "Tournament has no schedule template. Re-create the "
                "tournament or check the post-save signal.",
            )
        )
    else:
        plan.preconditions.append(_Precondition("Schedule template configured", _OK, ""))

    if template is not None:
        if not template.autoplace_enabled:
            plan.preconditions.append(
                _Precondition(
                    "Auto-placement enabled",
                    _FAIL,
                    "Enable auto-placement on the tournament's schedule template.",
                )
            )
        else:
            plan.preconditions.append(_Precondition("Auto-placement enabled", _OK, ""))

    try:
        zoneinfo.ZoneInfo(tournament.timezone)
        plan.preconditions.append(_Precondition("Timezone valid", _OK, ""))
    except zoneinfo.ZoneInfoNotFoundError:
        plan.preconditions.append(
            _Precondition(
                "Timezone valid",
                _FAIL,
                f"Tournament timezone {tournament.timezone!r} is not recognised.",
                fix_url=reverse("tournament:edit", kwargs={"slug": tournament.slug}),
                fix_label="Edit tournament settings",
            )
        )

    if venue_window_count == 0:
        plan.preconditions.append(
            _Precondition(
                "Venue availability present",
                _FAIL,
                "No venue windows in the stage's date range; add availability rows.",
                fix_url=append_next(
                    reverse(
                        "tournament:venue_list",
                        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev},
                    ),
                    autoplace_url,
                ),
                fix_label="Add venue availability",
            )
        )
    else:
        plan.preconditions.append(
            _Precondition(
                "Venue availability present",
                _OK,
                f"{venue_window_count} window{pluralize(venue_window_count)}.",
            )
        )

    if eligible_referee_count == 0:
        plan.preconditions.append(
            _Precondition(
                "Referee availability present",
                _FAIL,
                "No active league-eligible referees with availability.",
                fix_url=append_next(
                    reverse("tournament:referee_list", kwargs={"slug": tournament.slug}),
                    autoplace_url,
                ),
                fix_label="Add referees",
            )
        )
    else:
        plan.preconditions.append(
            _Precondition(
                "Referee availability present",
                _OK,
                f"{eligible_referee_count} eligible referee{pluralize(eligible_referee_count)}.",
            )
        )

    # Skip the dry-run preview when any precondition failed — running
    # the algorithm against a misconfigured stage produces all-unplaced
    # rows with the same root cause repeated for every match, and
    # wastes DB round-trips.
    if any(p.status == _FAIL for p in plan.preconditions):
        return plan

    # Dry-run preview. We deliberately do NOT catch ValueError here:
    # every input that predict_autoplace rejects is already gated by
    # a precondition above. If they ever drift, surface as a loud
    # 500 — masking it with an empty preview leaves the host with a
    # green "Auto-place" button that 500s on POST.
    preview = predict_autoplace(stage)
    plan.proposed_placed = [_format_proposed_row(p) for p in preview.placed]
    plan.proposed_unplaced = [_format_unplaced_row(u) for u in preview.unplaced]
    return plan


class StageAutoplaceView(HostRequiredMixin, _StageScopedMixin, View):
    """GET renders the confirm plan; POST runs autoplace_stage."""

    template_name = "stage/autoplace_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    def _context(self):
        stage = self.get_stage()
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "plan": _build_plan(stage),
        }

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        try:
            result = autoplace_stage(stage, mode="fill", actor=request.user)
        except ValueError as exc:
            ctx = self._context()
            ctx["error_message"] = str(exc)
            return render(request, self.template_name, ctx)
        request.session[_session_key(stage)] = _AutoplaceReport.from_result(result).to_session()
        if result.unplaced:
            messages.warning(
                request,
                f"Auto-placed {result.placed_count} match"
                f"{pluralize(result.placed_count, 'es')}; "
                f"{len(result.unplaced)} couldn't be placed.",
            )
        else:
            messages.success(
                request,
                f"Auto-placed {result.placed_count} match{pluralize(result.placed_count, 'es')}.",
            )
        return redirect(
            "tournament:stage_autoplace_report",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=stage.pk,
        )


class StageAutoplaceReportView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    """GET pops the stashed report and renders unplaced detail."""

    template_name = "stage/autoplace_report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        payload = self.request.session.pop(_session_key(stage), None)
        ctx["report"] = _AutoplaceReport.from_session(payload)
        return ctx
