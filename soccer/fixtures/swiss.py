"""Swiss fixture generator: one round at a time, standings -> bye -> DFS pairing.

No-rematch is a hard invariant; a dead end raises rather than falling back.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.db import transaction

from core.models import Stage, StageEntry, StageRound
from soccer import standings
from soccer.fixtures.common import (
    actor_context,
    assert_config,
    assert_stage_type,
    freeze_active_entries,
)
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SWISS, Match

logger = logging.getLogger(__name__)

#: Instance attribute on the returned StageRound carrying the created-match count, so
#: views can report it without a post-commit re-query.
GENERATED_MATCH_COUNT_ATTR = "_created_match_count"

# Bounds the DFS on pathological (hand-mutated) played-pairs sets.
_DFS_PAIR_CALL_LIMIT = 100_000


def generate_swiss_round(stage, *, actor=None) -> StageRound:
    """Generate the next Swiss round for ``stage`` inside one locked transaction."""
    with transaction.atomic(), actor_context(actor):
        # soccer_config is read via the accessor: FOR UPDATE across its nullable outer
        # join raises on PostgreSQL.
        locked_stage = Stage.objects.select_for_update().select_related("league").get(pk=stage.pk)
        assert_stage_type(locked_stage, STAGE_TYPE_SWISS)
        config = assert_config(locked_stage, STAGE_TYPE_SWISS)
        next_index = _next_round_index(locked_stage, config)
        _assert_previous_round_complete(locked_stage, next_index)
        n = locked_stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
        if n < 2:
            raise FixtureGenerationError(
                f"Stage {locked_stage.name!r}: Swiss needs at least 2 active entries, has {n}."
            )

        active_ranked = _active_ranked(locked_stage)
        bye_team = None
        if len(active_ranked) % 2 == 1:
            bye_team = select_bye(
                active_ranked, prior_bye_team_ids=prior_bye_team_ids(locked_stage)
            )
            if bye_team is None:
                raise FixtureGenerationError(
                    f"Swiss round {next_index} for stage {locked_stage.name!r}: "
                    f"all remaining active teams have already received a bye; "
                    f"host must intervene (drop a team, or finish the Swiss "
                    f"stage early)."
                )

        to_pair = [t for t in active_ranked if t is not bye_team]
        played_pairs = _played_pairs(locked_stage)
        try:
            pairing = _dfs_pair(to_pair, played_pairs)
        except _DfsBudgetExceeded as exc:
            logger.error(
                "Swiss DFS budget exhausted for stage %s round %s; N=%d, prior pairs=%d.",
                locked_stage.pk,
                next_index,
                len(to_pair),
                len(played_pairs),
            )
            raise FixtureGenerationError(
                f"Swiss round {next_index} for stage {locked_stage.name!r}: "
                f"pairing search exceeded its iteration budget (likely a "
                f"corrupted played-pairs set). Contact an operator to "
                f"inspect the stage's match rows."
            ) from exc
        if pairing is None:
            raise FixtureGenerationError(
                f"Swiss round {next_index} for stage {locked_stage.name!r}: "
                f"cannot be paired without rematches. Options: finish the "
                f"stage early, add teams, or reduce swiss_rounds."
            )

        round_ = StageRound.objects.create(stage=locked_stage, index=next_index)
        last = Match.objects.filter(stage=locked_stage).order_by("-sequence").first()
        next_seq = (last.sequence if last else 0) + 1
        rows = []
        if bye_team is not None:
            rows.append((bye_team, None, True))
        for pair_index, (a, b) in enumerate(pairing):
            home, away = (a, b) if pair_index % 2 == 0 else (b, a)
            rows.append((home, away, False))
        for offset, (home, away, is_bye) in enumerate(rows):
            Match(
                stage=locked_stage,
                stage_round=round_,
                group=None,
                sequence=next_seq + offset,
                home_team=home,
                away_team=away,
                is_bye=is_bye,
                status=Match.Status.SCHEDULED,
            ).save()
        freeze_active_entries(locked_stage)
        setattr(round_, GENERATED_MATCH_COUNT_ATTR, len(rows))
    return round_


def _active_ranked(stage):
    """Active teams ordered by standings; entries are row-locked against admin edits."""
    active_team_ids = set(
        stage.entries.select_for_update()
        .filter(status=StageEntry.Status.ACTIVE)
        .values_list("team_id", flat=True)
    )
    ranked = [row.team for row in standings.compute(stage) if row.team.pk in active_team_ids]
    ranked_ids = [t.pk for t in ranked]
    if len(set(ranked_ids)) != len(ranked_ids):
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: standings returned duplicate team ids "
            f"for active entries ({ranked_ids}); aborting round generation."
        )
    if set(ranked_ids) != active_team_ids:
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: active-entry set disagrees with "
            f"standings (missing={sorted(active_team_ids - set(ranked_ids))}, "
            f"extra={sorted(set(ranked_ids) - active_team_ids)}); "
            f"aborting round generation."
        )
    return ranked


def prior_bye_team_ids(stage):
    return set(
        Match.objects.filter(stage=stage, is_bye=True).values_list("home_team_id", flat=True)
    )


@dataclass(frozen=True, slots=True)
class PreviousRoundStatus:
    """``state`` is ``none`` (no previous round), ``empty`` (row without matches),
    ``incomplete`` (``outstanding`` scheduled matches) or ``ok``."""

    state: str
    previous_index: int | None
    outstanding: int


def previous_round_status(stage, target_round_index: int) -> PreviousRoundStatus:
    if target_round_index <= 1:
        return PreviousRoundStatus("none", None, 0)
    previous_index = target_round_index - 1
    prev = StageRound.objects.filter(stage=stage, index=previous_index).first()
    if prev is None:
        return PreviousRoundStatus("none", previous_index, 0)
    if not prev.matches.exists():
        return PreviousRoundStatus("empty", previous_index, 0)
    outstanding = prev.matches.filter(status=Match.Status.SCHEDULED).count()
    return PreviousRoundStatus("incomplete" if outstanding else "ok", previous_index, outstanding)


def _played_pairs(stage):
    """Team-id pairs with a non-cancelled Swiss-round match (byes and stray rows excluded)."""
    qs = Match.objects.filter(
        stage=stage,
        stage_round__isnull=False,
        home_team__isnull=False,
        away_team__isnull=False,
    ).exclude(status=Match.Status.CANCELLED)
    return {frozenset(pair) for pair in qs.values_list("home_team_id", "away_team_id")}


def _next_round_index(stage, config):
    last = StageRound.objects.filter(stage=stage).order_by("-index").first()
    next_index = (last.index if last else 0) + 1
    if next_index > config.swiss_rounds:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {config.swiss_rounds} "
            f"round(s) generated (the configured maximum)."
        )
    return next_index


def _assert_previous_round_complete(stage, next_index):
    status = previous_round_status(stage, next_index)
    if status.state == "empty":
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: cannot generate Swiss round {next_index}; "
            f"round {status.previous_index} has no matches. The round row "
            f"appears to be hand-created or migration-corrupted; an "
            f"operator should inspect or delete it before continuing."
        )
    if status.state == "incomplete":
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: cannot generate Swiss round {next_index}; "
            f"round {status.previous_index} has {status.outstanding} unplayed match(es). "
            f"Finish (or cancel) them first."
        )


class _DfsBudgetExceeded(Exception):
    pass


def _dfs_pair(teams_by_rank, played_pairs):
    """Nearest-rank-first DFS pairing; ``None`` if no rematch-free pairing exists."""
    budget = [_DFS_PAIR_CALL_LIMIT]

    def go(subteams):
        if budget[0] <= 0:
            raise _DfsBudgetExceeded()
        budget[0] -= 1
        if not subteams:
            return []
        top, rest = subteams[0], subteams[1:]
        for i, candidate in enumerate(rest):
            if frozenset({top.pk, candidate.pk}) in played_pairs:
                continue
            sub = go(rest[:i] + rest[i + 1 :])
            if sub is not None:
                return [(top, candidate), *sub]
        return None

    return go(teams_by_rank)


def select_bye(active_ranked, *, prior_bye_team_ids):
    """Lowest-ranked team without a prior bye, or ``None`` when every team has had one."""
    for team in reversed(active_ranked):
        if team.pk not in prior_bye_team_ids:
            return team
    return None
