"""Round-robin (Berger tables) fixture generator — spec §7.1, issue #20."""

from __future__ import annotations

import logging

from django.db import transaction

from soccer.fixtures.common import (
    active_entries_by_group,
    actor_context,
    freeze_active_entries,
    group_sort_key,
)
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match

logger = logging.getLogger(__name__)


def generate_round_robin(stage, *, actor=None):
    """Generate round-robin fixtures for ``stage``.

    See ``docs/superpowers/specs/2026-04-20-round-robin-fixtures-design.md``.
    """
    _assert_stage_type_is_rr(stage)
    config = _assert_rr_config(stage)
    groups = active_entries_by_group(stage)
    if not groups:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} has no StageEntry rows; "
            f"add participants before generating fixtures."
        )
    _assert_all_groups_non_empty(stage, groups)

    with transaction.atomic(), actor_context(actor):
        # Lock the Stage row so two concurrent generations serialize
        # here instead of racing to insert the same (stage, sequence)
        # pair and crashing on the unique constraint.
        type(stage).objects.select_for_update().get(pk=stage.pk)
        _assert_no_existing_matches(stage)
        matches = _build_and_save_matches_inside_tx(stage, config, groups)
        freeze_active_entries(stage)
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
    if config.rr_legs not in (1, 2):
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has rr_legs="
            f"{config.rr_legs!r}; only 1 or 2 are supported."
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


def _build_and_save_matches_inside_tx(stage, config, groups):
    """Return the list of freshly-saved Match rows, in sequence order.

    Called inside an outer ``transaction.atomic()`` — NEVER starts its
    own atomic block (that would change rollback semantics if the
    caller's block escalates a failure outside this helper).

    Per-group pairings from ``_berger_pairings_for_group`` are bucketed
    by round, then the outer loop interleaves groups round-first so
    that ``Match.sequence`` is a single stage-wide counter with the
    shape scheduling (#26) consumes.
    """
    rr_legs = config.rr_legs
    created: list[Match] = []
    per_group_rounds: dict = {}
    for group_key, entries in groups.items():
        if len(entries) == 1:
            logger.warning(
                "Stage group %s has only 1 active entry; no matches generated.",
                group_key,
            )
            per_group_rounds[group_key] = {}
            continue
        pairings = _berger_pairings_for_group(entries, rr_legs=rr_legs)
        rounds: dict = {}
        for rnd, home, away in pairings:
            rounds.setdefault(rnd, []).append((home, away))
        per_group_rounds[group_key] = rounds

    max_rounds = max(
        (max(rounds.keys(), default=-1) + 1 for rounds in per_group_rounds.values()),
        default=0,
    )
    # ``None`` sorts first; numeric groups after it. Matches the
    # interleaving example in spec §7.
    sorted_group_keys = sorted(
        per_group_rounds,
        key=group_sort_key,
    )

    sequence = 0
    for rnd in range(max_rounds):
        for group_key in sorted_group_keys:
            for home_entry, away_entry in per_group_rounds[group_key].get(rnd, []):
                sequence += 1
                match = Match(
                    stage=stage,
                    group=group_key,
                    sequence=sequence,
                    home_team=home_entry.team,
                    away_team=away_entry.team,
                    status=Match.Status.SCHEDULED,
                    is_bye=False,
                )
                match.save()
                created.append(match)
    return created
