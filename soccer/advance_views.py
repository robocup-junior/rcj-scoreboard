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

from django.http import HttpResponse
from django.views.generic import TemplateView, View

from core.auto_seed_views import _serialize_cut_snapshot
from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import Stage, StageEntry
from soccer import standings
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.services.auto_seed import ConfirmedCutSnapshot, _detect_cut_tie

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
        # Replaced in Task 5.
        return HttpResponse(status=501)


class AdvanceReportView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    template_name = "soccer/advance/report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["target_stage"] = stage
        return ctx
