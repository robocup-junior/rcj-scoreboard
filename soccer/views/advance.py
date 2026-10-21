"""Advance a source stage into its single-elim target: preview, confirm (seed, generate,
auto-place), report. Each step commits on its own, so a later failure keeps earlier writes."""

from dataclasses import dataclass, field

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from core.actions import SessionReportMixin, StageReportView
from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.models import Stage, StageEntry
from core.roles import Cap
from soccer import standings
from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.single_elim import generate_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.run_state import CutInfo
from soccer.run_state import IneligibilityReason as Reason
from soccer.scheduling import autoplace_stage
from soccer.services.auto_seed import (
    AutoSeedError,
    AutoSeedTieAtCut,
    ConfirmedCutSnapshot,
    _detect_cut_tie,
    auto_seed_from_source,
)
from soccer.views.seeding import _deserialize_cut_snapshot, _serialize_cut_snapshot

_NON_ADJACENT_ERROR = (
    "Advance flow currently supports only direct-next SE targets "
    "(source stage order + 1). Open an issue if your tournament "
    "needs non-adjacent advance."
)


@dataclass
class _AdvanceState:
    """Preview state for advancing into ``target``; the league-detail CTA reads it too."""

    source: Stage | None
    target: Stage
    bracket_size: int | None
    rows: list = field(default_factory=list)
    cut: CutInfo | None = None
    under_supply: bool = False
    is_eligible: bool = False
    reason: str | None = None
    reason_copy: str = ""
    blocking_count: int = 0
    cut_snapshot: ConfirmedCutSnapshot | None = None

    @property
    def tie_at_cut(self) -> bool:
        return self.cut is not None and self.cut.tie_at_cut

    def block(self, reason: Reason, copy: str) -> _AdvanceState:
        self.reason = reason.value
        self.reason_copy = copy
        return self


def _advance_state(target: Stage) -> _AdvanceState:
    config = getattr(target, "soccer_config", None)
    source = config.seed_source_stage if config else None
    size = config.se_bracket_size if config else None
    state = _AdvanceState(source=source, target=target, bracket_size=size)

    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return state.block(Reason.TARGET_NOT_SINGLE_ELIM, "Target stage is not single-elimination.")
    if config is None:
        return state.block(Reason.TARGET_NO_CONFIG, "Target stage has no SoccerStageConfig.")
    if size is None:
        return state.block(Reason.TARGET_NO_BRACKET_SIZE, "Target stage has no bracket size set.")
    if source is None:
        return state.block(Reason.TARGET_NO_SEED_SOURCE, "Target stage has no seed source.")
    if source.league_id != target.league_id:
        return state.block(
            Reason.TARGET_SOURCE_INVARIANTS_BROKEN, "Source and target are in different leagues."
        )
    following = (
        Stage.objects.filter(league=source.league, order__gt=source.order).order_by("order").first()
    )
    if following is None or following.pk != target.pk:
        return state.block(Reason.TARGET_SOURCE_INVARIANTS_BROKEN, _NON_ADJACENT_ERROR)
    if Match.objects.filter(stage=target).exists():
        return state.block(
            Reason.TARGET_HAS_MATCHES, "Target already has fixtures. Cannot re-advance."
        )
    if target.entries.filter(
        status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
    ).exists():
        return state.block(
            Reason.TARGET_HAS_PIPELINE_ENTRIES, "Target already has advanced/eliminated entries."
        )
    if target.entries.filter(frozen_at__isnull=False).exists():
        return state.block(Reason.TARGET_FROZEN, "Target has frozen entries. Unfreeze first.")

    state.blocking_count = Match.objects.filter(
        stage=source, is_bye=False, status=Match.Status.SCHEDULED
    ).count()
    if state.blocking_count:
        return state.block(
            Reason.SOURCE_INCOMPLETE,
            f"Source stage has {state.blocking_count} matches outstanding.",
        )

    rows = state.rows = standings.compute(source)
    state.under_supply = len(rows) < size
    tied = () if state.under_supply else tuple(t.pk for t in _detect_cut_tie(rows, n=size) or ())
    state.cut = CutInfo(
        capacity=size,
        qualifying_team_ids=tuple(r.team.pk for r in rows[:size]),
        nonqualifying_team_ids=tuple(r.team.pk for r in rows[size:]),
        tied_team_ids=tied,
        tie_at_cut=bool(tied),
    )
    if state.under_supply:
        return state.block(
            Reason.UNDER_SUPPLY,
            f"Under-supply: {len(rows)} teams available, bracket wants {size}.",
        )
    if tied:
        state.cut_snapshot = ConfirmedCutSnapshot(
            cut_position=size,
            tied_ids=frozenset(tied),
            qualifying_ids=frozenset(state.cut.qualifying_team_ids),
        )
    state.is_eligible = True
    return state


@dataclass
class _AdvanceReport:
    seeded_count: int = 0
    tied_at_cut_names: list[str] = field(default_factory=list)
    generated_count: int = 0
    placed_count: int = 0
    unplaced: list[dict] = field(default_factory=list)
    failed_step: str | None = None
    failure_message: str = ""


_REPORT_PREFIX = "advance_report_"


class AdvancePreviewView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, TemplateView):
    template_name = "soccer/advance/preview.html"
    required_caps = Cap.SCHEDULE_EDIT

    def get_context_data(self, **kwargs):
        state = _advance_state(self.stage)
        token = _serialize_cut_snapshot(state.cut_snapshot) if state.cut_snapshot else ""
        return super().get_context_data(state=state, confirmed_cut_token=token, **kwargs)


class AdvanceConfirmView(
    CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, SessionReportMixin, View
):
    http_method_names = ["post", "options"]
    session_key_prefix = _REPORT_PREFIX
    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        target = self.stage
        report = _AdvanceReport()
        # auto_seed only requires source.order < target.order, so the adjacency rule
        # must be re-checked here; its other gates raise AutoSeedError below.
        preflight = _advance_state(target)
        if preflight.reason == Reason.TARGET_SOURCE_INVARIANTS_BROKEN.value:
            return self._fail(report, "seed", preflight.reason_copy)

        confirm_cut = _deserialize_cut_snapshot(request.POST.get("confirmed_cut_token"))
        try:
            seeded = auto_seed_from_source(target, confirm_cut=confirm_cut, actor=request.user)
        except AutoSeedTieAtCut:
            messages.warning(
                request,
                "Qualification at the cut line was decided by start number. Review the tied "
                "teams and click Advance again to confirm.",
            )
            return redirect(self.url("soccer:advance_preview"))
        except AutoSeedError as exc:
            return self._fail(report, "seed", str(exc))
        report.seeded_count = len(seeded.entries)
        report.tied_at_cut_names = [team.name for team in seeded.tied_at_cut]

        try:
            report.generated_count = len(generate_single_elim(target, actor=request.user))
        except FixtureGenerationError as exc:
            return self._fail(report, "generate", str(exc))

        # ValueError is autoplace's config rejection (disabled, bad timezone); other
        # exceptions are bugs and should still 500.
        try:
            placement = autoplace_stage(target, mode="fill", actor=request.user)
        except ValueError as exc:
            return self._fail(report, "autoplace", str(exc))
        report.placed_count = placement.placed_count
        report.unplaced = [
            {"match_code": u.match.code, "reason": u.reason.value} for u in placement.unplaced
        ]
        return self._finish(report)

    def _fail(self, report, step, message):
        report.failed_step = step
        report.failure_message = message
        return self._finish(report)

    def _finish(self, report):
        self.stash_report(report)
        return redirect(self.url("soccer:advance_report"))


class AdvanceReportView(StageReportView):
    template_name = "soccer/advance/report.html"
    session_key_prefix = _REPORT_PREFIX
    report_class = _AdvanceReport
