"""Round-robin (Berger tables) fixture generator — spec §7.1, issue #20."""

from __future__ import annotations

import logging
from typing import NamedTuple

from django.db import transaction
from django.db.models import Case, IntegerField, Value, When

from core.models import Stage, StageEntry
from soccer.fixtures.common import (
    actor_context,
    freeze_active_entries,
    group_sort_key,
)
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_ROUND_ROBIN, SUPPORTED_RR_LEGS, Match

logger = logging.getLogger(__name__)


class _Pairing(NamedTuple):
    """One round-robin fixture before persistence.

    ``ordinal`` is the pair-index inside a (group, round) bucket —
    stable so multi-match rounds retain their Berger-table order
    after the cross-group interleave.
    """

    round_index: int
    group: int | None
    ordinal: int
    home: StageEntry
    away: StageEntry


def _ordered_pairings(stage, groups, rr_legs):
    """Flatten per-group Berger pairings to one stage-wide list,
    sorted round-first with ``None``-group ahead of numeric groups.

    Returns ``list[_Pairing]``. Groups of size 1 emit nothing and
    log a warning; the stage-level ``freeze_active_entries(stage)``
    call still fires for them because it queries the DB directly
    rather than this dict.
    """
    pairings: list[_Pairing] = []
    for group_key, entries in groups.items():
        if len(entries) == 1:
            logger.warning(
                "Stage %s group %s has only 1 active entry; no matches generated.",
                stage,
                group_key,
            )
            continue
        berger = _berger_pairings_for_group(entries, rr_legs=rr_legs)
        for ordinal, (rnd, home, away) in enumerate(berger):
            pairings.append(_Pairing(rnd, group_key, ordinal, home, away))
    pairings.sort(key=lambda p: (p.round_index, group_sort_key(p.group), p.ordinal))
    return pairings


def _create_matches(stage, pairings):
    """Persist one Match per pairing, in the order given.

    Uses ``Match.save()`` (not ``bulk_create``) so the
    ``_generate_code()`` / ``_validate()`` hooks fire. The caller
    owns the surrounding transaction.
    """
    created: list[Match] = []
    for sequence, p in enumerate(pairings, start=1):
        match = Match(
            stage=stage,
            group=p.group,
            sequence=sequence,
            home_team=p.home.team,
            away_team=p.away.team,
            status=Match.Status.SCHEDULED,
            is_bye=False,
        )
        match.save()
        created.append(match)
    return created


def _active_entries_by_group(stage):
    """Return ``{group_key: [StageEntry, ...]}`` covering every group
    that has *any* (active or not) entry in the stage.

    Active entries are ordered by ``(seed IS NULL, seed, id)``. Empty
    active lists for a declared group stay in the dict so the guard
    can fire on "group exists but has no active entries"
    (withdrawn-only groups). Ungrouped stages produce a single
    ``None`` key.

    The ordering is RR-specific (Berger seats consume the initial
    seed order). Swiss (#22) will read the same stage.entries but
    order by standings, not initial seed; keep this helper private
    to RR.
    """
    declared_groups = list(
        stage.entries.values_list("group", flat=True).distinct().order_by("group")
    )
    qs = (
        stage.entries.filter(status=StageEntry.Status.ACTIVE)
        .annotate(
            _seed_null=Case(
                When(seed__isnull=True, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by("group", "_seed_null", "seed", "id")
    )
    buckets: dict = {g: [] for g in declared_groups}
    for entry in qs:
        buckets[entry.group].append(entry)
    return buckets


def generate_round_robin(stage, *, actor=None):
    """Generate round-robin fixtures for ``stage``.

    See ``docs/superpowers/specs/2026-04-20-round-robin-fixtures-design.md``.

    All reads of participants, config, and existing matches happen inside
    a single ``transaction.atomic()`` block that begins with a row-level
    lock on the ``Stage``. Two concurrent generators serialise here, as do
    host-facing roster-edit views, which take the same Stage lock via
    ``core.stage_entry_views._lock_stage_for_write`` — so such an edit
    either wins the lock and commits before us (we see its state) or waits
    for us to finish. The ``StageEntry`` admin does not take that lock, so
    admin-time roster edits are not coordinated here.
    """
    with transaction.atomic(), actor_context(actor):
        # Lock the Stage row: it is the serialization point between
        # concurrent generators. Host-facing roster-edit views take the
        # same Stage lock (core/stage_entry_views.py::_lock_stage_for_write),
        # so they serialise against generation too; the StageEntry admin
        # does not. The joined soccer_config/league are a one-query
        # snapshot of committed state, not separately locked.
        #
        # ``of=("self",)`` scopes the lock to core_stage: ``soccer_config``
        # is a reverse OneToOne, so ``select_related`` emits a LEFT OUTER
        # JOIN, and PostgreSQL refuses ``FOR UPDATE`` on the nullable side
        # of an outer join — a bare ``select_for_update()`` raised
        # ``NotSupportedError`` in production. (SQLite makes the lock a
        # no-op, so it only bites on PostgreSQL.) swiss.py/single_elim.py
        # instead drop soccer_config from the join and read it via the
        # accessor; RR keeps the join because it uses config inline here.
        locked_stage = (
            Stage.objects.select_for_update(of=("self",))
            .select_related("soccer_config", "league")
            .get(pk=stage.pk)
        )
        _assert_stage_type_is_rr(locked_stage)
        config = _assert_rr_config(locked_stage)
        _assert_no_existing_matches(locked_stage)

        groups = _active_entries_by_group(locked_stage)
        if not groups:
            raise FixtureGenerationError(
                f"Stage {locked_stage.name!r} has no StageEntry rows; "
                f"add participants before generating fixtures."
            )
        _assert_all_groups_non_empty(locked_stage, groups)

        pairings = _ordered_pairings(locked_stage, groups, config.rr_legs)
        matches = _create_matches(locked_stage, pairings)
        freeze_active_entries(locked_stage)
    return matches


def _assert_stage_type_is_rr(stage):
    if stage.stage_type != STAGE_TYPE_ROUND_ROBIN:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a round-robin stage (stage_type={stage.stage_type!r})."
        )


def _assert_rr_config(stage):
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    if config.rr_legs is None:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has no rr_legs value "
            f"despite stage_type=round_robin — the row bypassed clean() "
            f"(check for a stray .update() that set swiss_rounds or "
            f"se_bracket_size on this row)."
        )
    if config.rr_legs not in SUPPORTED_RR_LEGS:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has "
            f"rr_legs={config.rr_legs}, not in {sorted(SUPPORTED_RR_LEGS)}. "
            f"The Berger table generator supports single- and double-round-robin "
            f"only; larger leg counts would silently collapse to 2 legs."
        )
    return config


def _assert_no_existing_matches(stage):
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {count} match(es); refusing to re-generate."
        )


def _assert_all_groups_non_empty(stage, groups):
    for group, entries in groups.items():
        if not entries:
            raise FixtureGenerationError(
                f"Stage {stage.name!r} group {group} has no active StageEntry."
            )


_PHANTOM = object()  # sentinel — never pushed into Match rows


def _berger_pairings_for_group(entries, *, rr_legs):
    """Return ``[(round_index, home_entry, away_entry), ...]`` for one group.

    ``entries`` is the group's ordered active StageEntry list. The
    algorithm pads with a single ``_PHANTOM`` when ``len(entries)`` is
    odd — pairs touching the phantom are skipped (structural padding,
    NOT a Swiss-style bye).

    Home/away alternation: the fixed-seat pair (i == 0) flips every
    round so seat 0 does not accumulate all home slots; inner pairs
    (i > 0) orient by ``i % 2``, which keeps every team's home/away
    total within +/-1 for even n.

    Known limitation: for odd ``n`` single round-robin each team plays
    ``n-1`` (even) matches, so perfect home/away balance is
    mathematically achievable — but the current rule yields up to
    ``±2`` skew for some teams (e.g. n=3 gives one team 2H/0A).
    Tighter balancing for odd n is tracked as future work; the
    tests pin ``|H-A| <= 2`` for odd n as the documented bound.
    """
    n_real = len(entries)
    if n_real <= 1:
        return []

    # Pad to even.
    seats = list(entries)
    if n_real % 2 == 1:
        seats.append(_PHANTOM)
    n = len(seats)

    # Build rotating layout. Seat 0 fixed; rotating = seats[1:].
    fixed = seats[0]
    rotating = seats[1:]

    first_leg = []
    for round_index in range(n - 1):
        layout = [fixed, *rotating]
        # Pair up: (layout[0], layout[-1]), (layout[1], layout[-2]), ...
        for i in range(n // 2):
            a = layout[i]
            b = layout[n - 1 - i]
            if a is _PHANTOM or b is _PHANTOM:
                continue
            # Orientation rule. The fixed-seat pair (i == 0) flips on
            # every round so seat 0 does not accumulate all home slots.
            # Inner pairs orient by pair-index parity (i % 2) — NOT by
            # the textbook (round_index + i) % 2, which regresses to a
            # 5-home/0-away skew at n=6 because round_index and i are
            # correlated through the rotation cycle. The i % 2 rule
            # keeps every team within +/-1 home/away for even n.
            if i == 0:
                home, away = (a, b) if round_index % 2 == 0 else (b, a)
            else:
                home, away = (a, b) if i % 2 == 0 else (b, a)
            first_leg.append((round_index, home, away))
        # Rotate: move last element of `rotating` to the front.
        rotating = [rotating[-1], *rotating[:-1]]

    if rr_legs == 1:
        return first_leg

    # Mirror leg: append the same rounds with home/away swapped.
    rounds_in_leg = n - 1
    mirror = [(rnd + rounds_in_leg, away, home) for (rnd, home, away) in first_leg]
    return first_leg + mirror
