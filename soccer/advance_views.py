"""Advance-stage flow (#51).

Three host-facing views that wrap the existing auto-seed, single-elim
fixture generator, and auto-placement services into a single guided
pipeline:

- :class:`AdvancePreviewView` (GET) renders the source-stage standings
  with cut markers + under-supply / tie-at-cut warnings. Embeds a
  signed cut-snapshot token on tie-at-cut.
- :class:`AdvanceConfirmView` (POST) runs the three services in order.
  Each service already wraps itself in ``transaction.atomic``, so a
  failure in step 2 or 3 leaves step 1's writes committed — exactly the
  rollback model the issue AC calls for.
- :class:`AdvanceReportView` (GET) renders the captured per-step
  results (seed counts, fixtures generated, placement summary). The
  session payload is popped after render so a stale report can't
  leak into later direct GETs.

All three views are ``HostRequiredMixin``-gated. Editors and public
viewers see 403 / redirect per the shared mixin contract.
"""

from dataclasses import dataclass, field

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from core.auto_seed_views import _deserialize_cut_snapshot, _serialize_cut_snapshot
from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import Stage, StageEntry
from soccer import standings
from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.single_elim import generate_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.scheduling import autoplace_stage
from soccer.services.auto_seed import (
    AutoSeedError,
    AutoSeedResult,
    AutoSeedTieAtCut,
    ConfirmedCutSnapshot,
    _detect_cut_tie,
    auto_seed_from_source,
)

_NON_ADJACENT_ERROR = (
    "Advance flow currently supports only direct-next SE targets "
    "(source stage order + 1). Open an issue if your tournament "
    "needs non-adjacent advance."
)


@dataclass
class _AdvanceState:
    """Preview + CTA state for a single (source, target) advance.

    Immutable-feeling view-model built once per request. The preview
    view reads all fields; the league-detail CTA reads only
    ``is_eligible`` / ``reason`` / ``blocking_count``.
    """

    source: Stage | None
    target: Stage
    bracket_size: int | None
    rows: list = field(default_factory=list)
    qualifying_team_ids: tuple[int, ...] = ()
    nonqualifying_team_ids: tuple[int, ...] = ()
    tied_team_ids: tuple[int, ...] = ()
    tie_at_cut: bool = False
    under_supply: bool = False
    is_eligible: bool = False
    reason: str | None = None
    reason_copy: str = ""
    blocking_count: int = 0
    cut_snapshot: ConfirmedCutSnapshot | None = None


def _advance_state(target: Stage) -> _AdvanceState:
    """Compute the advance view-model for ``target``.

    Returns an :class:`_AdvanceState` with all UI-visible fields set.
    ``reason`` mirrors ``soccer.run_state.IneligibilityReason`` values
    (StrEnum) when advance is not eligible; ``None`` when eligible.
    """
    from soccer.run_state import IneligibilityReason

    config = getattr(target, "soccer_config", None)
    source = config.seed_source_stage if config else None

    state = _AdvanceState(
        source=source,
        target=target,
        bracket_size=config.se_bracket_size if config else None,
    )

    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        state.reason = IneligibilityReason.TARGET_NOT_SINGLE_ELIM.value
        state.reason_copy = "Target stage is not single-elimination."
        return state
    if config is None:
        state.reason = IneligibilityReason.TARGET_NO_CONFIG.value
        state.reason_copy = "Target stage has no SoccerStageConfig."
        return state
    if config.se_bracket_size is None:
        state.reason = IneligibilityReason.TARGET_NO_BRACKET_SIZE.value
        state.reason_copy = "Target stage has no bracket size set."
        return state
    if source is None:
        state.reason = IneligibilityReason.TARGET_NO_SEED_SOURCE.value
        state.reason_copy = "Target stage has no seed source."
        return state

    # C1 scope: only direct-next. Reject configurations where the target
    # is not source.order + 1 in the same league.
    if source.league_id != target.league_id:
        state.reason = IneligibilityReason.TARGET_SOURCE_INVARIANTS_BROKEN.value
        state.reason_copy = "Source and target are in different leagues."
        return state
    prior = (
        Stage.objects.filter(league=source.league, order__gt=source.order).order_by("order").first()
    )
    if prior is None or prior.pk != target.pk:
        state.reason = IneligibilityReason.TARGET_SOURCE_INVARIANTS_BROKEN.value
        state.reason_copy = _NON_ADJACENT_ERROR
        return state

    # Target must be empty of matches / pipeline entries / frozen.
    if Match.objects.filter(stage=target).exists():
        state.reason = IneligibilityReason.TARGET_HAS_MATCHES.value
        state.reason_copy = "Target already has fixtures. Cannot re-advance."
        return state
    if target.entries.filter(
        status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
    ).exists():
        state.reason = IneligibilityReason.TARGET_HAS_PIPELINE_ENTRIES.value
        state.reason_copy = "Target already has advanced/eliminated entries."
        return state
    if target.entries.filter(frozen_at__isnull=False).exists():
        state.reason = IneligibilityReason.TARGET_FROZEN.value
        state.reason_copy = "Target has frozen entries. Unfreeze first."
        return state

    # Source must be complete (no SCHEDULED non-bye matches).
    blocking = Match.objects.filter(
        stage=source,
        is_bye=False,
        status=Match.Status.SCHEDULED,
    ).count()
    state.blocking_count = blocking
    if blocking > 0:
        state.reason = IneligibilityReason.SOURCE_INCOMPLETE.value
        state.reason_copy = f"Source stage has {blocking} matches outstanding."
        return state

    # Standings + cut computation.
    rows = standings.compute(source)
    state.rows = rows
    state.qualifying_team_ids = tuple(r.team.pk for r in rows[: state.bracket_size])
    state.nonqualifying_team_ids = tuple(r.team.pk for r in rows[state.bracket_size :])

    if len(rows) < state.bracket_size:
        state.under_supply = True
        state.reason = IneligibilityReason.UNDER_SUPPLY.value
        state.reason_copy = (
            f"Under-supply: {len(rows)} teams available, bracket wants {state.bracket_size}."
        )
        return state

    tied_run = _detect_cut_tie(rows, n=state.bracket_size)
    if tied_run:
        state.tie_at_cut = True
        state.tied_team_ids = tuple(t.pk for t in tied_run)
        state.cut_snapshot = ConfirmedCutSnapshot(
            cut_position=state.bracket_size,
            tied_ids=frozenset(state.tied_team_ids),
            qualifying_ids=frozenset(state.qualifying_team_ids),
        )

    state.is_eligible = True
    return state


_SESSION_KEY_PREFIX = "advance_report_"


@dataclass
class _AdvanceReport:
    """Per-step results of one advance attempt. Stashed on the session
    under a stage-scoped key and popped on render so stale payloads
    cannot leak into later GETs.
    """

    seeded_count: int = 0
    tied_at_cut_names: list[str] = field(default_factory=list)
    generated_count: int = 0
    placed_count: int = 0
    unplaced: list[dict] = field(default_factory=list)
    failed_step: str | None = None
    failure_message: str = ""

    def to_session(self):
        return {
            "seeded_count": self.seeded_count,
            "tied_at_cut_names": list(self.tied_at_cut_names),
            "generated_count": self.generated_count,
            "placed_count": self.placed_count,
            "unplaced": list(self.unplaced),
            "failed_step": self.failed_step,
            "failure_message": self.failure_message,
        }

    @classmethod
    def from_session(cls, payload):
        if payload is None:
            return None
        return cls(**payload)


def _session_key(stage):
    return f"{_SESSION_KEY_PREFIX}{stage.pk}"


class AdvancePreviewView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/preview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        target = self.get_stage()
        state = _advance_state(target)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = target
        ctx["target_stage"] = target
        ctx["source_stage"] = state.source
        ctx["state"] = state
        ctx["standings_rows"] = state.rows
        ctx["cut"] = None
        ctx["confirmed_cut_token"] = ""
        if state.bracket_size is not None and state.rows:
            ctx["cut"] = type(
                "_Cut",
                (),
                {
                    "capacity": state.bracket_size,
                    "qualifying_team_ids": state.qualifying_team_ids,
                    "tied_team_ids": state.tied_team_ids,
                    "tie_at_cut": state.tie_at_cut,
                },
            )()
        if state.cut_snapshot is not None:
            ctx["confirmed_cut_token"] = _serialize_cut_snapshot(state.cut_snapshot)
        return ctx


class AdvanceConfirmView(HostRequiredMixin, _StageScopedMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        target = self.get_stage()
        confirm_cut = _deserialize_cut_snapshot(request.POST.get("confirmed_cut_token"))
        report = _AdvanceReport()

        # Guard: non-adjacent / invariant-broken configs are rejected
        # at the preview layer, but a direct POST would bypass that
        # check because auto_seed_from_source only requires
        # source.order < target.order. Re-check the shape here. We
        # short-circuit only on reasons the services DON'T already
        # catch — TARGET_SOURCE_INVARIANTS_BROKEN (non-adjacent) is
        # the critical one; the rest (SOURCE_INCOMPLETE, UNDER_SUPPLY,
        # TARGET_HAS_MATCHES, TARGET_FROZEN, TARGET_HAS_PIPELINE_ENTRIES)
        # are auto_seed gates that raise AutoSeedError, which the
        # try/except below handles uniformly.
        from soccer.run_state import IneligibilityReason

        preflight = _advance_state(target)
        if preflight.reason == IneligibilityReason.TARGET_SOURCE_INVARIANTS_BROKEN.value:
            report.failed_step = "seed"
            report.failure_message = preflight.reason_copy
            return self._stash_and_redirect(request, target, report)

        # Step 1 — auto-seed. Own transaction via the service.
        try:
            seed_result: AutoSeedResult = auto_seed_from_source(
                target,
                confirm_cut=confirm_cut,
                actor=request.user,
            )
            report.seeded_count = len(seed_result.entries)
            report.tied_at_cut_names = [tm.name for tm in seed_result.tied_at_cut]
        except AutoSeedTieAtCut:
            # Re-render the preview with a fresh token. The host has
            # now seen the tied run; resubmitting with the new hidden
            # token will bind to the same snapshot the service sees.
            messages.warning(
                request,
                "Qualification at the cut line was decided by start "
                "number. Review the tied teams and click Advance "
                "again to confirm.",
            )
            return redirect(
                "soccer:advance_preview",
                slug=self.tournament.slug,
                abbrev=self.get_league().abbrev,
                pk=target.pk,
            )
        except AutoSeedError as exc:
            report.failed_step = "seed"
            report.failure_message = str(exc)
            return self._stash_and_redirect(request, target, report)

        # Step 2 — fixture generation. Own transaction via the service.
        try:
            matches = generate_single_elim(target, actor=request.user)
            report.generated_count = len(matches)
        except FixtureGenerationError as exc:
            report.failed_step = "generate"
            report.failure_message = str(exc)
            return self._stash_and_redirect(request, target, report)

        # Step 3 — auto-placement. Own transaction via the service.
        # autoplace_stage normally returns a report (with unplaced
        # rows if it couldn't schedule everything), but it can raise
        # ValueError for schedule-template / tournament-config errors
        # (e.g. auto-placement disabled, invalid timezone). Catching
        # specifically ValueError routes those to the report with
        # failed_step='autoplace'; programming errors still propagate
        # as 500s.
        try:
            placement = autoplace_stage(target, mode="fill", actor=request.user)
        except ValueError as exc:
            report.failed_step = "autoplace"
            report.failure_message = str(exc)
            return self._stash_and_redirect(request, target, report)
        report.placed_count = placement.placed_count
        report.unplaced = [
            {
                "match_code": u.match.code,
                "reason": u.reason.value,
            }
            for u in placement.unplaced
        ]
        return self._stash_and_redirect(request, target, report)

    def _stash_and_redirect(self, request, target, report):
        request.session[_session_key(target)] = report.to_session()
        return redirect(
            "soccer:advance_report",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=target.pk,
        )


class AdvanceReportView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["target_stage"] = stage
        # Pop so the payload cannot leak into a future direct GET.
        payload = self.request.session.pop(_session_key(stage), None)
        ctx["report"] = _AdvanceReport.from_session(payload)
        return ctx
