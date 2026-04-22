"""Auto-seed from previous stage (#25).

Populates a target Single-Elim stage's StageEntry rows with seeds
from the source stage's standings. Does NOT generate fixtures —
fixture generation is a separate service call.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from django.db import transaction
from django.utils import timezone

from core.models import Stage
from soccer import standings
from soccer.fixtures.common import actor_context
from soccer.models import STAGE_TYPE_SINGLE_ELIM, SoccerStageConfig

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from core.models import StageEntry, Team, User
    from soccer.standings import Row


class AutoSeedError(Exception):
    """Host-facing auto-seed failure. The message is shown verbatim."""


class AutoSeedTieAtCut(AutoSeedError):
    """Fallback decided qualification at the cut line; host must confirm.

    Carries the tied teams, the cut position (``N``), and the full
    ranked source standings so the confirm template can render a
    table of the affected rows.
    """

    def __init__(
        self,
        tied_teams: list[Team],
        cut_position: int,
        source_rows: list[Row],
    ):
        self.tied_teams = tied_teams
        self.cut_position = cut_position
        self.source_rows = source_rows
        names = ", ".join(t.name for t in tied_teams)
        super().__init__(
            f"Tie at qualification cut ({cut_position}): {names}. "
            f"Host must confirm before fixtures are seeded."
        )


@dataclass(frozen=True)
class AutoSeedResult:
    """Return value on successful commit.

    ``entries`` is the freshly-inserted StageEntry list, seed-ordered.
    ``tied_at_cut`` is non-empty iff the caller passed a matching
    ``confirm_cut`` on an actual tie; empty on clean seeds.
    """

    entries: list[StageEntry]
    tied_at_cut: list[Team]


class ConfirmedCutSnapshot(NamedTuple):
    """A snapshot of the tie-at-cut state the host saw + agreed to.

    The service proceeds past the tie-at-cut gate only when every
    field matches the currently-computed values: the cut position
    (``N``), the set of team IDs in the tied run, AND the set of
    team IDs that will qualify (top-N). The qualifying-IDs field
    matters because the same tied set can represent a different
    qualifying decision (e.g. a new top-1 team entering between
    modal render and confirm POST leaves the tied set unchanged
    but shifts who qualifies).

    Hashable and equality-comparable by value — frozenset members
    make the comparison order-independent.
    """

    cut_position: int
    tied_ids: frozenset[int]
    qualifying_ids: frozenset[int]


def _sporting_key(row):
    """The four-tuple that decides sporting rank before the
    deterministic fallback: (points, goal_diff, h2h_points,
    h2h_goal_diff). Two rows with equal sporting key are
    distinguished only by start_number / seed / id."""
    return (
        row.points,
        row.goal_diff,
        row.h2h_points,
        row.h2h_goal_diff,
    )


def _detect_cut_tie(rows, *, n):
    """Return the list of teams whose qualification was fallback-
    decided at the rank-N-1 / rank-N boundary, or ``[]`` if the cut
    is clean. See spec §2.3.

    ``rows`` is the ranked output of ``standings.compute``; ``n`` is
    the number of qualifiers (target's ``se_bracket_size``). Rows
    are zero-indexed: rank ``r`` lives at ``rows[r-1]`` but the rule
    is easier to read with 1-based rank, so we convert inline.
    """
    # Boundary shortcut: when supply == N (or fewer — caller already
    # refused that), there's no row at rank N so the run can't
    # straddle the cut.
    if len(rows) <= n:
        return []

    last_q = rows[n - 1]  # rank N (last qualifier)
    first_out = rows[n]  # rank N+1 (first non-qualifier)
    if _sporting_key(last_q) != _sporting_key(first_out):
        return []  # the cut divides distinct sporting keys — clean.

    # They share a sporting key. Expand outwards to the maximal run
    # sharing that key.
    key = _sporting_key(last_q)
    lo = n - 1
    while lo > 0 and _sporting_key(rows[lo - 1]) == key:
        lo -= 1
    hi = n
    while hi + 1 < len(rows) and _sporting_key(rows[hi + 1]) == key:
        hi += 1

    run = rows[lo : hi + 1]
    if not any(r.resolved_by_fallback for r in run):
        return []
    return [r.team for r in run]


def auto_seed_from_source(
    target_stage: Stage,
    *,
    confirm_cut: ConfirmedCutSnapshot | None = None,
    actor: User | None = None,
) -> AutoSeedResult:
    """Populate ``target_stage`` StageEntry rows from source standings.

    ``confirm_cut`` is the snapshot of (cut_position, tied team IDs,
    qualifying team IDs) the host agreed to when they clicked
    Confirm on the tie-at-cut modal. If it exactly matches the
    currently-computed values the service proceeds; any mismatch
    — a new team entered, a result flipped, the cut drifted — and
    the service re-raises ``AutoSeedTieAtCut`` so the view
    re-renders with the current state. ``None`` means "no
    confirmation provided" — the service raises on any tie.

    Binding all three fields (not just tied IDs) is load-bearing
    because the same tied set can represent a different qualifying
    decision: e.g. the host confirmed {A,B} out of {A,B,C} tied at
    N=2, but a new team entered before the confirm POST, qualified
    at rank 1 alone, and the tied set stayed {A,B,C} at ranks 2-4
    — now the new team+A qualify and the host never agreed to
    that. The snapshot comparison detects this via the qualifying-
    IDs field. Still no server-stored state — the snapshot is
    round-tripped through a ``django.core.signing``-signed hidden
    form field, and CSRF protects the form.

    See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
    """
    with transaction.atomic(), actor_context(actor):
        locked_target = Stage.objects.select_for_update().get(pk=target_stage.pk)
        config = _assert_target_config(locked_target)
        source_stage = _assert_seed_source(config)
        locked_source = _lock_source_stage(locked_target, source_stage)
        _assert_source_invariants(locked_target, locked_source)
        _assert_target_no_matches(locked_target)
        _assert_target_no_pipeline_entries(locked_target)
        _assert_target_not_frozen(locked_target)
        _assert_source_complete(locked_source)
        _lock_source_entries(locked_source)
        _lock_source_matches(locked_source)
        # Lock every Team referenced by the source entries BEFORE
        # standings.compute() reads their start_number / seed for
        # the fallback sort. Without this lock, a concurrent admin
        # edit of a team's start_number could race between compute
        # and the bulk_create insert, so the seeded bracket would
        # reflect a stale fallback ordering. Locked in pk ASC order
        # to keep concurrent auto-seeds from deadlocking on the
        # Team table.
        _lock_source_teams(locked_source)
        rows = standings.compute(locked_source)
        # standings.compute() is documented to return rows in
        # rank-ascending order (rank 1 first). Auto-seed slices
        # rows[:n] to pick the top-N qualifiers, so a future
        # refactor that returns rows in a different order would
        # silently mis-seed brackets. Explicit raise (not assert)
        # so the guard still fires under Python -O.
        _assert_rank_ascending(rows)
        n = config.se_bracket_size
        a = len(rows)
        if a < n:
            logger.error(
                "Auto-seed supply short: target=%s source=%s N=%d A=%d",
                locked_target.pk,
                locked_source.pk,
                n,
                a,
            )
            raise AutoSeedError(_supply_short_message(n=n, a=a))

        tied_run = _detect_cut_tie(rows, n=n)
        if tied_run:
            current_snapshot = ConfirmedCutSnapshot(
                cut_position=n,
                tied_ids=frozenset(t.pk for t in tied_run),
                qualifying_ids=frozenset(r.team.pk for r in rows[:n]),
            )
            if confirm_cut != current_snapshot:
                # Either no confirmation (None), or the host's
                # snapshot differs from the current one (different
                # cut position, different tied team set, or
                # different qualifying set). Either way, show the
                # modal and let the host re-confirm against the
                # live data.
                raise AutoSeedTieAtCut(tied_teams=tied_run, cut_position=n, source_rows=rows)

        entries = _replace_target_entries(locked_target, rows[:n])
        locked_config = SoccerStageConfig.objects.select_for_update().get(pk=config.pk)
        locked_config.auto_seeded_at = timezone.now()
        locked_config.save(update_fields=["auto_seeded_at"])
        logger.info(
            "Auto-seed: target=%s source=%s N=%d A=%d tied_at_cut=%d confirmed=%s actor=%s",
            locked_target.pk,
            locked_source.pk,
            n,
            a,
            len(tied_run),
            confirm_cut is not None,
            getattr(actor, "username", None),
        )
        return AutoSeedResult(entries=entries, tied_at_cut=tied_run)


def _replace_target_entries(target, top_rows):
    """Delete target's existing StageEntry rows, bulk_create fresh
    seeded rows (rank 1..N), and return them ordered by seed.

    Callers have already guaranteed the target has no Match rows
    (Task 4 preflight) and no pipeline-status entries, and have
    already locked every source Team row via _lock_source_teams
    so the league invariant we re-check below reads from rows no
    concurrent admin can mutate inside this transaction.

    ``bulk_create`` is used per spec §2.4 — per-row audit
    granularity is not wanted on the wholesale reset. Because it
    bypasses ``StageEntry.clean()``, we re-validate
    ``team.league == target.league`` from the already-locked Team
    rows before inserting; normal source data cannot violate this
    invariant but raw admin/SQL paths can, so the guard is
    fail-closed.
    """
    from core.models import StageEntry, Team

    team_ids = [row.team.pk for row in top_rows]
    # No select_for_update() here — _lock_source_teams already
    # locked every source-entry Team (superset of the top-N) in
    # pk order before standings.compute() ran. Re-locking here
    # would risk an inconsistent lock order with that upstream
    # call and would block readers without any correctness gain.
    locked_leagues = dict(Team.objects.filter(pk__in=team_ids).values_list("pk", "league_id"))
    _assert_locked_teams_match_target_league(target, top_rows, locked_leagues)
    target.entries.all().delete()
    to_create = [
        StageEntry(
            stage=target,
            team=row.team,
            seed=i,
            status=StageEntry.Status.ACTIVE,
        )
        for i, row in enumerate(top_rows, start=1)
    ]
    StageEntry.objects.bulk_create(to_create)
    return list(target.entries.select_related("team").order_by("seed", "id"))


def _assert_rank_ascending(rows):
    expected = list(range(1, len(rows) + 1))
    actual = [row.rank for row in rows]
    if actual != expected:
        raise AutoSeedError(
            "standings.compute() returned rows out of rank order "
            "(expected 1..N, got something else). Auto-seed refuses "
            "to seed a bracket from an unordered standings list."
        )


def _assert_locked_teams_match_target_league(target, top_rows, locked_leagues):
    offenders = [
        row.team for row in top_rows if locked_leagues.get(row.team.pk) != target.league_id
    ]
    if offenders:
        names = ", ".join(t.name for t in offenders)
        raise AutoSeedError(
            f"Refusing to seed: source contains team(s) from a different "
            f"league than target ({names}). Inspect source StageEntry rows."
        )


def _assert_target_config(target):
    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        raise AutoSeedError(
            f"Auto-seed v1 supports single_elim targets only "
            f"(stage {target.name!r} has stage_type={target.stage_type!r})."
        )
    config = getattr(target, "soccer_config", None)
    if config is None:
        raise AutoSeedError(f"Stage {target.name!r} has no SoccerStageConfig.")
    if config.se_bracket_size is None:
        raise AutoSeedError(f"Stage {target.name!r} has no se_bracket_size configured.")
    return config


def _assert_seed_source(config):
    if config.seed_source_stage_id is None:
        raise AutoSeedError(
            f"Stage {config.stage.name!r} has no seed_source_stage set; "
            f"configure one before auto-seeding."
        )
    return config.seed_source_stage


def _lock_source_stage(target, source):
    """Re-fetch the source Stage under ``SELECT FOR UPDATE``.

    Target is already locked by the caller. Taking the source lock
    second here is safe because every writer in the codebase that
    touches two Stage rows reaches them via ``auto_seed_from_source``
    (target-then-source); the sole-writer-ordering convention rules
    out an opposite-order actor racing us. No pk-ascending logic
    needed.
    """
    return Stage.objects.select_for_update().get(pk=source.pk)


def _assert_source_invariants(target, source):
    if source.pk == target.pk:
        raise AutoSeedError("seed_source_stage cannot be the stage itself.")
    if source.league_id != target.league_id:
        raise AutoSeedError("seed_source_stage must belong to the same league as the target stage.")
    if source.order >= target.order:
        raise AutoSeedError(
            f"seed_source_stage must come before the target stage "
            f"(source order {source.order}, target order {target.order})."
        )


def _assert_target_no_matches(target):
    """Refuse auto-seed when the target stage has ANY Match row.

    Both completed and scheduled matches block for the same reason —
    seeding destroys StageEntry rows the matches reference — and the
    remediation is identical (reset fixtures before re-seeding).
    The branch on ``status=completed`` was removed per codex
    round-1 review: two error messages for one disallowed state
    added mental load without a differentiated remediation.
    """
    from soccer.models import Match

    n = Match.objects.filter(stage=target).count()
    if n:
        raise AutoSeedError(
            f"Target stage {target.name!r} has {n} match row(s); reset fixtures before re-seeding."
        )


def _assert_target_no_pipeline_entries(target):
    from core.models import StageEntry

    bad = list(
        target.entries.filter(
            status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
        ).values_list("status", flat=True)
    )
    if bad:
        statuses = ", ".join(sorted(set(bad)))
        raise AutoSeedError(
            f"Target stage {target.name!r} has entries with pipeline "
            f"status(es) [{statuses}]; auto-seed refuses to replace them."
        )


def _assert_target_not_frozen(target):
    """Refuse auto-seed when any target entry is frozen.

    Every other StageEntry mutator (create/update/delete/bulk-copy)
    either blocks on ``frozen_at`` or routes through the explicit
    unfreeze-with-audit view. Auto-seed's wholesale delete+insert
    must honour that invariant: deleting a frozen entry without the
    audited unfreeze path would lose the "fixtures were generated
    from this participant set" signal. Preflight fails fail-closed.
    """
    frozen = target.entries.filter(frozen_at__isnull=False).count()
    if frozen:
        raise AutoSeedError(
            f"Target stage {target.name!r} has {frozen} frozen entry/entries; "
            f"unfreeze the stage before re-seeding so the audit trail is "
            f"preserved."
        )


def _assert_source_complete(source):
    from soccer.models import Match

    n = Match.objects.filter(stage=source, status=Match.Status.SCHEDULED).count()
    if n:
        raise AutoSeedError(
            f"Source stage {source.name!r} has {n} scheduled match(es); "
            f"finish or cancel them before seeding."
        )


def _lock_source_entries(source):
    """SELECT FOR UPDATE on source StageEntry rows in the statuses
    that feed standings.compute(). Serialises against source roster
    edits (withdraw/activate) for the duration of the service."""
    from core.models import StageEntry

    list(
        source.entries.select_for_update().filter(
            status__in=[StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN]
        )
    )


def _lock_source_matches(source):
    """SELECT FOR UPDATE on every source Match row.

    Without this lock, standings.compute() reads match rows with a
    plain queryset — so a concurrent result submission (or admin
    edit, or #24 resolver run) on the source could alter the
    computed standings after the preflight and before the target
    entries are written. Locking the matches serialises auto-seed
    against every path in the codebase that mutates Match.

    Source stages must be finished (no scheduled matches — see
    _assert_source_complete), so the row count is bounded by the
    final bracket/RR fixture count; locking all of them is cheap
    and avoids a correctness race at the cost of briefly blocking
    result edits on a completed stage (rare in practice).
    """
    from soccer.models import Match

    list(Match.objects.select_for_update().filter(stage=source))


def _lock_source_teams(source):
    """SELECT FOR UPDATE on every Team referenced by source
    entries, ordered by Team.pk ASC.

    standings.compute() reads Team.start_number / Team.seed for
    the deterministic fallback (see soccer/standings.py:_fallback_
    key), so a concurrent admin edit of those fields would mean
    the computed row order could reflect a snapshot that never
    existed — and the host confirm-snapshot binding would not
    catch the drift because it compares qualifying team IDs, not
    ranking. Locking the Team rows serialises auto-seed against
    every fallback-relevant admin edit until we commit.

    pk ASC ordering guarantees concurrent auto-seeds acquire
    Team locks in the same order and therefore cannot deadlock.
    """
    from core.models import StageEntry, Team

    team_ids = list(
        source.entries.filter(status__in=[StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN])
        .order_by("team_id")
        .values_list("team_id", flat=True)
    )
    if not team_ids:
        return
    list(Team.objects.select_for_update().filter(pk__in=team_ids).order_by("pk"))


def _supply_short_message(*, n, a):
    return (
        f"Target stage needs N={n} teams but source stage has A={a} "
        f"available. Options: shrink the target bracket, reactivate "
        f"a withdrawn source entry, or populate the remaining slots "
        f"manually."
    )
