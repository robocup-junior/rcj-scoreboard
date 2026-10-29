"""Swiss fixture generator: one round at a time, standings -> bye -> DFS pairing.

No-rematch is a hard invariant; a dead end raises rather than falling back.
"""

import logging
from dataclasses import dataclass

from django.db import transaction

from core.models import StageRound
from soccer import standings
from soccer.fixtures.common import actor_context, freeze_active_entries, lock_stage
from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.proposal import (
    FixtureProposal,
    ProposedMatch,
    Seat,
    check_fingerprint,
    load_roster,
    match_code,
    write_matches,
)
from soccer.models import STAGE_TYPE_SWISS, Match

logger = logging.getLogger(__name__)

#: Attribute on the returned StageRound carrying the created-match count, so views can
#: report it without a post-commit re-query.
GENERATED_MATCH_COUNT_ATTR = "_created_match_count"

# Bounds the DFS on pathological (hand-mutated) played-pairs sets.
_DFS_PAIR_CALL_LIMIT = 100_000


def plan_swiss_round(stage, config, roster=None) -> FixtureProposal:
    """The next Swiss round of ``stage``, without writing anything.

    One seat per match side plus a bye seat. ``roster`` defaults to the active entries; a
    row without an entry yet (a team brought in) is ranked after every team with results.
    """
    if roster is None:
        roster = load_roster(stage)
    next_index = _next_round_index(stage, config)
    _assert_previous_round_complete(stage, next_index)
    if len(roster) < 2:
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: Swiss needs at least 2 active entries, has {len(roster)}."
        )
    where = f"Swiss round {next_index} for stage {stage.name!r}"

    ranked = _rank_roster(stage, roster, first_round=next_index == 1)
    bye_team = None
    if len(ranked) % 2 == 1:
        bye_team = select_bye(ranked, prior_bye_team_ids=prior_bye_team_ids(stage))
        if bye_team is None:
            raise FixtureGenerationError(
                f"{where}: all remaining active teams have already received a bye; "
                f"host must intervene (drop a team, or finish the Swiss stage early)."
            )

    to_pair = [team for team in ranked if team is not bye_team]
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

    last = Match.objects.filter(stage=stage).order_by("-sequence").first()
    next_seq = (last.sequence if last else 0) + 1
    abbrev, order = stage.league.abbrev, stage.order
    seats, matches = [], []
    section = f"Round {next_index}"

    def add(home_team, away_team, is_bye):
        n = len(matches)
        sequence = next_seq + n
        home = Seat(key="bye" if is_bye else f"m{n}h", team=home_team)
        away = None if is_bye else Seat(key=f"m{n}a", team=away_team)
        seats.extend(seat for seat in (home, away) if seat)
        matches.append(
            ProposedMatch(
                sequence=sequence,
                code=match_code(abbrev, order, sequence, is_bye),
                section=section,
                home_seat=home.key,
                away_seat=away.key if away else None,
                is_bye=is_bye,
                in_round=True,
            )
        )

    if bye_team is not None:
        add(bye_team, None, True)
    for pair_index, (a, b) in enumerate(pairing):
        home, away = (a, b) if pair_index % 2 == 0 else (b, a)
        add(home, away, False)
    return FixtureProposal(
        stage=stage,
        kind=STAGE_TYPE_SWISS,
        seats=seats,
        matches=matches,
        roster=list(roster),
        round_index=next_index,
    )


def generate_swiss_round(stage, *, actor=None, fingerprint=None) -> StageRound:
    """Generate the next Swiss round for ``stage`` inside one locked transaction."""
    with transaction.atomic(), actor_context(actor):
        stage, config = lock_stage(stage, STAGE_TYPE_SWISS, lock_parents=("league",))
        proposal = plan_swiss_round(stage, config, load_roster(stage, for_update=True))
        check_fingerprint(proposal, fingerprint)
        created = write_matches(stage, proposal)
        round_ = proposal.written_round
        freeze_active_entries(stage)
        setattr(round_, GENERATED_MATCH_COUNT_ATTR, len(created))
    return round_


def _rank_roster(stage, roster, *, first_round):
    """Roster teams ordered by standings; round 1 (all level) follows the entries' seeds."""
    by_id = {row.team.pk: row for row in roster}
    ranked = [row.team for row in standings.compute(stage) if row.team.pk in by_id]
    ranked_ids = {team.pk for team in ranked}
    if len(ranked_ids) != len(ranked):
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: standings returned duplicate team ids "
            f"for active entries ({[team.pk for team in ranked]}); aborting round generation."
        )
    unranked = [row for row in roster if row.team.pk not in ranked_ids]
    if any(row.entry_id is not None for row in unranked):
        missing = sorted(row.team.pk for row in unranked if row.entry_id is not None)
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: active-entry set disagrees with "
            f"standings (missing={missing}, extra=[]); aborting round generation."
        )
    # A team brought in has no standings row yet: it starts at the bottom, with 0 points.
    ranked += [row.team for row in unranked]
    if first_round:
        # Every team is level: the entries' seeds (nulls last) decide, and the standings
        # order (start number, team seed) breaks seed ties. Stable sort.
        seeds = {pk: row.seed for pk, row in by_id.items()}
        ranked.sort(key=lambda team: (seeds[team.pk] is None, seeds[team.pk] or 0))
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
        stage=stage, stage_round__isnull=False, home_team__isnull=False, away_team__isnull=False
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
