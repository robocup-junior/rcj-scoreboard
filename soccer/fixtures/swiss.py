"""Swiss fixture generator: one round at a time, standings -> bye -> DFS pairing.

No-rematch is a hard invariant; a dead end raises rather than falling back.
"""

import logging
import zoneinfo
from dataclasses import dataclass
from itertools import combinations
from typing import NamedTuple

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from core.models import StageEntry, StageRound
from core.numbering import natural_name_key
from soccer.fixtures.common import FixtureGenerationError, actor_context, lock_stage
from soccer.fixtures.edits import HAND_SET_KEEP, commit_review, review
from soccer.fixtures.proposal import (
    FixtureProposal,
    PlannedRow,
    ProposedMatch,
    Seat,
    describe_planned,
    load_roster,
    match_code,
)
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.results import standings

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
#: Attribute on the returned StageRound: planned rows an automatic pairing did not need and
#: kept (cancelled, with their time, table and referees) instead of deleting.
KEPT_ROW_COUNT_ATTR = "_kept_row_count"

# Bounds the DFS on pathological (hand-mutated) played-pairs sets.
_DFS_PAIR_CALL_LIMIT = 100_000


class Draw(NamedTuple):
    """``bye`` is None with ``needs_bye`` when nobody may take it; ``pairing`` is None when the
    teams cannot be paired without a rematch."""

    needs_bye: bool
    bye: object
    pairing: list | None


def draw_round(ranked, played_pairs, bye_team_ids, *, kept=frozenset(), half=frozenset()) -> Draw:
    """The Swiss draw of one round around pairs set by hand. Pure: a team needs only ``pk``.

    ``ranked`` are the round's teams by rank. ``kept`` (team ids) sit in a match with both
    teams set by hand and are left out of the draw; they may have played each other before,
    because the organizers set that pair. ``half`` (team ids) were set into a match whose other
    seat is open: each is drawn an opponent, never the bye and never another ``half`` team.
    The rest is paired nearest rank first, without a pair of ``played_pairs``.
    """
    pool = [team for team in ranked if team.pk not in kept]
    needs_bye = len(pool) % 2 == 1
    bye = None
    if needs_bye:
        bye = select_bye(
            [team for team in pool if team.pk not in half], prior_bye_team_ids=bye_team_ids
        )
        if bye is None:
            return Draw(True, None, None)
    apart = {frozenset(pair) for pair in combinations(half, 2)}
    return Draw(
        needs_bye, bye, _dfs_pair([team for team in pool if team is not bye], played_pairs | apart)
    )


def hand_set_rows(stage, round_index=None) -> list:
    """The matches of the round not paired yet that hold a team set by hand, by sequence.

    ``round_index`` defaults to the first round not paired yet.
    """
    rounds = StageRound.objects.filter(stage=stage, paired_at__isnull=True)
    if round_index is not None:
        rounds = rounds.filter(index=round_index)
    round_ = rounds.order_by("index").first()
    if round_ is None:
        return []
    return list(
        Match.objects.filter(stage_round=round_, is_bye=False, status=Match.Status.SCHEDULED)
        .filter(Q(home_team__isnull=False) | Q(away_team__isnull=False))
        .select_related("home_team", "away_team")
        .order_by("sequence")
    )


def plan_swiss_round(
    stage, config, roster=None, *, keep_planned=False, keep_hand_set=False
) -> FixtureProposal:
    """The next Swiss round of ``stage``, without writing anything.

    One seat per match side plus a bye seat. ``roster`` defaults to the active entries; a
    row without an entry yet (a team brought in) is ranked after every team with results.

    ``keep_planned`` (the automatic pairing, which nobody previews): planned rows the pairings
    do not need are kept (cancelled) instead of deleted, and referees on planned rows stay.

    ``keep_hand_set``: matches of this round that hold teams set by hand (the Teams card of a
    match not paired yet) stay as set and only the other teams are drawn (``draw_round``).
    Without it the whole round is drawn and those matches are overwritten.
    """
    if roster is None:
        roster = load_roster(stage)
    next_index = _next_round_index(stage, config)
    _assert_previous_round_complete(stage, next_index)
    if len(roster) < 2:
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: Swiss needs at least 2 active teams, has {len(roster)}."
        )
    where = f"Swiss round {next_index} for stage {stage.name!r}"

    # A round planned ahead (#378): its pending rows take the pairings, keeping their times,
    # tables and referees; rows beyond what is needed go, pairings beyond the rows get new ones.
    planned_round = StageRound.objects.filter(stage=stage, index=next_index).first()
    rows = []
    if planned_round is not None:
        rows = list(
            Match.objects.filter(
                stage_round=planned_round, is_bye=False, status=Match.Status.SCHEDULED
            )
            .select_related("field", "stage__league", "home_team", "away_team")
            .order_by("sequence")
        )
    hand_rows = [m for m in rows if m.home_team_id or m.away_team_id] if keep_hand_set else []
    full_rows = [m for m in hand_rows if m.home_team_id and m.away_team_id]
    # Team id -> (row, side) of a team set alone into a match.
    half = {
        getattr(m, f"{side}_team_id"): (m, side)
        for m in hand_rows
        if m not in full_rows
        for side in ("home", "away")
        if getattr(m, f"{side}_team_id")
    }
    kept = {pk for m in full_rows for pk in (m.home_team_id, m.away_team_id)}
    if planned_round is not None:
        # A pair set by hand and already played (or forfeited) has had its match of this round.
        settled = (
            Match.objects.filter(
                stage_round=planned_round, home_team__isnull=False, away_team__isnull=False
            )
            .exclude(status__in=[Match.Status.SCHEDULED, Match.Status.CANCELLED])
            .values_list("home_team_id", "away_team_id")
        )
        kept.update(pk for pair in settled for pk in pair)
    playing = {row.team.pk for row in roster}
    for m in hand_rows:
        for team in (m.home_team, m.away_team):
            if team is not None and team.pk not in playing:
                raise FixtureGenerationError(
                    f"{where}: {team.name} is set by hand in {m.code} but is not among the "
                    f"teams of this round. Take it out on the match page of {m.code}, or draw "
                    f"the whole round again."
                )

    ranked = _rank_roster(stage, roster, first_round=next_index == 1)
    played_pairs = _played_pairs(stage)
    try:
        draw = draw_round(
            ranked, played_pairs, prior_bye_team_ids(stage), kept=kept, half=frozenset(half)
        )
    except _DfsBudgetExceeded as exc:
        logger.error(
            "Swiss DFS budget exhausted for stage %s round %s; N=%d, prior pairs=%d.",
            stage.pk,
            next_index,
            len(ranked),
            len(played_pairs),
        )
        raise FixtureGenerationError(
            f"{where}: pairing search exceeded its iteration budget (likely a corrupted "
            f"played-pairs set). Contact an operator to inspect the stage's match rows."
        ) from exc
    bye_team = draw.bye
    if draw.needs_bye and bye_team is None:
        raise FixtureGenerationError(
            f"{where}: all remaining active teams have already received a bye; "
            f"host must intervene (drop a team, or finish the Swiss stage early)."
        )
    if draw.pairing is None:
        raise FixtureGenerationError(
            f"{where}: cannot be paired without rematches. Options: finish the "
            f"stage early, add teams, or reduce swiss_rounds."
        )

    # A pair drawn for a team set alone into a match goes into that match, the team on the
    # side it was set on; the other pairs take the free rows.
    pairs, own_slot = [], {}
    for index, (home, away) in enumerate(_home_away(draw.pairing)):
        seated = next((half[t.pk] for t in (home, away) if t.pk in half), None)
        if seated is not None:
            row, side = seated
            if getattr(row, f"{side}_team_id") != (home.pk if side == "home" else away.pk):
                home, away = away, home
            own_slot[index] = row
        pairs.append((home, away))
    free_rows = [m for m in rows if m not in hand_rows]
    slots, surplus = _slots_for_pairings(free_rows, len(pairs) - len(own_slot))
    dropped_pks = {m.pk for m in surplus} if not keep_planned else set()
    last = (
        Match.objects.filter(stage=stage).exclude(pk__in=dropped_pks).order_by("-sequence").first()
    )
    next_seq = (last.sequence if last else 0) + 1
    abbrev, order = stage.league.abbrev, stage.order
    tz = zoneinfo.ZoneInfo(stage.league.tournament.timezone)
    seats, matches, planned = [], [], {}
    section = f"Round {next_index}"

    def add(home_team, away_team, is_bye, slot=None, hand_set=()):
        nonlocal next_seq
        n = len(matches)
        home = Seat(key="bye" if is_bye else f"m{n}h", team=home_team)
        away = None if is_bye else Seat(key=f"m{n}a", team=away_team)
        seats.extend(seat for seat in (home, away) if seat)
        if slot is not None:
            sequence, code = slot.sequence, slot.code
            planned[slot.pk] = PlannedRow(
                pk=slot.pk,
                code=slot.code,
                label=slot.code,
                planned_as=(slot.home_placeholder, slot.away_placeholder),
                note=describe_planned(slot, tz),
            )
        else:
            sequence = next_seq
            code = match_code(abbrev, order, sequence, is_bye)
            next_seq += 1
        matches.append(
            ProposedMatch(
                sequence=sequence,
                code=code,
                section=section,
                home_seat=home.key,
                away_seat=away.key if away else None,
                is_bye=is_bye,
                in_round=True,
                fills=slot.pk if slot is not None else None,
                hand_set=hand_set,
            )
        )

    if bye_team is not None:
        add(bye_team, None, True)
    free_slots = iter(slots)
    for pair_index, (home, away) in enumerate(pairs):
        if pair_index in own_slot:
            row = own_slot[pair_index]
            add(home, away, False, row, ("home",) if row.home_team_id else ("away",))
        else:
            add(home, away, False, next(free_slots, None))
    for row in full_rows:
        add(row.home_team, row.away_team, False, row, ("home", "away"))
    return FixtureProposal(
        stage=stage,
        kind=STAGE_TYPE_SWISS,
        seats=seats,
        matches=matches,
        roster=list(roster),
        round_index=next_index,
        planned=planned,
        keep_planned=keep_planned,
        dropped=[] if keep_planned else _planned_rows(surplus, tz),
        kept=_planned_rows(surplus, tz) if keep_planned else [],
        set_by_hand=[
            (m.pk, m.home_team_id, m.away_team_id) for m in rows if m.home_team_id or m.away_team_id
        ],
        # Round 1 paired from scratch: rounds 2..R are planned ahead as pending rows (#378).
        later_rounds=(
            max(0, (config.swiss_rounds or 0) - 1)
            if next_index == 1 and planned_round is None and draw.pairing
            else 0
        ),
    )


def generate_swiss_round(
    stage, *, actor=None, fingerprint=None, edits=None, keep_planned=False, confirmed_kinds=None
) -> StageRound:
    """Generate the next Swiss round for ``stage`` inside one locked transaction.

    A round planned ahead (#378) is filled instead of created: its pending rows take the
    pairings and keep their times, tables and referees. ``keep_planned`` is for the automatic
    pairing: planned rows left over are cancelled, not deleted, and no referee is unassigned.
    ``edits.hand_set`` says what happens to pairs set by hand (``plan_swiss_round``).
    """
    keep_hand_set = edits is not None and edits.hand_set == HAND_SET_KEEP
    with transaction.atomic(), actor_context(actor):
        stage, config = lock_stage(stage, STAGE_TYPE_SWISS, lock_parents=("league",))

        def planner(stage, config, roster):
            return plan_swiss_round(
                stage, config, roster, keep_planned=keep_planned, keep_hand_set=keep_hand_set
            )

        result = review(stage, config, planner, load_roster(stage, for_update=True), edits)
        written = commit_review(stage, result, edits, fingerprint, confirmed_kinds)
        proposal = result.proposal
        round_ = proposal.written_round
        round_.paired_at = timezone.now()
        round_.save(update_fields=["paired_at"])
        if proposal.later_rounds:
            _plan_later_rounds(stage, config, sum(not m.is_bye for m in proposal.matches))
        setattr(round_, GENERATED_MATCH_COUNT_ATTR, len(written))
        setattr(round_, NEEDS_SLOT_COUNT_ATTR, written.needs_slot)
        setattr(round_, DELETED_ROW_COUNT_ATTR, len(written.deleted))
        setattr(round_, UNASSIGNED_REFEREE_COUNT_ATTR, written.unassigned)
        setattr(round_, KEPT_ROW_COUNT_ATTR, len(written.kept))
    return round_


def _next_sequence(stage) -> int:
    last = Match.objects.filter(stage=stage).order_by("-sequence").first()
    return (last.sequence if last else 0) + 1


def _home_away(pairing):
    for pair_index, (a, b) in enumerate(pairing):
        yield (a, b) if pair_index % 2 == 0 else (b, a)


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


def _planned_rows(surplus, tz):
    return [
        PlannedRow(
            pk=m.pk,
            code=m.code,
            label=m.code,
            planned_as=(m.home_placeholder, m.away_placeholder),
            note=describe_planned(m, tz),
        )
        for m in surplus
    ]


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


def _rank_roster(stage, roster, *, first_round):
    """Roster teams ordered by standings; round 1 (all level) follows the entries' seeds."""
    by_id = {row.team.pk: row for row in roster}
    ranked = [row.team for row in standings.compute(stage) if row.team.pk in by_id]
    ranked_ids = {team.pk for team in ranked}
    if len(ranked_ids) != len(ranked):
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: standings returned duplicate team ids "
            f"for active teams ({[team.pk for team in ranked]}); aborting round generation."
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
    ``incomplete`` (``outstanding`` scheduled matches) or ``ok``.

    ``withdrawn_open``: scheduled matches of withdrawn teams. They wait for the organizers'
    decision (forfeit or reschedule) and do not hold up the next round.
    """

    state: str
    previous_index: int | None
    outstanding: int
    withdrawn_open: int = 0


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
    withdrawn = StageEntry.objects.filter(stage=stage, status=StageEntry.Status.WITHDRAWN).values(
        "team_id"
    )
    of_withdrawn = Q(home_team_id__in=withdrawn) | Q(away_team_id__in=withdrawn)
    counts = prev.matches.filter(status=Match.Status.SCHEDULED).aggregate(
        scheduled=Count("pk"), withdrawn=Count("pk", filter=of_withdrawn)
    )
    outstanding = counts["scheduled"] - counts["withdrawn"]
    return PreviousRoundStatus(
        "incomplete" if outstanding else "ok", previous_index, outstanding, counts["withdrawn"]
    )


def _played_pairs(stage):
    """Team-id pairs with a non-cancelled match of a paired Swiss round (byes and stray rows
    excluded). A pair set by hand in a round not paired yet has not played."""
    qs = Match.objects.filter(
        stage=stage,
        stage_round__paired_at__isnull=False,
        home_team__isnull=False,
        away_team__isnull=False,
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
