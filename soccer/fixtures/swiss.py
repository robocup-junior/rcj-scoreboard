"""Swiss fixture generator — spec §7.2, issue #22.

Generates one round at a time: standings → bye (odd N) → DFS-paired
remainder. The hard no-rematch invariant is enforced by the played-pairs
set; a dead end raises ``FixtureGenerationError`` — there is no silent
rematch fallback.

See ``docs/superpowers/specs/2026-04-21-swiss-fixture-generator-design.md``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.db import transaction

from core.models import Stage, StageEntry, StageRound
from soccer import standings
from soccer.fixtures.common import actor_context, freeze_active_entries
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SWISS, Match

logger = logging.getLogger(__name__)


#: Name of the Python instance attribute ``generate_swiss_round``
#: stashes on its returned ``StageRound`` to carry the created-match
#: count out of the transaction without a re-query that would race
#: with a concurrent unfreeze. View-side success flashes
#: read it via ``getattr(result, GENERATED_MATCH_COUNT_ATTR, None)``.
#: Defining the string in one place keeps the producer
#: (``generate_swiss_round``) and the consumers (``core.swiss_round_
#: views`` and ``core.fixture_generation_views``) in lock-step; a
#: rename here is the only place that needs to change.
GENERATED_MATCH_COUNT_ATTR = "_created_match_count"


def generate_swiss_round(stage, *, actor=None) -> StageRound:
    """Generate the next Swiss round for ``stage``.

    See the design doc for the full flow. All reads and writes happen
    inside a single ``transaction.atomic()`` block that starts with a
    row-level lock on the ``Stage``; under a backend that honours
    ``SELECT FOR UPDATE`` (PostgreSQL, MySQL), concurrent generators
    serialise on the Stage row. SQLite treats ``select_for_update`` as
    a no-op (documented Django behaviour), so the dev/test database
    relies on single-process convention rather than DB-level locking.
    Production (PostgreSQL per spec §18) gets the real guarantee.

    Home/away orientation uses ``pair_index % 2`` parity within a
    single round (matches the RR generator's inner-pair rule). Across
    rounds this leaves up to a +1 home skew for a team that stays at
    rank 0 every round — accepted in v1 per spec §7.2 ("strict
    home/away balancing… not v1"); tracked as future work.

    Returns the freshly-created ``StageRound``. Raises
    ``FixtureGenerationError`` on any guard failure or when the round
    cannot be paired without rematches (hard no-rematch invariant).
    """
    with transaction.atomic(), actor_context(actor):
        # ``select_related("soccer_config", ...)`` is intentionally omitted
        # here: ``soccer_config`` is a reverse OneToOne that may legally
        # be missing (``_assert_swiss_config`` checks for that), and on
        # PostgreSQL ``SELECT FOR UPDATE`` across the nullable outer join
        # that Django emits for absent reverse OneToOnes raises
        # ``NotSupportedError``. Lock the Stage row only; fetch
        # ``soccer_config`` via the reverse accessor afterwards, which
        # triggers one extra query but keeps the lock path portable.
        locked_stage = Stage.objects.select_for_update().select_related("league").get(pk=stage.pk)
        _assert_stage_type_is_swiss(locked_stage)
        config = _assert_swiss_config(locked_stage)
        next_index = _assert_under_max_rounds(locked_stage, config)
        _assert_previous_round_complete(locked_stage, next_index)

        # ``_active_ranked``'s fail-closed guard ensures its output is
        # exactly the active-entry set, so its length doubles as the
        # minimum-entries check without a separate COUNT query.
        active_ranked = _active_ranked(locked_stage)
        n = len(active_ranked)
        if n < 2:
            raise FixtureGenerationError(
                f"Stage {locked_stage.name!r}: Swiss needs at least 2 active entries, has {n}."
            )

        bye_team = None
        if n % 2 == 1:
            prior_bye_ids = prior_bye_team_ids(locked_stage)
            bye_team = select_bye(active_ranked, prior_bye_team_ids=prior_bye_ids)
            if bye_team is None:
                raise FixtureGenerationError(
                    f"Swiss round {next_index} for stage {locked_stage.name!r}: "
                    f"all remaining active teams have already received a bye; "
                    f"host must intervene (drop a team, or finish the Swiss "
                    f"stage early)."
                )

        to_pair = [t for t in active_ranked if bye_team is None or t.pk != bye_team.pk]
        played_pairs = _played_pairs(locked_stage)
        try:
            pairing = _dfs_pair(to_pair, played_pairs)
        except _DfsBudgetExceeded as exc:
            # The DFS budget only exhausts on pathological states
            # (e.g., a hand-mutated played-pairs set that forces
            # exponential backtracking). Surface a clear host error
            # rather than letting the request hang.
            # error (not warning): exhaustion indicates pathological
            # state (corrupted played-pairs, hand-mutated rows). The
            # host needs paging-level visibility, not an info-level
            # line buried in volume.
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

        next_seq = _next_sequence(locked_stage)
        created_match_count = 0
        if bye_team is not None:
            # Match.save() auto-fills 10:0 / points_win and flips status
            # to COMPLETED for is_bye=True rows (soccer/models.py
            # _apply_auto_fills).
            Match(
                stage=locked_stage,
                stage_round=round_,
                group=None,
                sequence=next_seq,
                home_team=bye_team,
                away_team=None,
                is_bye=True,
                status=Match.Status.SCHEDULED,
            ).save()
            next_seq += 1
            created_match_count += 1
        for pair_index, (a, b) in enumerate(pairing):
            home, away = (a, b) if pair_index % 2 == 0 else (b, a)
            Match(
                stage=locked_stage,
                stage_round=round_,
                group=None,
                sequence=next_seq,
                home_team=home,
                away_team=away,
                status=Match.Status.SCHEDULED,
                is_bye=False,
            ).save()
            next_seq += 1
            created_match_count += 1

        freeze_active_entries(locked_stage)

        # Stash the count on the returned instance so callers (e.g. the
        # fixture-generation view's success flash) can report it without
        # re-querying after the transaction commits — that re-query would
        # race with a concurrent unfreeze and could under-report.
        # Non-persistent: it's a Python instance attr, never written to
        # the DB. The attribute name is GENERATED_MATCH_COUNT_ATTR so a
        # rename only needs to change the constant.
        setattr(round_, GENERATED_MATCH_COUNT_ATTR, created_match_count)
    return round_


def _active_ranked(stage):
    """Return active-entry teams ordered highest-rank-first per
    ``soccer.standings.compute``.

    Withdrawn entries keep their past matches but drop out of future
    pairings. We filter ``compute``'s output because it already
    includes withdrawn rows for complete historical standings display.

    Row-lock on active StageEntry rows: without this, an admin path
    that re-points ``StageEntry.team`` mid-transaction (admin does not
    take the Stage lock) could slip a new team pointer between our
    ranking read and our Match writes, leaving a fixture row with a
    team that is not the currently-active participant. Locking the
    StageEntry rows in the same transaction makes admin writers wait.

    Fail-closed consistency guard: the set of team ids returned MUST
    match the set of active StageEntry team ids exactly, with no
    duplicates. A mismatch (e.g., a bug in ``standings.compute``, a
    race that deleted an entry mid-transaction, or data corruption)
    raises ``FixtureGenerationError`` rather than silently generating
    a round that skips a team or pairs a phantom one.
    """
    active_team_ids = set(
        stage.entries.select_for_update()
        .filter(status=StageEntry.Status.ACTIVE)
        .values_list("team_id", flat=True)
    )
    rows = standings.compute(stage)
    ranked = [row.team for row in rows if row.team.pk in active_team_ids]
    ranked_ids = [t.pk for t in ranked]
    if len(set(ranked_ids)) != len(ranked_ids):
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: standings returned duplicate team ids "
            f"for active entries ({ranked_ids}); aborting round generation."
        )
    if set(ranked_ids) != active_team_ids:
        missing = active_team_ids - set(ranked_ids)
        extra = set(ranked_ids) - active_team_ids
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: active-entry set disagrees with "
            f"standings (missing={sorted(missing)}, extra={sorted(extra)}); "
            f"aborting round generation."
        )
    return ranked


def prior_bye_team_ids(stage):
    """Return the set of ``team_id`` values that already hold a bye
    in ``stage`` (i.e., rows where ``Match.is_bye=True``).

    Pure read; does not acquire any lock. Safe to call outside the
    generator's ``SELECT FOR UPDATE`` transaction.
    """
    return set(
        Match.objects.filter(stage=stage, is_bye=True).values_list("home_team_id", flat=True)
    )


@dataclass(frozen=True, slots=True)
class PreviousRoundStatus:
    """Result of inspecting the round preceding ``target_round_index``.

    ``state`` is one of:

    * ``"none"`` -- no previous round exists (target_round_index is 1
      or the stage has no rounds yet). Callers treat this as
      "vacuously complete" -- there is nothing to be incomplete.
    * ``"empty"`` -- the previous StageRound row exists but has zero
      matches in any state. Indicates corrupted/hand-created state;
      the generator never produces this. Generation must NOT proceed.
    * ``"incomplete"`` -- the previous round has at least one match
      with status=SCHEDULED. Generation must NOT proceed; the host
      should finish (or cancel) the outstanding matches first. The
      ``outstanding`` count names how many.
    * ``"ok"`` -- the previous round has matches and none are
      SCHEDULED (cancelled/forfeited/completed/withdrawn-forfeit are
      all acceptable). Generation may proceed.

    ``previous_index`` is the index of the previous round (i.e.,
    ``target_round_index - 1``), or ``None`` when ``state == "none"``
    and target_round_index is 1.
    """

    state: str
    previous_index: int | None
    outstanding: int


def previous_round_status(stage, target_round_index: int) -> PreviousRoundStatus:
    """Inspect the round preceding ``target_round_index``.

    Pure read; does not lock. Both the generator's authoritative
    guard and the view planner's advisory precondition row consume
    this so their semantics cannot drift.
    """
    if target_round_index <= 1:
        return PreviousRoundStatus(state="none", previous_index=None, outstanding=0)
    previous_index = target_round_index - 1
    prev = StageRound.objects.filter(stage=stage, index=previous_index).first()
    if prev is None:
        return PreviousRoundStatus(state="none", previous_index=previous_index, outstanding=0)
    total = prev.matches.count()
    if total == 0:
        return PreviousRoundStatus(state="empty", previous_index=previous_index, outstanding=0)
    outstanding = prev.matches.filter(status=Match.Status.SCHEDULED).count()
    if outstanding > 0:
        return PreviousRoundStatus(
            state="incomplete", previous_index=previous_index, outstanding=outstanding
        )
    return PreviousRoundStatus(state="ok", previous_index=previous_index, outstanding=0)


def _played_pairs(stage):
    """Return every pair of team ids that already has a non-cancelled
    Swiss-round match in the stage.

    Filters:
    - ``stage_round__isnull=False`` — only Swiss-round matches count.
      Any match in a Swiss stage that lacks a ``stage_round`` is
      contamination (bulk-path bypass, data migration, raw SQL) and
      must NOT poison the played-pairs set. ``Match._record_stage_
      round_invariants`` rejects such rows on every ``save()`` — this
      filter is defence in depth.
    - ``away_team__isnull=False`` — drops bye rows (they carry no
      opponent pair). Redundant with ``is_bye`` but both phrasings
      agree and the filter is cheaper than the model flag.
    - ``home_team__isnull=False`` — symmetric with above; also drops
      placeholder rows that may briefly have a null home side.
    - ``.exclude(status=CANCELLED)`` — cancelled matches free the
      pair for future generation (spec §7.2 per-round algorithm).
    """
    qs = Match.objects.filter(
        stage=stage,
        stage_round__isnull=False,
        home_team__isnull=False,
        away_team__isnull=False,
    ).exclude(status=Match.Status.CANCELLED)
    return {
        frozenset({home_id, away_id})
        for home_id, away_id in qs.values_list("home_team_id", "away_team_id")
    }


def _next_sequence(stage):
    last = (
        Match.objects.filter(stage=stage)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
    )
    return (last or 0) + 1


def _assert_stage_type_is_swiss(stage):
    if stage.stage_type != STAGE_TYPE_SWISS:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a Swiss stage (stage_type={stage.stage_type!r})."
        )


def _assert_swiss_config(stage):
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    if config.swiss_rounds is None:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has no swiss_rounds value "
            f"despite stage_type=swiss — the row bypassed clean() "
            f"(check for a stray .update() that set rr_legs or "
            f"se_bracket_size on this row)."
        )
    return config


def _assert_under_max_rounds(stage, config):
    """Return the 1-based index of the round about to be generated.

    Raises if the stage already has ``swiss_rounds`` rounds.
    """
    last = (
        StageRound.objects.filter(stage=stage)
        .order_by("-index")
        .values_list("index", flat=True)
        .first()
    )
    next_index = (last or 0) + 1
    if next_index > config.swiss_rounds:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {config.swiss_rounds} "
            f"round(s) generated (the configured maximum)."
        )
    return next_index


def _assert_previous_round_complete(stage, next_index):
    """Refuse generation when the previous round is empty or has any
    scheduled matches outstanding. See ``previous_round_status`` for
    the full state machine.
    """
    status = previous_round_status(stage, next_index)
    if status.state in ("none", "ok"):
        return
    if status.state == "empty":
        raise FixtureGenerationError(
            f"Stage {stage.name!r}: cannot generate Swiss round {next_index}; "
            f"round {status.previous_index} has no matches. The round row "
            f"appears to be hand-created or migration-corrupted; an "
            f"operator should inspect or delete it before continuing."
        )
    # state == "incomplete"
    raise FixtureGenerationError(
        f"Stage {stage.name!r}: cannot generate Swiss round {next_index}; "
        f"round {status.previous_index} has {status.outstanding} unplayed match(es). "
        f"Finish (or cancel) them first."
    )


# Hard ceiling on _dfs_pair recursive calls before we abort.
# For N teams, the realistic upper bound of a rematch-free pairing
# search is modest (~N^2 recursive calls in the pathological late-
# round case), but a hand-mutated played-pairs state can push the
# search into exponential backtracking. Aborting at 100k gives every
# realistic tournament (N ≤ 128) orders-of-magnitude headroom while
# keeping catastrophic states bounded in wall-clock time.
_DFS_PAIR_CALL_LIMIT = 100_000


class _DfsBudgetExceeded(Exception):
    """Raised by the DFS helper when its call-budget is exhausted."""


def _dfs_pair(teams_by_rank, played_pairs):
    """Pair ``teams_by_rank`` with DFS nearest-rank-first backtracking.

    ``teams_by_rank`` is a list ordered highest-rank-first (e.g. the
    output of ``standings.compute`` filtered to active entries, minus
    the bye recipient). ``played_pairs`` is a set of
    ``frozenset({team_a.pk, team_b.pk})`` covering every prior match
    in this stage whose status is not CANCELLED.

    Returns a list of ``(home, away)`` tuples, one per pair, in rank
    order, or ``None`` if no rematch-free pairing exists.

    Determinism: the candidate-enumeration order is fixed by
    ``teams_by_rank``, so given the same inputs the function always
    returns the same output. The first solution is the one where each
    high-ranked team takes the highest-ranked rematch-free opponent.

    Budget: the recursion is bounded by ``_DFS_PAIR_CALL_LIMIT``. If
    exhausted — only reachable on pathological hand-mutated states —
    raises ``_DfsBudgetExceeded``. Callers translate that into a
    host-facing ``FixtureGenerationError``.
    """
    # Use a single-element list so the inner recursion can mutate it.
    budget = [_DFS_PAIR_CALL_LIMIT]

    def _go(subteams, pairs):
        if budget[0] <= 0:
            raise _DfsBudgetExceeded()
        budget[0] -= 1
        if not subteams:
            return []
        top = subteams[0]
        rest = subteams[1:]
        for i, candidate in enumerate(rest):
            if frozenset({top.pk, candidate.pk}) in pairs:
                continue
            tail = rest[:i] + rest[i + 1 :]
            sub = _go(tail, pairs)
            if sub is not None:
                return [(top, candidate), *sub]
        return None

    return _go(teams_by_rank, played_pairs)


def select_bye(active_ranked, *, prior_bye_team_ids):
    """Pick the lowest-ranked team that has NOT yet had a bye.

    ``active_ranked`` is the active-entry team list ordered
    highest-rank-first. ``prior_bye_team_ids`` is a set of
    ``team.pk`` for teams that already hold an ``is_bye=True`` row
    in the stage.

    Returns the selected team (an object with ``.pk``) or ``None`` if
    every team in ``active_ranked`` already has a bye — the caller
    surfaces that as ``FixtureGenerationError``.
    """
    for team in reversed(active_ranked):
        if team.pk not in prior_bye_team_ids:
            return team
    return None
