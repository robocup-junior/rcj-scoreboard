"""Read-only run-state snapshot of a soccer Stage: counts, standings, next stage, cut."""

from __future__ import annotations

import enum
from collections import Counter
from dataclasses import dataclass, field

from core.models import TIEBREAK_CRITERIA, League, Stage
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match, SoccerStageConfig
from soccer.results import stage_ranking as ranking
from soccer.results import standings
from soccer.services.auto_seed import qualification
from soccer.stages.intake import second_cut_for


class IneligibilityReason(enum.StrEnum):
    """Why a stage can't be seeded (``services.advance.advance_state``); gates and order mirror
    ``auto_seed_from_source``."""

    TARGET_NO_CONFIG = "target_no_config"
    TARGET_NO_BRACKET_SIZE = "target_no_bracket_size"
    TARGET_NO_SEED_SOURCE = "target_no_seed_source"
    TARGET_SOURCE_INVARIANTS_BROKEN = "target_source_invariants_broken"
    TARGET_HAS_MATCHES = "target_has_matches"
    TARGET_HAS_PIPELINE_ENTRIES = "target_has_pipeline_entries"
    TARGET_FROZEN = "target_frozen"
    SOURCE_INCOMPLETE = "source_incomplete"
    #: Nothing played, so nothing to rank.
    SOURCE_NO_RESULTS = "source_no_results"


@dataclass(frozen=True)
class CutInfo:
    """Who qualifies for the seed-linked target, and where its cut falls."""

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
    #: The place the cut line is drawn after; ``None`` when no single line shows the cut.
    line_after: int | None = None
    #: They never qualify, whatever mark an organizer sets.
    withdrawn_team_ids: frozenset[int] = frozenset()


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
    cut: CutInfo | None = None
    #: Knockout stages only: places, in place of a points table.
    final_ranking: ranking.FinalRanking | None = None


def get_stage_run_state(
    stage: Stage, *, stages: list[Stage] | None = None, rankings: ranking.Rankings | None = None
) -> StageRunState:
    """``stages`` (the league's, in order) and ``rankings`` are what a page showing several
    stages has loaded already, so that it loads each of them once."""
    rankings = rankings or ranking.Rankings()
    knockout = stage.stage_type == STAGE_TYPE_SINGLE_ELIM
    # A knockout shows its ranking instead of a points table.
    tables = standings.StageTables([], {}) if knockout else rankings.tables(stage)
    if stages is None:
        stages = Stage.objects.filter(league=stage.league, order__gt=stage.order).order_by("order")
    next_stage = next((other for other in stages if other.order > stage.order), None)
    counts = match_counts(stage)
    return StageRunState(
        stage=stage,
        **counts,
        is_complete=counts["blocking_count"] == 0,
        standings_overall=tables.overall,
        standings_by_group=tables.by_group,
        next_stage=next_stage,
        cut=_compute_cut(stage, next_stage, rankings),
        final_ranking=rankings.final(stage) if knockout else None,
    )


def _compute_cut(source, target, rankings) -> CutInfo | None:
    """The cut into the next stage, when that stage takes its teams from ``source``. Also there
    when supply is short: whoever qualifies is marked."""
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None or config.seed_source_stage_id != source.id:
        return None
    found = qualification(target, source, rankings)
    ids = tuple(row.team.pk for row in found.qualifying)
    # The overall table is not in seeding order when the groups are cut one by one: no line goes
    # through it then, the qualified teams are only marked.
    one_line = not found.by_group
    return CutInfo(
        capacity=found.capacity or len(ids),
        qualifying_team_ids=ids,
        nonqualifying_team_ids=tuple(r.team.pk for r in found.rows if r.team.pk not in ids),
        tied_team_ids=tuple(team.pk for team in found.tied),
        tie_at_cut=bool(found.tied),
        decided_by=cut_decider(found.rows, found.cut) if one_line else "",
        second_after=second_cut_for(source) if one_line else None,
        line_after=(found.cut or None) if one_line else None,
        withdrawn_team_ids=found.withdrawn,
    )


_CRITERION_NAMES = {**TIEBREAK_CRITERIA, "seed": "start number / seed (a forced tiebreak)"}


def cut_decider(rows: list[standings.Row], cut: int) -> str:
    """What separates place ``cut`` from the next one, in words; empty when it is points or
    nothing is cut."""
    if cut < 1 or len(rows) <= cut:
        return ""
    return _CRITERION_NAMES.get(rows[cut - 1].separated_by, "")


def match_counts(stage: Stage) -> dict:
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
