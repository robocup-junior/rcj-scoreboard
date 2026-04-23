"""Read-only run-state view-model for a soccer Stage (#48).

Exposes a single dataclass (``StageRunState``) that bundles everything
the host-facing UI needs about a stage in one shot: match counts by
status, bye counts, the ``is_complete`` predicate, standings (per
group + overall), next-stage identification, and cut/tie info when
the next stage is a single-elim target seeded from this one.

Consumed by:
- #47 host league standings view
- #49 stage progress view
- #51 advance-stage flow

The eligibility predicate mirrors every gate in
``soccer.services.auto_seed.auto_seed_from_source`` so that
``next_stage_eligible == True`` iff the service would accept the
transition. Test ``TestAutoSeedParity`` in
``soccer/tests/test_run_state.py`` locks this invariant in.

Zero side effects; no DB writes.
"""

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
    """Why ``next_stage_eligible`` is ``False``.

    Each value (except ``NO_NEXT_STAGE``) mirrors a gate in
    ``soccer.services.auto_seed.auto_seed_from_source``. The
    canonical mapping and gate ORDER lives in
    ``TestAutoSeedParity`` in ``soccer/tests/test_run_state.py`` —
    that test is executable documentation and catches any drift
    between the two services.
    """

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
    """Minimal cut-line data. Only populated when the next stage is a
    configured single-elim target seeded from the current stage.

    Field semantics:
    - ``capacity``: ``SoccerStageConfig.se_bracket_size`` of the target.
    - ``qualifying_team_ids``: the top-``capacity`` team IDs by
      standings rank in source order. Always exactly ``min(capacity,
      supply)`` long.
    - ``nonqualifying_team_ids``: the remaining team IDs in rank order.
    - ``tied_team_ids``: any team in the fallback-resolved tied run
      that straddles the cut (per ``auto_seed._detect_cut_tie``).
      Empty when the cut divides distinct sporting keys.
    - ``tie_at_cut``: ``len(tied_team_ids) > 0``.
    """

    capacity: int
    qualifying_team_ids: tuple[int, ...]
    nonqualifying_team_ids: tuple[int, ...]
    tied_team_ids: tuple[int, ...]
    tie_at_cut: bool


@dataclass(frozen=True)
class StageRunState:
    """Everything the run-the-competition UIs need about a stage.

    Immutable snapshot; callers never mutate it. Recomputed per view
    request — no caching.
    """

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
    """Compute the full run-state snapshot for ``stage``."""
    total, by_status, bye_count, blocking_count = _match_counts(stage)
    is_complete = blocking_count == 0
    # Full source rows drive eligibility + cut; they must match what
    # auto_seed_from_source sees via standings.compute(source), with
    # no stage-type filter. The UI view-model separately zeros this
    # list for single-elim stages (see standings_overall below).
    seed_source_rows = standings.compute(stage)
    standings_overall, standings_by_group = _ui_standings_for(stage, seed_source_rows)
    next_stage = _find_next_stage(stage)
    reason = _eligibility_reason(stage, next_stage, is_complete, seed_source_rows)
    next_stage_eligible = next_stage is not None and reason is None
    cut = _compute_cut(stage, next_stage, seed_source_rows)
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
        next_stage_eligible=next_stage_eligible,
        ineligibility_reason=reason,
        cut=cut,
    )


def _find_next_stage(stage: Stage) -> Stage | None:
    """The stage in the same league with the smallest order greater
    than ``stage.order``. ``None`` when none exists.
    """
    return (
        Stage.objects.filter(league=stage.league, order__gt=stage.order).order_by("order").first()
    )


def _eligibility_reason(
    source: Stage,
    target: Stage | None,
    source_is_complete: bool,
    source_standings: list[standings.Row],
) -> IneligibilityReason | None:
    """Return the first failing eligibility gate, mirror-ordered to
    ``auto_seed_from_source``. ``None`` means all gates pass.

    Uses ``source_standings`` (the mixed overall list from
    ``standings.compute(stage)``) for the supply check. This mirrors
    ``auto_seed`` which also reads the mixed list — a multi-group RR
    source contributes all entries to the supply count.
    """
    if target is None:
        return IneligibilityReason.NO_NEXT_STAGE
    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return IneligibilityReason.TARGET_NOT_SINGLE_ELIM
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None:
        return IneligibilityReason.TARGET_NO_CONFIG
    # The two gates below mirror auto_seed._assert_target_config /
    # _assert_source_invariants. Both are DB-unreachable in practice
    # (exactly_one_type_field constraint on SoccerStageConfig and
    # _find_next_stage's same-league filter, respectively). Kept for
    # parity with auto_seed so Task 7's drift detector catches any
    # future divergence.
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
    """Check that ``rows`` come back in rank-ascending order.

    ``standings.compute`` is contracted to return rows with
    ``rank`` set 1..N in order. Mirror ``auto_seed`` 's
    ``_assert_rank_ascending`` guard so that a future regression
    in the standings engine is visible to the run-state consumer
    (and the #51 preview does not render a stale cut).
    """
    return all(row.rank == i for i, row in enumerate(rows, start=1))


def _compute_cut(
    source: Stage,
    target: Stage | None,
    source_standings: list[standings.Row],
) -> CutInfo | None:
    """Return the projected cut at ``target``'s bracket size.

    Populated when:
    - ``target`` exists,
    - is single-elim,
    - has a ``SoccerStageConfig`` with ``se_bracket_size`` set,
    - is configured with ``seed_source_stage == source``.

    All other cases return ``None`` (including "next stage exists but
    is seeded from some other stage" — the cut belongs to whichever
    pair is actually seed-linked).

    Computed even when supply is short, so the #51 preview can show
    hosts the current projected qualifier set. ``next_stage_eligible``
    separately tracks whether the transition is actually runnable.
    """
    if target is None:
        return None
    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return None
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None or config.se_bracket_size is None:
        return None
    if config.seed_source_stage_id != source.id:
        return None
    if not _is_rank_ascending(source_standings):
        return None

    capacity = config.se_bracket_size
    qualifying = source_standings[:capacity]
    nonqualifying = source_standings[capacity:]
    qualifying_ids = tuple(r.team.id for r in qualifying)
    nonqualifying_ids = tuple(r.team.id for r in nonqualifying)
    tied_teams = _detect_cut_tie(source_standings, n=capacity)
    tied_ids = tuple(t.id for t in tied_teams)
    return CutInfo(
        capacity=capacity,
        qualifying_team_ids=qualifying_ids,
        nonqualifying_team_ids=nonqualifying_ids,
        tied_team_ids=tied_ids,
        tie_at_cut=bool(tied_teams),
    )


def _ui_standings_for(
    stage: Stage,
    overall_rows: list[standings.Row],
) -> tuple[list[standings.Row], dict[int, list[standings.Row]]]:
    """Apply the UI standings contract on top of the precomputed
    overall rows.

    - Single-elim stages carry no round-robin standings for the UI:
      both lists empty.
    - Swiss stages return overall only — #49's progress view groups
      Swiss separately by ``Match.stage_round``.
    - Round-robin stages return overall + per-group dict discovered
      from distinct non-null ``StageEntry.group`` values.

    ``overall_rows`` is the caller's single computed list; we do not
    call ``standings.compute`` again here. For per-group standings
    a fresh filtered compute is still needed (groups narrow the set
    of matches + entries the engine folds, not the shape of rows).

    **Perf note:** for a multi-group round-robin this calls
    ``standings.compute`` once per group, after the overall compute.
    Each call re-queries entries + matches. RR stages in practice
    have <= 4 groups and tens of teams total, so this is not a
    bottleneck for the host standings page (#47). A future bulk
    optimisation would load entries + matches once, partition by
    group in memory, and rank each partition from that shared set —
    file a follow-up issue if profiling shows pressure.
    """
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return [], {}
    if stage.stage_type != STAGE_TYPE_ROUND_ROBIN:
        return overall_rows, {}
    groups = sorted(
        g
        for g in StageEntry.objects.filter(stage=stage, group__isnull=False)
        .values_list("group", flat=True)
        .distinct()
    )
    by_group = {g: standings.compute(stage, group=g) for g in groups}
    return overall_rows, by_group


_BLOCKING_STATUSES = frozenset({Match.Status.SCHEDULED})


def _match_counts(stage: Stage) -> tuple[int, dict[Match.Status, int], int, int]:
    """Return ``(total, by_status, bye_count, blocking_count)``.

    ``total`` and ``by_status`` EXCLUDE byes — byes are administrative,
    not playable. ``blocking_count`` counts only non-bye matches whose
    status is in ``_BLOCKING_STATUSES`` (scheduled today). ``cancelled``
    and ``withdrawn_forfeit`` deliberately do not block — hosts closed
    those out as a deliberate action.
    """
    matches = stage.matches.values_list("status", "is_bye")
    total = 0
    bye_count = 0
    blocking_count = 0
    by_status: dict[Match.Status, int] = {}
    for status, is_bye in matches:
        status_enum = Match.Status(status)
        if is_bye:
            bye_count += 1
            continue
        total += 1
        by_status[status_enum] = by_status.get(status_enum, 0) + 1
        if status_enum in _BLOCKING_STATUSES:
            blocking_count += 1
    return total, by_status, bye_count, blocking_count


def current_stage_for_league(league: League) -> Stage | None:
    """Return the stage a league's standings view should default to.

    Selection rule (matches issue #48's run-state definition of
    completion, which is derived from matches, not from the persisted
    ``Stage.status`` column):
    1. Earliest-ordered stage in the league that still has at least
       one non-bye SCHEDULED match — the "live" stage hosts care
       about.
    2. Else the highest-ordered stage with any non-bye matches
       (the most-recent reviewable stage when nothing is live).
    3. Else ``None`` (empty state).

    Deliberately does not consult ``Stage.status`` — a host who
    toggled a stage's status out-of-band must still land on wherever
    the match state actually says the action is.
    """
    stages_with_nonbye_matches = Stage.objects.filter(
        league=league, matches__is_bye=False
    ).distinct()
    live = (
        stages_with_nonbye_matches.filter(
            matches__is_bye=False, matches__status=Match.Status.SCHEDULED
        )
        .distinct()
        .order_by("order")
        .first()
    )
    if live is not None:
        return live
    return stages_with_nonbye_matches.order_by("-order").first()
