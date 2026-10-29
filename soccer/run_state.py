"""Read-only run-state snapshot of a soccer Stage: counts, standings, next stage, cut."""

from __future__ import annotations

import enum
from collections import Counter
from dataclasses import dataclass, field

from core.models import TIEBREAK_CRITERIA, League, Stage, StageEntry
from soccer import ranking, standings
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match, SoccerStageConfig
from soccer.services.auto_seed import _detect_cut_tie, seed_candidates, target_capacity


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
    UNDER_SUPPLY = "under_supply"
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
        cut=_compute_cut(stage, next_stage, seed_source_rows),
        final_ranking=(
            ranking.final_ranking(stage) if stage.stage_type == STAGE_TYPE_SINGLE_ELIM else None
        ),
    )


def _eligibility_reason(source, target, source_is_complete, rows) -> IneligibilityReason | None:
    if target is None:
        return IneligibilityReason.NO_NEXT_STAGE
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None:
        return IneligibilityReason.TARGET_NO_CONFIG
    # DB-unreachable today (config constraint / same-league next stage); kept for auto_seed parity.
    if target.stage_type == STAGE_TYPE_SINGLE_ELIM and config.se_bracket_size is None:
        return IneligibilityReason.TARGET_NO_BRACKET_SIZE
    if config.seed_source_stage_id is None:
        return IneligibilityReason.TARGET_NO_SEED_SOURCE
    if config.seed_source_stage_id != source.id:
        return IneligibilityReason.TARGET_SEED_SOURCE_OTHER_STAGE
    if config.seed_source_stage.league_id != target.league_id:
        return IneligibilityReason.TARGET_SOURCE_INVARIANTS_BROKEN
    if Match.objects.filter(stage=target).exists():
        return IneligibilityReason.TARGET_HAS_MATCHES
    if target.entries.filter(
        status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
    ).exists():
        return IneligibilityReason.TARGET_HAS_PIPELINE_ENTRIES
    if target.entries.filter(frozen_at__isnull=False).exists():
        return IneligibilityReason.TARGET_FROZEN
    if not source_is_complete:
        return IneligibilityReason.SOURCE_INCOMPLETE
    if not _is_rank_ascending(rows):
        return IneligibilityReason.SOURCE_STANDINGS_UNORDERED
    candidates = seed_candidates(target, config.seed_source_stage, rows)
    if len(candidates) < target_capacity(target, config.seed_source_stage, candidates):
        return IneligibilityReason.UNDER_SUPPLY
    return None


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
    return cut_at(candidates, target_capacity(target, source, candidates))


def cut_at(rows: list[standings.Row], capacity: int) -> CutInfo:
    """The cut of ranked ``rows`` at ``capacity``; no tie is reported when under-supplied."""
    tied_teams = _detect_cut_tie(rows, n=capacity)
    return CutInfo(
        capacity=capacity,
        qualifying_team_ids=tuple(r.team.id for r in rows[:capacity]),
        nonqualifying_team_ids=tuple(r.team.id for r in rows[capacity:]),
        tied_team_ids=tuple(t.id for t in tied_teams),
        tie_at_cut=bool(tied_teams),
        decided_by=_cut_decider(rows, capacity),
    )


_CRITERION_NAMES = {**TIEBREAK_CRITERIA, "seed": "start number / seed (a forced tiebreak)"}


def _cut_decider(rows, capacity) -> str:
    if capacity < 1 or len(rows) <= capacity:
        return ""
    return _CRITERION_NAMES.get(rows[capacity - 1].separated_by, "")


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
    """Totals exclude byes; only SCHEDULED blocks (a host closed out cancelled / withdrawn)."""
    rows = list(stage.matches.values_list("status", "is_bye"))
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
