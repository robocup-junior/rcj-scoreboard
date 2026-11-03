"""Advance a source stage into its target stage: preview, confirm (seed, generate),
report. Placing the matches in the schedule is a separate, explicit step. Each step commits on its own, so a later failure keeps earlier writes."""

from dataclasses import dataclass, field

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from core.actions import SessionReportMixin, StageReportView
from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.models import Stage, StageEntry
from core.roles import Cap
from soccer import standings
from soccer.fixtures import GENERATED_MATCH_COUNT_ATTR, generate_fixtures
from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.proposal import GeneratedBracket
from soccer.fixtures.single_elim import is_planned_row
from soccer.intake import places
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.run_state import CutInfo, cut_at
from soccer.run_state import IneligibilityReason as Reason
from soccer.services.auto_seed import (
    AutoSeedError,
    AutoSeedTieAtCut,
    ConfirmedCutSnapshot,
    SelectionPlan,
    auto_seed_from_source,
    seed_candidates,
    selection_plan,
    target_capacity,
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
    rows: list = field(default_factory=list)
    cut: CutInfo | None = None
    under_supply: bool = False
    is_eligible: bool = False
    reason: str | None = None
    reason_copy: str = ""
    blocking_count: int = 0
    cut_snapshot: ConfirmedCutSnapshot | None = None
    # The host's pick list: qualifiers pre-ticked, everyone else tickable (never blocks).
    plan: SelectionPlan | None = None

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
    state = _AdvanceState(source=source)

    if config is None:
        return state.block(Reason.TARGET_NO_CONFIG, "Target stage has no SoccerStageConfig.")
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM and config.se_bracket_size is None:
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
    # A bracket planned ahead (rows without teams) is filled by Advance.
    if any(not is_planned_row(m) for m in Match.objects.filter(stage=target)):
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

    # Swiss rounds planned ahead and never paired are not outstanding: advancing drops them.
    state.blocking_count = (
        Match.objects.filter(stage=source, is_bye=False, status=Match.Status.SCHEDULED)
        .exclude(stage_round__isnull=False, stage_round__paired_at__isnull=True)
        .count()
    )
    if state.blocking_count:
        return state.block(
            Reason.SOURCE_INCOMPLETE,
            f"Source stage has {state.blocking_count} matches outstanding.",
        )

    state.rows = standings.compute(source)
    candidates = seed_candidates(target, source, state.rows)
    size = target_capacity(target, source, candidates)
    state.plan = selection_plan(target, source)
    # Fewer qualifiers than places never blocks: the host picks replacements or continues.
    state.under_supply = bool(state.plan.note)
    state.cut = cut_at(candidates, size, offset=places(target.soccer_config)[0] - 1)
    if state.cut.tie_at_cut:
        state.cut_snapshot = ConfirmedCutSnapshot(
            cut_position=size,
            tied_ids=frozenset(state.cut.tied_team_ids),
            qualifying_ids=frozenset(state.cut.qualifying_team_ids),
        )
    state.is_eligible = True
    return state


@dataclass
class _AdvanceReport:
    seeded_count: int = 0
    tied_at_cut_names: list[str] = field(default_factory=list)
    generated_count: int = 0
    # {code, section, home, away} per generated match, readable ("Winner SF1 vs Winner SF2").
    matches: list[dict] = field(default_factory=list)
    seeded: list[dict] = field(default_factory=list)  # {seed, team}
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
        # The host's ticks decide who advances; a POST without the pick list takes the
        # pre-ticked set.
        selected = None
        if not request.POST.get("selection"):
            # No pick list posted: the host did not change the pre-ticked set (a tie at the
            # cut still needs its confirmation below).
            try:
                plan = selection_plan(target, preflight.source)
            except AutoSeedError as exc:
                return self._fail(report, "seed", str(exc))
            if plan.snapshot is not None and confirm_cut != plan.snapshot:
                messages.warning(
                    request,
                    "Qualification at the cut line was decided by start number. Review the "
                    "tied teams and click Advance again to confirm.",
                )
                return redirect(self.url("soccer:advance_preview"))
            selected = plan.suggested_ids
        else:
            try:
                selected = [int(v) for v in request.POST.getlist("advance")]
            except ValueError:
                return self._fail(report, "seed", "A ticked team is not a valid team id.")
        try:
            seeded = auto_seed_from_source(
                target, confirm_cut=confirm_cut, actor=request.user, selected_team_ids=selected
            )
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
        report.seeded = [{"seed": e.seed, "team": e.team.name} for e in seeded.entries]
        report.tied_at_cut_names = [team.name for team in seeded.tied_at_cut]

        try:
            generated = generate_fixtures(target, actor=request.user)
            report.generated_count = getattr(generated, GENERATED_MATCH_COUNT_ATTR, None) or len(
                generated
            )
            report.matches = _match_rows(target)
        except FixtureGenerationError as exc:
            return self._fail(report, "generate", str(exc))
        # A bracket planned ahead was filled by label: say which planned rows went or changed.
        if isinstance(generated, GeneratedBracket) and (notes := generated.notes()):
            messages.warning(request, notes)

        return self._finish(report)

    def _fail(self, report, step, message):
        report.failed_step = step
        report.failure_message = message
        return self._finish(report)

    def _finish(self, report):
        self.stash_report(report)
        return redirect(self.url("soccer:advance_report"))


def _match_rows(stage) -> list[dict]:
    """Every match of ``stage`` in play order, as the report lists it."""
    matches = Match.objects.filter(stage=stage).select_related(
        "home_team", "away_team", "stage_round"
    )
    return [
        {
            "code": m.code,
            "section": m.stage_round.index if m.stage_round_id else m.group,
            "home": m.home_label,
            "away": "bye" if m.is_bye else m.away_label,
        }
        for m in matches.order_by("sequence")
    ]


class AdvanceReportView(StageReportView):
    template_name = "soccer/advance/report.html"
    session_key_prefix = _REPORT_PREFIX
    report_class = _AdvanceReport
