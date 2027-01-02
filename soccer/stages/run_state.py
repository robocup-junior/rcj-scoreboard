"""Read-only run-state snapshot of a soccer Stage: counts, standings, next stage, cut."""

from __future__ import annotations

import dataclasses
import enum
from collections import Counter
from dataclasses import dataclass, field

from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from core.models import TIEBREAK_CRITERIA, League, Stage, StageEntry
from soccer.fixtures.single_elim import is_planned_row
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match, SoccerStageConfig
from soccer.results import stage_ranking as ranking
from soccer.results import standings
from soccer.services.auto_seed import _detect_cut_tie, seed_candidates, target_capacity
from soccer.stages.intake import places, second_cut_for


class IneligibilityReason(enum.StrEnum):
    """Why the next stage can't be seeded; gates and order mirror ``auto_seed_from_source``."""

    NO_NEXT_STAGE = "no_next_stage"
    TARGET_NO_CONFIG = "target_no_config"
    TARGET_NO_BRACKET_SIZE = "target_no_bracket_size"
    TARGET_NO_SEED_SOURCE = "target_no_seed_source"
    TARGET_SEED_SOURCE_OTHER_STAGE = "target_seed_source_other_stage"
    TARGET_SOURCE_INVARIANTS_BROKEN = "target_source_invariants_broken"
    TARGET_HAS_MATCHES = "target_has_matches"
    TARGET_HAS_PIPELINE_ENTRIES = "target_has_pipeline_entries"
    TARGET_FROZEN = "target_frozen"
    SOURCE_INCOMPLETE = "source_incomplete"
    #: Raised by ``services.advance.advance_state`` only: nothing played, so nothing to rank.
    SOURCE_NO_RESULTS = "source_no_results"
    SOURCE_STANDINGS_UNORDERED = "source_standings_unordered"


@dataclass(frozen=True)
class CutInfo:
    """Projected cut at the seed-linked target's capacity."""

    capacity: int
    qualifying_team_ids: tuple[int, ...]
    nonqualifying_team_ids: tuple[int, ...]
    tied_team_ids: tuple[int, ...]
    tie_at_cut: bool
    #: What separates the last qualifier from the first non-qualifier when it was not points,
    #: e.g. ``goals scored`` (#432); empty when points did, or nothing is cut.
    decided_by: str = ""
    #: The last place the "left out" stages take, drawn as a second dotted line (or ``None``).
    second_after: int | None = None


@dataclass(frozen=True)
class StageRunState:
    stage: Stage
    total: int
    by_status: dict[Match.Status, int]
    bye_count: int
    blocking_count: int
    is_complete: bool
    standings_overall: list[standings.Row]
    standings_by_group: dict[int, list[standings.Row]] = field(default_factory=dict)
    next_stage: Stage | None = None
    next_stage_eligible: bool = False
    ineligibility_reason: IneligibilityReason | None = None
    #: "Fewer qualify than planned: 3 of 4." (informational; never blocks Advance).
    fewer_qualify: str = ""
    cut: CutInfo | None = None
    #: Knockout stages only: places, in place of a points table.
    final_ranking: ranking.FinalRanking | None = None


def get_stage_run_state(stage: Stage) -> StageRunState:
    counts = _match_counts(stage)
    is_complete = counts["blocking_count"] == 0
    # Eligibility and cut must see exactly what auto_seed sees: unfiltered by stage type.
    seed_source_rows = standings.compute(stage)
    standings_overall, standings_by_group = _ui_standings_for(stage, seed_source_rows)
    next_stage = (
        Stage.objects.filter(league=stage.league, order__gt=stage.order).order_by("order").first()
    )
    reason = _eligibility_reason(stage, next_stage, is_complete, seed_source_rows)
    return StageRunState(
        stage=stage,
        **counts,
        is_complete=is_complete,
        standings_overall=standings_overall,
        standings_by_group=standings_by_group,
        next_stage=next_stage,
        next_stage_eligible=next_stage is not None and reason is None,
        ineligibility_reason=reason,
        fewer_qualify=fewer_qualify_hint(stage, next_stage, seed_source_rows),
        cut=_compute_cut(stage, next_stage, seed_source_rows),
        final_ranking=(
            ranking.final_ranking(stage) if stage.stage_type == STAGE_TYPE_SINGLE_ELIM else None
        ),
    )


def target_block_reason(
    target: Stage | None, *, expected_source: Stage | None = None
) -> tuple[IneligibilityReason, str] | None:
    """Shared target-stage readiness gates for ``run_state`` and ``advance_state``."""
    if target is None:
        return IneligibilityReason.NO_NEXT_STAGE, _("No next stage.")
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None:
        return IneligibilityReason.TARGET_NO_CONFIG, _("Target stage has no SoccerStageConfig.")
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM and config.se_bracket_size is None:
        return (
            IneligibilityReason.TARGET_NO_BRACKET_SIZE,
            _("Target stage has no bracket size set."),
        )
    if config.seed_source_stage_id is None:
        return IneligibilityReason.TARGET_NO_SEED_SOURCE, _("Target stage has no seed source.")
    if expected_source is not None and config.seed_source_stage_id != expected_source.id:
        return (
            IneligibilityReason.TARGET_SEED_SOURCE_OTHER_STAGE,
            _("Target stage seeds from a different stage."),
        )
    if config.seed_source_stage.league_id != target.league_id:
        return (
            IneligibilityReason.TARGET_SOURCE_INVARIANTS_BROKEN,
            _("Source and target are in different leagues."),
        )
    # A bracket planned ahead (rows without teams) is filled by Advance.
    if any(not is_planned_row(m) for m in Match.objects.filter(stage=target)):
        return (
            IneligibilityReason.TARGET_HAS_MATCHES,
            _("Target already has fixtures. Cannot re-advance."),
        )
    if target.entries.filter(
        status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
    ).exists():
        return (
            IneligibilityReason.TARGET_HAS_PIPELINE_ENTRIES,
            _("Target already has advanced/eliminated entries."),
        )
    if target.entries.filter(frozen_at__isnull=False).exists():
        return (
            IneligibilityReason.TARGET_FROZEN,
            _("Target has locked teams. Delete all matches of the target stage first."),
        )
    return None


def _eligibility_reason(source, target, source_is_complete, rows) -> IneligibilityReason | None:
    if blocked := target_block_reason(target, expected_source=source):
        return blocked[0]
    if not source_is_complete:
        return IneligibilityReason.SOURCE_INCOMPLETE
    if not _is_rank_ascending(rows):
        return IneligibilityReason.SOURCE_STANDINGS_UNORDERED
    # Fewer qualifiers than places never blocks: the host picks replacements or continues
    # (``fewer_qualify_hint``).
    return None


def fewer_qualify_hint(source, target, rows) -> str:
    """ "Fewer qualify than planned: 3 of 4." when the stage ``target`` takes fewer ticked
    qualifiers than places (a withdrawal, a short source), else ``""``."""
    config = getattr(target, "soccer_config", None) if target is not None else None
    if config is None or config.seed_source_stage_id != source.id:
        return ""
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM and config.se_bracket_size is None:
        return ""
    from soccer.services.auto_seed import selection_plan

    plan = selection_plan(target, source)
    if not plan.capacity or len(plan.suggested) >= plan.capacity:
        return ""
    return _("Fewer qualify than planned: %(count)s of %(places)s.") % {
        "count": len(plan.suggested),
        "places": plan.capacity,
    }


def _is_rank_ascending(rows: list[standings.Row]) -> bool:
    return all(row.rank == i for i, row in enumerate(rows, start=1))


def _compute_cut(source, target, source_standings) -> CutInfo | None:
    """Also computed when supply is short, so the advance preview can show current qualifiers."""
    if target is None:
        return None
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None or (
        target.stage_type == STAGE_TYPE_SINGLE_ELIM and config.se_bracket_size is None
    ):
        return None
    if config.seed_source_stage_id != source.id or not _is_rank_ascending(source_standings):
        return None
    candidates = seed_candidates(target, source, source_standings)
    info = cut_at(
        candidates, target_capacity(target, source, candidates), offset=places(config)[0] - 1
    )
    return dataclasses.replace(info, second_after=second_cut_for(source))


def cut_at(rows: list[standings.Row], capacity: int, offset: int = 0) -> CutInfo:
    """The cut of ranked ``rows`` at ``capacity`` places after the first ``offset`` ones (a
    stage that takes places 5-8 has offset 4); no tie is reported when under-supplied."""
    tied_teams = _detect_cut_tie(rows, n=offset + capacity)
    return CutInfo(
        capacity=capacity,
        qualifying_team_ids=tuple(r.team.id for r in rows[offset : offset + capacity]),
        nonqualifying_team_ids=tuple(r.team.id for r in rows[:offset] + rows[offset + capacity :]),
        tied_team_ids=tuple(t.id for t in tied_teams),
        tie_at_cut=bool(tied_teams),
        decided_by=_cut_decider(rows, offset + capacity),
    )


_CRITERION_NAMES = {
    **TIEBREAK_CRITERIA,
    "seed": gettext_noop("start number / seed (a forced tiebreak)"),
}


def _cut_decider(rows, capacity) -> str:
    if capacity < 1 or len(rows) <= capacity:
        return ""
    name = _CRITERION_NAMES.get(rows[capacity - 1].separated_by)
    return _(name) if name else ""


def _ui_standings_for(
    stage: Stage, overall_rows: list[standings.Row]
) -> tuple[list[standings.Row], dict[int, list[standings.Row]]]:
    """Single-elim: none; Swiss: overall only; round-robin: overall plus one list per group."""
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return [], {}
    if stage.stage_type != STAGE_TYPE_ROUND_ROBIN:
        return overall_rows, {}
    groups = sorted(
        StageEntry.objects.filter(stage=stage, group__isnull=False)
        .values_list("group", flat=True)
        .distinct()
    )
    return overall_rows, {g: standings.compute(stage, group=g) for g in groups}


def _match_counts(stage: Stage) -> dict:
    """Totals exclude byes; only SCHEDULED blocks (a host closed out cancelled / withdrawn).

    Swiss rounds planned ahead and not paired yet are left out, as Advance leaves them out.
    """
    rows = list(
        stage.matches.exclude(
            stage_round__isnull=False, stage_round__paired_at__isnull=True
        ).values_list("status", "is_bye")
    )
    by_status = dict(Counter(Match.Status(status) for status, is_bye in rows if not is_bye))
    return {
        "total": sum(by_status.values()),
        "by_status": by_status,
        "bye_count": sum(is_bye for _status, is_bye in rows),
        "blocking_count": by_status.get(Match.Status.SCHEDULED, 0),
    }


def current_stage_for_league(league: League) -> Stage | None:
    """Earliest stage with a non-bye SCHEDULED match, else the latest with any non-bye match.

    Derived from matches, not ``Stage.status``, so a stale status column can't hide the action.
    """
    with_matches = Stage.objects.filter(league=league, matches__is_bye=False).distinct()
    live = (
        with_matches.filter(matches__is_bye=False, matches__status=Match.Status.SCHEDULED)
        .distinct()
        .order_by("order")
        .first()
    )
    return live or with_matches.order_by("-order").first()
