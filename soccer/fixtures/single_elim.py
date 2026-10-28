"""Single-elim (seeded bracket) fixture generator."""

import logging
from typing import NamedTuple

from django.db import transaction

from core.archive import TournamentArchived, lock_tournament
from soccer.fixtures.common import (
    active_entries_by_seed,
    actor_context,
    assert_no_existing_matches,
    freeze_active_entries,
    lock_stage,
)
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SINGLE_ELIM, SUPPORTED_SE_BRACKET_SIZES, Match

logger = logging.getLogger(__name__)

# Placeholder prefixes; ``resolve`` matches dependents on these.
WINNER_PREFIX = "Winner of "
RUNNERUP_PREFIX = "Runner-up of "


def round_bucket(label: str) -> str:
    """Round kind of an SE match label: ``QF3 -> QF``, ``R16:3 -> R16``, ``F -> F``."""
    if label.startswith(("QF", "SF")):
        return label[:2]
    if label.startswith("R") and ":" in label:
        return label.split(":", 1)[0]
    return label


def generate_single_elim(stage, *, actor=None):
    """Generate the whole bracket for ``stage`` inside one locked transaction."""
    with transaction.atomic(), actor_context(actor):
        # Like the other writers that lock the tournament, take that lock first and
        # re-check the archive on the locked row: one that landed after the view's check
        # refuses.
        try:
            lock_tournament(stage.league.tournament_id)
        except TournamentArchived as exc:
            raise FixtureGenerationError(str(exc)) from exc
        stage, config = lock_stage(
            stage,
            STAGE_TYPE_SINGLE_ELIM,
            supported=SUPPORTED_SE_BRACKET_SIZES,
            lock_parents=("league",),
        )
        assert_no_existing_matches(stage)
        # Entries are locked too: admin paths that re-point a team do not take the Stage lock.
        entries = list(active_entries_by_seed(stage, for_update=True))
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

        code_prefix = f"{stage.league.abbrev}#{stage.order}:"
        has_bronze = stage.league.tournament.has_third_place_match
        specs = _bracket_plan(
            t=t, bracket_size=bracket_size, has_bronze=has_bronze, code_prefix=code_prefix
        )
        matches = [
            Match.objects.create(
                stage=stage,
                sequence=spec.sequence,
                code=f"{code_prefix}{spec.label}",
                home_team=entries[spec.home_seed - 1].team if spec.home_seed else None,
                away_team=entries[spec.away_seed - 1].team if spec.away_seed else None,
                home_placeholder=spec.home_placeholder,
                away_placeholder=spec.away_placeholder,
            )
            for spec in specs
        ]
        freeze_active_entries(stage)
        logger.info(
            "Single-elim fixtures generated: stage=%s (pk=%s) team_count=%d bracket_size=%d "
            "match_count=%d has_third_place_match=%s bronze_emitted=%s actor=%s",
            stage.name,
            stage.pk,
            t,
            bracket_size,
            len(matches),
            has_bronze,
            specs[-1].label == "3RD",
            getattr(actor, "username", None),
        )
        return matches


def _round_labels(round_size):
    """``F`` / ``SF1..2`` / ``QF1..4`` / ``R{N}:1..N/2``."""
    if round_size == 2:
        return ["F"]
    prefix = {4: "SF", 8: "QF"}.get(round_size, f"R{round_size}:")
    return [f"{prefix}{i}" for i in range(1, round_size // 2 + 1)]


class MatchSpec(NamedTuple):
    """One planned SE match; seeds are 1-based positions in the ordered entry list."""

    sequence: int
    label: str
    home_seed: int | None
    away_seed: int | None
    home_placeholder: str
    away_placeholder: str


def _bracket_plan(*, t, bracket_size, has_bronze, code_prefix=""):
    """Ordered ``MatchSpec`` list for ``t`` real teams in a ``bracket_size`` bracket.

    Walks the bracket round by round. A slot is ``None`` (virtual seat, seed > t), an
    int (team seed) or a str (feeder match label). A pairing with a virtual side emits
    no row; the real side advances. The bronze match is emitted last iff ``has_bronze``
    and both semi-finals are real rows.
    """
    if bracket_size not in SUPPORTED_SE_BRACKET_SIZES:
        raise ValueError(
            f"bracket_size must be one of {SUPPORTED_SE_BRACKET_SIZES} (got {bracket_size})."
        )
    if not (2 <= t <= bracket_size):
        raise ValueError(
            f"t must satisfy 2 <= t <= bracket_size (got t={t}, bracket_size={bracket_size})."
        )

    slots = [None if seat > t else seat for seat in _bracket_seed_order(bracket_size)]
    specs: list[MatchSpec] = []
    sf_codes: list[str] = []
    while len(slots) >= 2:
        labels = iter(_round_labels(len(slots)))
        next_slots = []
        for home, away in zip(slots[::2], slots[1::2], strict=True):
            if home is None or away is None:
                next_slots.append(away if home is None else home)
                continue
            label = next(labels)
            home_seed, home_placeholder = _side(home, code_prefix)
            away_seed, away_placeholder = _side(away, code_prefix)
            specs.append(
                MatchSpec(
                    len(specs) + 1, label, home_seed, away_seed, home_placeholder, away_placeholder
                )
            )
            if len(slots) == 4:
                sf_codes.append(f"{code_prefix}{label}")
            next_slots.append(label)
        slots = next_slots

    if has_bronze and len(sf_codes) == 2:
        specs.append(
            MatchSpec(
                len(specs) + 1,
                "3RD",
                None,
                None,
                f"{RUNNERUP_PREFIX}{sf_codes[0]}",
                f"{RUNNERUP_PREFIX}{sf_codes[1]}",
            )
        )
    return specs


def _side(slot, code_prefix):
    """``(seed, placeholder)`` for a real slot."""
    if isinstance(slot, str):
        return None, f"{WINNER_PREFIX}{code_prefix}{slot}"
    return slot, ""


def _bracket_seed_order(n):
    """1-based seeds in bracket-walk order: consecutive pairs are the R1 match-ups.

    ``order(2) = [1, 2]``; ``order(2k)`` expands each seed ``s`` to ``(s, 2k+1-s)``, so
    seeds 1 and 2 land in opposite halves. E.g. ``n=8 -> [1, 8, 4, 5, 2, 7, 3, 6]``.
    """
    if n == 2:
        return [1, 2]
    return [x for s in _bracket_seed_order(n // 2) for x in (s, n + 1 - s)]
