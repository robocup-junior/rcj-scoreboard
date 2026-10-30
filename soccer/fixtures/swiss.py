"""Swiss fixture generator: one round at a time, standings -> bye -> DFS pairing.

No-rematch is a hard invariant; a dead end raises rather than falling back.
"""

import logging
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from core.models import StageEntry, StageRound
from core.numbering import natural_name_key
from soccer import standings
from soccer.assignments import unassign_conflicted_referees
from soccer.fixtures.common import actor_context, freeze_active_entries, lock_stage
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SWISS, Match

logger = logging.getLogger(__name__)

#: Attribute on the returned StageRound carrying the created-match count, so views can
#: report it without a post-commit re-query.
GENERATED_MATCH_COUNT_ATTR = "_created_match_count"
#: Attribute on the returned StageRound: pairings that had no planned row left and so
#: have no time yet ("N pairings need a slot").
NEEDS_SLOT_COUNT_ATTR = "_needs_slot_count"
#: Attribute on the returned StageRound: planned rows deleted because fewer pairings were needed.
DELETED_ROW_COUNT_ATTR = "_deleted_row_count"
#: Attribute on the returned StageRound: referees taken off planned rows because of a
#: conflict of interest with a team just paired into the row.
UNASSIGNED_REFEREE_COUNT_ATTR = "_unassigned_referee_count"

# Bounds the DFS on pathological (hand-mutated) played-pairs sets.
_DFS_PAIR_CALL_LIMIT = 100_000


def generate_swiss_round(stage, *, actor=None) -> StageRound:
    """Generate the next Swiss round for ``stage`` inside one locked transaction."""
    with transaction.atomic(), actor_context(actor):
        stage, config = lock_stage(stage, STAGE_TYPE_SWISS, lock_parents=("league",))
        next_index = _next_round_index(stage, config)
        _assert_previous_round_complete(stage, next_index)
        n = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
        if n < 2:
            raise FixtureGenerationError(
                f"Stage {stage.name!r}: Swiss needs at least 2 active entries, has {n}."
            )
        where = f"Swiss round {next_index} for stage {stage.name!r}"

        active_ranked = _active_ranked(stage)
        bye_team = None
        if len(active_ranked) % 2 == 1:
            bye_team = select_bye(active_ranked, prior_bye_team_ids=prior_bye_team_ids(stage))
            if bye_team is None:
                raise FixtureGenerationError(
                    f"{where}: all remaining active teams have already received a bye; "
                    f"host must intervene (drop a team, or finish the Swiss stage early)."
                )

        to_pair = [team for team in active_ranked if team is not bye_team]
        played_pairs = _played_pairs(stage)
        try:
            pairing = _dfs_pair(to_pair, played_pairs)
        except _DfsBudgetExceeded as exc:
            logger.error(
                "Swiss DFS budget exhausted for stage %s round %s; N=%d, prior pairs=%d.",
                stage.pk,
                next_index,
                len(to_pair),
                len(played_pairs),
            )
            raise FixtureGenerationError(
                f"{where}: pairing search exceeded its iteration budget (likely a corrupted "
                f"played-pairs set). Contact an operator to inspect the stage's match rows."
            ) from exc
        if pairing is None:
            raise FixtureGenerationError(
                f"{where}: cannot be paired without rematches. Options: finish the "
                f"stage early, add teams, or reduce swiss_rounds."
            )

        round_, planned = _round_to_pair(stage, next_index)
        if planned:
            created, needs_slot, deleted, unassigned = _fill_planned_round(
                stage, round_, bye_team, pairing, next_index
            )
        else:
            created = _create_round_rows(stage, round_, bye_team, pairing)
            needs_slot = deleted = unassigned = 0
        round_.paired_at = timezone.now()
        round_.save(update_fields=["paired_at"])
        if next_index == 1 and not planned:
            _plan_later_rounds(stage, config, len(pairing))
        freeze_active_entries(stage)
        setattr(round_, GENERATED_MATCH_COUNT_ATTR, created)
        setattr(round_, NEEDS_SLOT_COUNT_ATTR, needs_slot)
        setattr(round_, DELETED_ROW_COUNT_ATTR, deleted)
        setattr(round_, UNASSIGNED_REFEREE_COUNT_ATTR, unassigned)
    return round_


def _round_to_pair(stage, index):
    """``(round, planned)``: the planned round row for ``index`` (locked), or a new one."""
    planned = StageRound.objects.select_for_update().filter(stage=stage, index=index).first()
    if planned is not None:
        return planned, True
    return StageRound.objects.create(stage=stage, index=index), False


def _next_sequence(stage) -> int:
    last = Match.objects.filter(stage=stage).order_by("-sequence").first()
    return (last.sequence if last else 0) + 1


def _home_away(pairing):
    for pair_index, (a, b) in enumerate(pairing):
        yield (a, b) if pair_index % 2 == 0 else (b, a)


def _create_round_rows(stage, round_, bye_team, pairing) -> int:
    """A round paired right away (round 1, or a stage planned before rounds were pre-created)."""
    next_seq = _next_sequence(stage)
    rows = [(bye_team, None, True)] if bye_team is not None else []
    rows += [(home, away, False) for home, away in _home_away(pairing)]
    for offset, (home, away, is_bye) in enumerate(rows):
        Match.objects.create(
            stage=stage,
            stage_round=round_,
            sequence=next_seq + offset,
            home_team=home,
            away_team=away,
            is_bye=is_bye,
        )
    return len(rows)


def _plan_later_rounds(stage, config, per_round) -> None:
    """Round 1 is paired: plan rounds 2..R as pairing-pending rows (#378)."""
    rounds = config.swiss_rounds or 0
    if per_round < 1:
        return
    next_seq = _next_sequence(stage)
    for index in range(2, rounds + 1):
        round_ = StageRound.objects.create(stage=stage, index=index, paired_at=None)
        for _ in range(per_round):
            Match.objects.create(
                stage=stage,
                stage_round=round_,
                sequence=next_seq,
                home_placeholder=planned_label(index),
                away_placeholder=planned_label(index),
            )
            next_seq += 1


def planned_label(index) -> str:
    return f"Round {index} pairing"


def _slot_order(match):
    """Planned rows by time, then table order; rows without a time last."""
    return (
        match.scheduled_start is None,
        match.scheduled_start,
        natural_name_key(match.field) if match.field_id else (),
        match.sequence,
    )


def _slots_for_pairings(rows, count):
    """The planned rows the pairings fill, in pairing (rank) order.

    The top pairing takes the first slot, or the first slot on a feature table when one of
    the rows is on such a table; the others follow in slot order.
    """
    ordered = sorted(rows, key=_slot_order)
    feature = next((row for row in ordered if row.field_id and row.field.feature_table), None)
    if feature is not None:
        ordered.remove(feature)
        ordered.insert(0, feature)
    return ordered[:count], ordered[count:]


def _fill_planned_round(stage, round_, bye_team, pairing, index):
    """Write the pairings into the round's planned rows; keep their times, fields and referees.

    Returns ``(rows written, pairings left without a row, planned rows deleted, referees
    unassigned for a conflict of interest)``.
    """
    # The tournament lock is held (lock_stage); take the stage's match rows in pk order, the
    # order every schedule writer uses.
    list(Match.objects.select_for_update(of=("self",)).filter(stage=stage).order_by("pk"))
    rows = list(
        Match.objects.filter(stage_round=round_, is_bye=False, status=Match.Status.SCHEDULED)
        .select_related("field", "stage__league")
        .order_by("sequence")
    )
    slots, surplus = _slots_for_pairings(rows, len(pairing))
    unassigned = 0
    for match, (home, away) in zip(slots, _home_away(pairing), strict=False):
        match.home_team, match.away_team = home, away
        match.home_placeholder = match.away_placeholder = ""
        # A referee already on the row that has a conflict against a team just placed there.
        unassigned += len(unassign_conflicted_referees(match, {home.pk, away.pk}))
        match.save()
    # One at a time, so each deletion is its own audit entry.
    for match in surplus:
        match.delete()
    missing = len(pairing) - len(slots)
    next_seq = _next_sequence(stage)
    if bye_team is not None:
        Match.objects.create(
            stage=stage, stage_round=round_, sequence=next_seq, home_team=bye_team, is_bye=True
        )
        next_seq += 1
    for home, away in list(_home_away(pairing))[len(slots) :]:
        Match.objects.create(
            stage=stage,
            stage_round=round_,
            sequence=next_seq,
            home_team=home,
            away_team=away,
        )
        next_seq += 1
    created = len(slots) + missing + (1 if bye_team is not None else 0)
    return created, missing, len(surplus), unassigned


def discard_unpaired_rounds(stage, *, above=None) -> int:
    """Delete the planned rows and round rows of rounds that will not be played (stage ended
    early, or ``swiss_rounds`` lowered: ``above`` keeps rounds up to that index). One audit
    entry each; returns the number of matches deleted."""
    unpaired = StageRound.objects.filter(stage=stage, paired_at__isnull=True)
    if above is not None:
        unpaired = unpaired.filter(index__gt=above)
    unpaired = list(unpaired.order_by("index"))
    deleted = 0
    for round_ in unpaired:
        for match in Match.objects.filter(stage_round=round_).order_by("pk"):
            match.delete()
            deleted += 1
        round_.delete()
    return deleted


def _active_ranked(stage):
    """Active teams ordered by standings; entries are row-locked against admin edits."""
    active = dict(
        stage.entries.select_for_update()
        .filter(status=StageEntry.Status.ACTIVE)
        .values_list("team_id", "seed")
    )
    active_team_ids = set(active)
    ranked = [row.team for row in standings.compute(stage) if row.team.pk in active_team_ids]
    ranked_ids = {team.pk for team in ranked}
    if len(ranked_ids) != len(ranked):
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: standings returned duplicate team ids "
            f"for active entries ({[team.pk for team in ranked]}); aborting round generation."
        )
    if ranked_ids != active_team_ids:
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: active-entry set disagrees with "
            f"standings (missing={sorted(active_team_ids - ranked_ids)}, "
            f"extra={sorted(ranked_ids - active_team_ids)}); aborting round generation."
        )
    if not StageRound.objects.filter(stage=stage).exists():
        # Round 1: every team is level, so the entries' seeds (nulls last) decide; the
        # standings order (start number, team seed) breaks seed ties. Stable sort.
        ranked.sort(key=lambda team: (active[team.pk] is None, active[team.pk] or 0))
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
    prev = StageRound.objects.filter(
        stage=stage, index=previous_index, paired_at__isnull=False
    ).first()
    if prev is None:
        return PreviousRoundStatus("none", previous_index, 0)
    if not prev.matches.exists():
        return PreviousRoundStatus("empty", previous_index, 0)
    outstanding = prev.matches.filter(status=Match.Status.SCHEDULED).count()
    return PreviousRoundStatus("incomplete" if outstanding else "ok", previous_index, outstanding)


def _played_pairs(stage):
    """Team-id pairs with a non-cancelled Swiss-round match (byes and stray rows excluded)."""
    qs = Match.objects.filter(
        stage=stage, stage_round__isnull=False, home_team__isnull=False, away_team__isnull=False
    ).exclude(status=Match.Status.CANCELLED)
    return {frozenset(pair) for pair in qs.values_list("home_team_id", "away_team_id")}


def _next_round_index(stage, config):
    """The first round not paired yet (a planned one, or the one after the last)."""
    unpaired = (
        StageRound.objects.filter(stage=stage, paired_at__isnull=True).order_by("index").first()
    )
    if unpaired is not None:
        if unpaired.index > config.swiss_rounds:
            # Planned before ``swiss_rounds`` was lowered; the cap wins.
            raise FixtureGenerationError(
                f"Stage {stage.name!r} already has {config.swiss_rounds} "
                f"round(s) generated (the configured maximum)."
            )
        return unpaired.index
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
    blocked = f"Stage {stage.name!r}: cannot generate Swiss round {next_index}; "
    if status.state == "empty":
        raise FixtureGenerationError(
            f"{blocked}round {status.previous_index} has no matches. The round row "
            f"appears to be hand-created or migration-corrupted; an "
            f"operator should inspect or delete it before continuing."
        )
    if status.state == "incomplete":
        raise FixtureGenerationError(
            f"{blocked}round {status.previous_index} has {status.outstanding} unplayed "
            f"match(es). Finish (or cancel) them first."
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
