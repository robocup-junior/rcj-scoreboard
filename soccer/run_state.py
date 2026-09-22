"""Read-only run-state snapshot of a soccer Stage: counts, standings, next stage, cut."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field

from core.models import League, Stage, StageEntry
from soccer import standings
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    Match,
    SoccerStageConfig,
)
from soccer.services.auto_seed import _detect_cut_tie


class IneligibilityReason(enum.StrEnum):
    """Why the next stage can't be seeded; gates and order mirror ``auto_seed_from_source``."""

    NO_NEXT_STAGE = "no_next_stage"
    TARGET_NOT_SINGLE_ELIM = "target_not_single_elim"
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
    """Projected cut at the seed-linked single-elim target's bracket size."""

    capacity: int
    qualifying_team_ids: tuple[int, ...]
    nonqualifying_team_ids: tuple[int, ...]
    tied_team_ids: tuple[int, ...]
    tie_at_cut: bool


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


def get_stage_run_state(stage: Stage) -> StageRunState:
    total, by_status, bye_count, blocking_count = _match_counts(stage)
    is_complete = blocking_count == 0
    # Eligibility and cut must see exactly what auto_seed sees: unfiltered by stage type.
    seed_source_rows = standings.compute(stage)
    standings_overall, standings_by_group = _ui_standings_for(stage, seed_source_rows)
    next_stage = _find_next_stage(stage)
    reason = _eligibility_reason(stage, next_stage, is_complete, seed_source_rows)
    return StageRunState(
        stage=stage,
        total=total,
        by_status=by_status,
        bye_count=bye_count,
        blocking_count=blocking_count,
        is_complete=is_complete,
        standings_overall=standings_overall,
        standings_by_group=standings_by_group,
        next_stage=next_stage,
        next_stage_eligible=next_stage is not None and reason is None,
        ineligibility_reason=reason,
        cut=_compute_cut(stage, next_stage, seed_source_rows),
    )


def _find_next_stage(stage: Stage) -> Stage | None:
    return (
        Stage.objects.filter(league=stage.league, order__gt=stage.order).order_by("order").first()
    )


def _eligibility_reason(
    source: Stage,
    target: Stage | None,
    source_is_complete: bool,
    source_standings: list[standings.Row],
) -> IneligibilityReason | None:
    if target is None:
        return IneligibilityReason.NO_NEXT_STAGE
    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return IneligibilityReason.TARGET_NOT_SINGLE_ELIM
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None:
        return IneligibilityReason.TARGET_NO_CONFIG
    # DB-unreachable today (config constraint / same-league next stage); kept for auto_seed parity.
    if config.se_bracket_size is None:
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
    if not _is_rank_ascending(source_standings):
        return IneligibilityReason.SOURCE_STANDINGS_UNORDERED
    if len(source_standings) < config.se_bracket_size:
        return IneligibilityReason.UNDER_SUPPLY
    return None


def _is_rank_ascending(rows: list[standings.Row]) -> bool:
    return all(row.rank == i for i, row in enumerate(rows, start=1))


def _compute_cut(
    source: Stage,
    target: Stage | None,
    source_standings: list[standings.Row],
) -> CutInfo | None:
    """Also computed when supply is short, so the advance preview can show current qualifiers."""
    if target is None or target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return None
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None or config.se_bracket_size is None:
        return None
    if config.seed_source_stage_id != source.id or not _is_rank_ascending(source_standings):
        return None
    capacity = config.se_bracket_size
    tied_teams = _detect_cut_tie(source_standings, n=capacity)
    return CutInfo(
        capacity=capacity,
        qualifying_team_ids=tuple(r.team.id for r in source_standings[:capacity]),
        nonqualifying_team_ids=tuple(r.team.id for r in source_standings[capacity:]),
        tied_team_ids=tuple(t.id for t in tied_teams),
        tie_at_cut=bool(tied_teams),
    )


def _ui_standings_for(
    stage: Stage,
    overall_rows: list[standings.Row],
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


def _match_counts(stage: Stage) -> tuple[int, dict[Match.Status, int], int, int]:
    """``(total, by_status, bye_count, blocking_count)``; byes are excluded from the totals.

    Only SCHEDULED blocks completion: cancelled / withdrawn matches were closed out by a host.
    """
    total = bye_count = blocking_count = 0
    by_status: dict[Match.Status, int] = {}
    for status, is_bye in stage.matches.values_list("status", "is_bye"):
        if is_bye:
            bye_count += 1
            continue
        status = Match.Status(status)
        total += 1
        by_status[status] = by_status.get(status, 0) + 1
        if status == Match.Status.SCHEDULED:
            blocking_count += 1
    return total, by_status, bye_count, blocking_count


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
