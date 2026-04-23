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

from core.models import League, Stage
from soccer import standings
from soccer.models import Match


class IneligibilityReason(enum.StrEnum):
    """Why ``next_stage_eligible`` is ``False``. See module docstring
    for the mapping to ``auto_seed._assert_*`` gates."""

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
    - ``fallback_resolved_at_cut``: the row at rank ``capacity`` has
      ``resolved_by_fallback=True``.
    """

    capacity: int
    qualifying_team_ids: tuple[int, ...]
    nonqualifying_team_ids: tuple[int, ...]
    tied_team_ids: tuple[int, ...]
    tie_at_cut: bool
    fallback_resolved_at_cut: bool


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
    raise NotImplementedError


def current_stage_for_league(league: League) -> Stage | None:
    """Return the stage a league's standings view should default to.

    Selection rule:
    1. First stage by ``order`` that is not yet complete AND has at
       least one non-bye match — the "live" stage hosts care about.
    2. Else highest-ordered stage with any non-bye matches — falls
       back to the most-recent reviewable stage when nothing's open.
    3. Else ``None`` (empty state).
    """
    stages_with_matches = (
        Stage.objects.filter(league=league).filter(matches__is_bye=False).distinct()
    )
    live = stages_with_matches.exclude(status=Stage.Status.COMPLETE).order_by("order").first()
    if live is not None:
        return live
    return stages_with_matches.order_by("-order").first()
