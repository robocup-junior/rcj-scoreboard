"""Round-robin (Berger tables) fixture generator."""

from __future__ import annotations

import logging
from typing import NamedTuple

from django.db import transaction

from core.models import Stage, StageEntry
from soccer.fixtures.common import (
    active_entries_by_seed,
    actor_context,
    assert_config,
    assert_no_existing_matches,
    assert_stage_type,
    freeze_active_entries,
    group_sort_key,
)
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_ROUND_ROBIN, SUPPORTED_RR_LEGS, Match

logger = logging.getLogger(__name__)


class _Pairing(NamedTuple):
    round_index: int
    group: int | None
    ordinal: int
    home: StageEntry
    away: StageEntry


def generate_round_robin(stage, *, actor=None):
    """Generate every round-robin match for ``stage`` inside one locked transaction."""
    with transaction.atomic(), actor_context(actor):
        # ``of=("self",)``: soccer_config is a nullable outer join and PostgreSQL refuses
        # FOR UPDATE on it. Host roster-edit views take the same Stage lock.
        locked_stage = (
            Stage.objects.select_for_update(of=("self",))
            .select_related("soccer_config", "league")
            .get(pk=stage.pk)
        )
        assert_stage_type(locked_stage, STAGE_TYPE_ROUND_ROBIN)
        config = assert_config(locked_stage, STAGE_TYPE_ROUND_ROBIN, supported=SUPPORTED_RR_LEGS)
        assert_no_existing_matches(locked_stage)

        groups = _active_entries_by_group(locked_stage)
        if not groups:
            raise FixtureGenerationError(
                f"Stage {locked_stage.name!r} has no StageEntry rows; "
                f"add participants before generating fixtures."
            )
        for group, entries in groups.items():
            if not entries:
                raise FixtureGenerationError(
                    f"Stage {locked_stage.name!r} group {group} has no active StageEntry."
                )

        pairings = _ordered_pairings(locked_stage, groups, config.rr_legs)
        matches = []
        for sequence, p in enumerate(pairings, start=1):
            match = Match(
                stage=locked_stage,
                group=p.group,
                sequence=sequence,
                home_team=p.home.team,
                away_team=p.away.team,
                status=Match.Status.SCHEDULED,
                is_bye=False,
            )
            match.save()
            matches.append(match)
        freeze_active_entries(locked_stage)
    return matches


def _active_entries_by_group(stage):
    """``{group: [active entries by seed]}`` for every group that has any entry at all."""
    declared = stage.entries.values_list("group", flat=True).distinct().order_by("group")
    buckets: dict = {g: [] for g in declared}
    for entry in active_entries_by_seed(stage, group_first=True):
        buckets[entry.group].append(entry)
    return buckets


def _ordered_pairings(stage, groups, rr_legs):
    """Flatten per-group Berger pairings, round-first with ``None`` group ahead of numbered ones."""
    pairings: list[_Pairing] = []
    for group_key, entries in groups.items():
        if len(entries) == 1:
            logger.warning(
                "Stage %s group %s has only 1 active entry; no matches generated.",
                stage,
                group_key,
            )
            continue
        for ordinal, (rnd, home, away) in enumerate(
            _berger_pairings_for_group(entries, rr_legs=rr_legs)
        ):
            pairings.append(_Pairing(rnd, group_key, ordinal, home, away))
    pairings.sort(key=lambda p: (p.round_index, group_sort_key(p.group), p.ordinal))
    return pairings


_PHANTOM = object()  # padding seat for odd group sizes; never becomes a Match


def _berger_pairings_for_group(entries, *, rr_legs):
    """``[(round_index, home, away), ...]`` for one group.

    Seat 0 is fixed and its pair flips home/away every round; inner pairs orient by
    ``i % 2``, which keeps every team within +/-1 home/away for even n (odd n: +/-2).
    """
    if len(entries) <= 1:
        return []
    seats = list(entries)
    if len(seats) % 2:
        seats.append(_PHANTOM)
    n = len(seats)
    fixed, rotating = seats[0], seats[1:]

    first_leg = []
    for round_index in range(n - 1):
        layout = [fixed, *rotating]
        for i in range(n // 2):
            a, b = layout[i], layout[n - 1 - i]
            if a is _PHANTOM or b is _PHANTOM:
                continue
            flip = round_index % 2 if i == 0 else i % 2
            home, away = (b, a) if flip else (a, b)
            first_leg.append((round_index, home, away))
        rotating = [rotating[-1], *rotating[:-1]]

    if rr_legs == 1:
        return first_leg
    mirror = [(rnd + n - 1, away, home) for (rnd, home, away) in first_leg]
    return first_leg + mirror
