"""Round-robin (Berger tables) fixture generator — spec §7.1, issue #20."""

from __future__ import annotations

import logging

from django.db.models import Case, IntegerField, Value, When

from core.models import StageEntry
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match

logger = logging.getLogger(__name__)


def generate_round_robin(stage, *, actor=None):
    """Generate round-robin fixtures for ``stage``.

    See ``docs/superpowers/specs/2026-04-20-round-robin-fixtures-design.md``.
    """
    _assert_stage_type_is_rr(stage)
    _config = _assert_rr_config(stage)
    _assert_no_existing_matches(stage)
    groups = _active_entries_by_group(stage)
    _assert_all_groups_non_empty(stage, groups)
    raise NotImplementedError  # pairing + persistence land in later tasks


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
    return config


def _assert_no_existing_matches(stage):
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {count} match(es); refusing to re-generate."
        )


def _active_entries_by_group(stage):
    """Return ``{group_key: [StageEntry, ...]}`` covering every group
    that has *any* (active or not) entry in the stage.

    Empty active lists for a declared group stay in the dict so the
    guard can fire on "group exists but has no active entries"
    (withdrawn-only groups). Ungrouped stages produce a single
    ``None`` key.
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
