"""Round-robin (Berger tables) fixture generator."""

import logging

from django.db import transaction
from django.utils.translation import gettext as _

from soccer.fixtures.common import (
    FixtureGenerationError,
    actor_context,
    assert_no_existing_matches,
    group_sort_key,
    lock_stage,
)
from soccer.fixtures.edits import commit_review, review
from soccer.fixtures.proposal import (
    FixtureProposal,
    ProposedMatch,
    Seat,
    load_roster,
    match_code,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN

logger = logging.getLogger(__name__)


def plan_round_robin(stage, config, roster=None) -> FixtureProposal:
    """The round-robin ``stage`` would generate, without writing anything.

    One seat per (group, position by seed); ``roster`` defaults to the active entries.
    """
    if roster is None:
        roster = load_roster(stage)
    declared = set(stage.entries.values_list("group", flat=True)) | {r.group for r in roster}
    groups = {group: [] for group in sorted(declared, key=group_sort_key)}
    for row in sorted(roster, key=lambda r: (r.seed is None, r.seed or 0, r.entry_id or 10**12)):
        groups[row.group].append(row)
    if not groups:
        raise FixtureGenerationError(
            _(
                "Stage %(stage)s has no StageEntry rows; "
                "add participants before generating fixtures."
            )
            % {"stage": repr(stage.name)}
        )
    for group, rows in groups.items():
        if not rows:
            raise FixtureGenerationError(
                _("Stage %(stage)s group %(group)s has no active StageEntry.")
                % {"stage": repr(stage.name), "group": group}
            )
    if all(len(rows) < 2 for rows in groups.values()):
        raise FixtureGenerationError(
            _(
                "Stage %(stage)s: round-robin needs at least 2 active teams "
                "in one group; no matches would be generated."
            )
            % {"stage": repr(stage.name)}
        )
    seats = {
        group: [
            Seat(
                key=f"{'x' if group is None else group}:{pos}",
                team=r.team,
                group=group,
                seed=pos + 1,
            )
            for pos, r in enumerate(rows)
        ]
        for group, rows in groups.items()
    }
    abbrev, order = stage.league.abbrev, stage.order
    matches = [
        ProposedMatch(
            sequence=sequence,
            code=match_code(abbrev, order, sequence),
            section=_("Round %(number)s") % {"number": rnd + 1},
            group=group,
            home_seat=home.key,
            away_seat=away.key,
        )
        for sequence, (group, rnd, home, away) in enumerate(
            _ordered_pairings(stage, seats, config.rr_legs), start=1
        )
    ]
    return FixtureProposal(
        stage=stage,
        kind=STAGE_TYPE_ROUND_ROBIN,
        seats=[seat for group_seats in seats.values() for seat in group_seats],
        matches=matches,
        roster=list(roster),
    )


def generate_round_robin(stage, *, actor=None, fingerprint=None, edits=None, confirmed_kinds=None):
    """Generate every round-robin match for ``stage`` inside one locked transaction."""
    with transaction.atomic(), actor_context(actor):
        stage, config = lock_stage(stage, STAGE_TYPE_ROUND_ROBIN)
        assert_no_existing_matches(stage)
        result = review(stage, config, plan_round_robin, load_roster(stage, for_update=True), edits)
        matches = commit_review(stage, result, edits, fingerprint, confirmed_kinds)
    return matches


def _ordered_pairings(stage, groups, rr_legs):
    """``[(group, round, home, away)]`` round-first across groups, ``None`` group first."""
    keyed = []
    for group, seats in groups.items():
        if len(seats) == 1:
            logger.warning(
                "Stage %s group %s has only 1 active entry; no matches generated.", stage, group
            )
            continue
        for ordinal, (rnd, home, away) in enumerate(
            _berger_pairings_for_group(seats, rr_legs=rr_legs)
        ):
            keyed.append(((rnd, group_sort_key(group), ordinal), (group, rnd, home, away)))
    keyed.sort(key=lambda item: item[0])
    return [pairing for _order, pairing in keyed]


_PHANTOM = object()  # padding seat for odd group sizes; never becomes a Match


def _berger_pairings_for_group(entries, *, rr_legs):
    """``[(round_index, home, away), ...]`` for one group.

    Seat 0 is fixed and its pair flips home/away every round; inner pairs orient by
    ``i % 2``, which keeps every team within +/-1 home/away for even n. Odd n puts the
    phantom in seat 0, so the bye rotates and every team alternates home/away exactly
    within each leg. Every later leg repeats the first one's rounds, mirrored in legs
    2, 4, ...: two legs are a mirrored double round robin, three a triple.
    """
    if len(entries) <= 1:
        return []
    seats = list(entries)
    if len(seats) % 2:
        # Swap the top seed into the phantom's rotating seat: round 0 is unchanged.
        seats = [_PHANTOM, *seats[1:], seats[0]]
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
            first_leg.append((round_index, b, a) if flip else (round_index, a, b))
        rotating = [rotating[-1], *rotating[:-1]]

    return [
        (rnd + leg * (n - 1), *((away, home) if leg % 2 else (home, away)))
        for leg in range(rr_legs)
        for rnd, home, away in first_leg
    ]
