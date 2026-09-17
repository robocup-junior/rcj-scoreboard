"""Single-elim (seeded bracket) fixture generator.

``_bracket_plan`` is pure: it walks the bracket round by round with mirror seeding
``(i, B+1-i)``. Virtual seats (``seed > T``) skip their R1 match and propagate the
real team into the next round; later rounds carry ``"Winner of {code}"`` placeholders
and the optional bronze match ``"Runner-up of {code}"``.
"""

from __future__ import annotations

import logging
from typing import NamedTuple

from django.db import transaction

from core.models import Stage
from soccer.fixtures.common import (
    active_entries_by_seed,
    actor_context,
    assert_config,
    assert_no_existing_matches,
    assert_stage_type,
    freeze_active_entries,
)
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SINGLE_ELIM, SUPPORTED_SE_BRACKET_SIZES, Match

logger = logging.getLogger(__name__)

_ROUND_DISPLAY = {
    "F": "Final",
    "3RD": "Third place",
    "SF": "Semi-finals",
    "QF": "Quarter-finals",
}


def round_bucket(label: str) -> str:
    """Round kind of an SE match label: ``QF3 -> QF``, ``R16:3 -> R16``, ``F -> F``."""
    if label.startswith(("QF", "SF")):
        return label[:2]
    if label.startswith("R") and ":" in label:
        return label.split(":", 1)[0]
    return label


def round_display(label: str) -> str:
    """Human name of an SE match label's round, e.g. ``"R16:3" -> "Round of 16"``."""
    bucket = round_bucket(label)
    if bucket in _ROUND_DISPLAY:
        return _ROUND_DISPLAY[bucket]
    if bucket.startswith("R") and bucket[1:].isdigit():
        return f"Round of {bucket[1:]}"
    return label


def generate_single_elim(stage, *, actor=None):
    """Generate the whole bracket for ``stage`` inside one locked transaction."""
    with transaction.atomic(), actor_context(actor):
        locked_stage = (
            Stage.objects.select_for_update()
            .select_related("league", "league__tournament")
            .get(pk=stage.pk)
        )
        assert_stage_type(locked_stage, STAGE_TYPE_SINGLE_ELIM)
        config = assert_config(
            locked_stage, STAGE_TYPE_SINGLE_ELIM, supported=SUPPORTED_SE_BRACKET_SIZES
        )
        assert_no_existing_matches(locked_stage)

        # Entries are locked too: admin paths that re-point a team do not take the Stage lock.
        entries = list(active_entries_by_seed(locked_stage, for_update=True))
        bracket_size = config.se_bracket_size
        t = len(entries)
        if t == 0:
            raise FixtureGenerationError(
                "Stage has no active StageEntry rows; add participants first."
            )
        if t == 1:
            raise FixtureGenerationError(
                "Single-elim stage needs at least 2 teams; a 1-team bracket is degenerate."
            )
        if t > bracket_size:
            raise FixtureGenerationError(
                f"Stage has {t} teams but bracket size is {bracket_size}; "
                f"widen se_bracket_size or withdraw teams before generating."
            )

        code_prefix = f"{locked_stage.league.abbrev}#{locked_stage.order}:"
        has_bronze = locked_stage.league.tournament.has_third_place_match
        specs = _bracket_plan(
            t=t, bracket_size=bracket_size, has_bronze=has_bronze, code_prefix=code_prefix
        )
        matches = []
        for spec in specs:
            match = Match(
                stage=locked_stage,
                sequence=spec.sequence,
                code=f"{code_prefix}{spec.label}",
                home_team=entries[spec.home_seed - 1].team if spec.home_seed else None,
                away_team=entries[spec.away_seed - 1].team if spec.away_seed else None,
                home_placeholder=spec.home_placeholder,
                away_placeholder=spec.away_placeholder,
                status=Match.Status.SCHEDULED,
                is_bye=False,
            )
            match.save()
            matches.append(match)
        freeze_active_entries(locked_stage)

        logger.info(
            "Single-elim fixtures generated: stage=%s (pk=%s) "
            "team_count=%d bracket_size=%d match_count=%d "
            "has_third_place_match=%s bronze_emitted=%s actor=%s",
            locked_stage.name,
            locked_stage.pk,
            t,
            bracket_size,
            len(matches),
            has_bronze,
            any(spec.label == "3RD" for spec in specs),
            getattr(actor, "username", None),
        )
        return matches


def _round_labels(round_size):
    """``F`` / ``SF1..2`` / ``QF1..4`` / ``R{N}:1..N/2``."""
    count = round_size // 2
    if round_size == 2:
        return ["F"]
    prefix = {4: "SF", 8: "QF"}.get(round_size, f"R{round_size}:")
    return [f"{prefix}{i}" for i in range(1, count + 1)]


class MatchSpec(NamedTuple):
    """One planned SE match; seeds are 1-based positions in the ordered entry list."""

    sequence: int
    label: str
    home_seed: int | None
    away_seed: int | None
    home_placeholder: str
    away_placeholder: str


class _Slot(NamedTuple):
    """A bracket position: a real team seed, a feeder match label, or a virtual (empty) seat."""

    is_virtual: bool = False
    team_seed: int | None = None
    feeder_label: str | None = None


def _bracket_plan(*, t, bracket_size, has_bronze, code_prefix=""):
    """Ordered ``MatchSpec`` list for ``t`` real teams in a ``bracket_size`` bracket.

    The bronze match is emitted last iff ``has_bronze`` and both semi-finals are real rows.
    """
    if bracket_size not in SUPPORTED_SE_BRACKET_SIZES:
        raise ValueError(
            f"bracket_size must be one of {SUPPORTED_SE_BRACKET_SIZES} (got {bracket_size})."
        )
    if not (2 <= t <= bracket_size):
        raise ValueError(
            f"t must satisfy 2 <= t <= bracket_size (got t={t}, bracket_size={bracket_size})."
        )

    slots = [
        _Slot(is_virtual=True) if seat > t else _Slot(team_seed=seat)
        for seat in _bracket_seed_order(bracket_size)
    ]
    specs: list[MatchSpec] = []
    sf_codes: list[str] = []
    round_size = bracket_size
    while round_size >= 2:
        labels = iter(_round_labels(round_size))
        next_slots: list[_Slot] = []
        for i in range(round_size // 2):
            home_slot, away_slot = slots[2 * i], slots[2 * i + 1]
            if home_slot.is_virtual and away_slot.is_virtual:
                next_slots.append(_Slot(is_virtual=True))
                continue
            if home_slot.is_virtual or away_slot.is_virtual:
                # One side empty: the real side advances without a match row.
                next_slots.append(away_slot if home_slot.is_virtual else home_slot)
                continue
            label = next(labels)
            specs.append(
                MatchSpec(
                    sequence=len(specs) + 1,
                    label=label,
                    home_seed=home_slot.team_seed,
                    away_seed=away_slot.team_seed,
                    home_placeholder=_winner_placeholder(home_slot, code_prefix),
                    away_placeholder=_winner_placeholder(away_slot, code_prefix),
                )
            )
            if round_size == 4:
                sf_codes.append(f"{code_prefix}{label}")
            next_slots.append(_Slot(feeder_label=label))
        slots = next_slots
        round_size //= 2

    if has_bronze and len(sf_codes) == 2:
        specs.append(
            MatchSpec(
                sequence=len(specs) + 1,
                label="3RD",
                home_seed=None,
                away_seed=None,
                home_placeholder=f"Runner-up of {sf_codes[0]}",
                away_placeholder=f"Runner-up of {sf_codes[1]}",
            )
        )
    return specs


def _winner_placeholder(slot, code_prefix):
    if slot.feeder_label is None:
        return ""
    return f"Winner of {code_prefix}{slot.feeder_label}"


def _bracket_seed_order(n):
    """1-based seeds in bracket-walk order: consecutive pairs are the R1 match-ups.

    ``order(2) = [1, 2]``; ``order(2k)`` expands each seed ``s`` to ``(s, 2k+1-s)``, so
    seeds 1 and 2 land in opposite halves. E.g. ``n=8 -> [1, 8, 4, 5, 2, 7, 3, 6]``.
    """
    if n == 2:
        return [1, 2]
    return [x for s in _bracket_seed_order(n // 2) for x in (s, n + 1 - s)]
