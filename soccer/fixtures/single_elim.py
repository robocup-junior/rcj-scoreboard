"""Single-elim (seeded bracket) fixture generator — spec §7.3, issue #23.

Brains lives in ``_bracket_plan`` — a pure function that walks the
bracket round by round, upper half first, tracking per-slot
descriptors (``team`` / ``feeder`` / ``virtual``). R1 pairings follow
mirror seeding ``(i, B+1-i)``; virtual seats (``seed > T``) skip their
R1 match and propagate the real team directly into the next-round
slot. Later rounds carry ``"Winner of {code}"`` placeholders; the
optional bronze match carries ``"Runner-up of {code}"``.

See ``docs/superpowers/specs/2026-04-21-single-elim-fixture-generator-design.md``.
"""

from __future__ import annotations

import logging
from typing import NamedTuple

from django.db import transaction
from django.db.models import Case, IntegerField, Value, When

from core.models import Stage, StageEntry
from soccer.fixtures.common import actor_context, freeze_active_entries
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SINGLE_ELIM, SUPPORTED_SE_BRACKET_SIZES, Match

logger = logging.getLogger(__name__)


def generate_single_elim(stage, *, actor=None):
    """Generate single-elim fixtures for ``stage``.

    See the design doc for the full flow. Runs inside a single
    ``transaction.atomic()`` block with ``SELECT FOR UPDATE`` on the
    Stage row — concurrent generators serialise here (real guarantee
    on PostgreSQL; documented no-op on SQLite).
    """
    with transaction.atomic(), actor_context(actor):
        locked_stage = (
            Stage.objects.select_for_update()
            .select_related("league", "league__tournament")
            .get(pk=stage.pk)
        )
        _assert_stage_type_is_se(locked_stage)
        config = _assert_se_config(locked_stage)
        _assert_no_existing_matches(locked_stage)

        entries = _active_entries_ordered(locked_stage)
        bracket_size = config.se_bracket_size
        _assert_team_count_in_range(len(entries), bracket_size)

        code_prefix = f"{locked_stage.league.abbrev}#{locked_stage.order}:"
        has_bronze = locked_stage.league.tournament.has_third_place_match

        specs = _bracket_plan(
            t=len(entries),
            bracket_size=bracket_size,
            has_bronze=has_bronze,
            code_prefix=code_prefix,
        )
        matches = _create_matches(locked_stage, entries, specs, code_prefix=code_prefix)
        freeze_active_entries(locked_stage)

        bronze_emitted = any(spec.label == "3RD" for spec in specs)
        logger.info(
            "Single-elim fixtures generated: stage=%s (pk=%s) "
            "team_count=%d bracket_size=%d match_count=%d "
            "has_third_place_match=%s bronze_emitted=%s actor=%s",
            locked_stage.name,
            locked_stage.pk,
            len(entries),
            bracket_size,
            len(matches),
            has_bronze,
            bronze_emitted,
            getattr(actor, "username", None),
        )
        return matches


def _create_matches(stage, entries, specs, *, code_prefix):
    """Persist one Match row per MatchSpec, in ``spec.sequence`` order.

    Uses ``Match.save()`` (not ``bulk_create``) so the state-machine,
    validation, and code-normalisation hooks run. ``code`` is set
    explicitly; the existing ``_normalize_code`` skips auto-generation
    when code is already populated.
    """
    created = []
    for spec in specs:
        home_team = entries[spec.home_seed - 1].team if spec.home_seed else None
        away_team = entries[spec.away_seed - 1].team if spec.away_seed else None
        match = Match(
            stage=stage,
            sequence=spec.sequence,
            code=f"{code_prefix}{spec.label}",
            home_team=home_team,
            away_team=away_team,
            home_placeholder=spec.home_placeholder,
            away_placeholder=spec.away_placeholder,
            status=Match.Status.SCHEDULED,
            is_bye=False,
        )
        match.save()
        created.append(match)
    return created


def _assert_stage_type_is_se(stage):
    if stage.stage_type != STAGE_TYPE_SINGLE_ELIM:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a single-elim stage (stage_type={stage.stage_type!r})."
        )


def _assert_se_config(stage):
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    if config.se_bracket_size is None:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has no se_bracket_size value "
            f"despite stage_type=single_elim — the row bypassed clean() "
            f"(check for a stray .update() that set rr_legs or swiss_rounds)."
        )
    if config.se_bracket_size not in SUPPORTED_SE_BRACKET_SIZES:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has "
            f"se_bracket_size={config.se_bracket_size}, not in "
            f"{sorted(SUPPORTED_SE_BRACKET_SIZES)}. "
            f"`_bracket_plan` requires a power-of-2 size in the supported "
            f"range; larger or non-power-of-2 values would raise ValueError "
            f"downstream and become a host-facing 500."
        )
    return config


def _assert_no_existing_matches(stage):
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {count} match(es); refusing to re-generate."
        )


def _assert_team_count_in_range(t, bracket_size):
    if t == 0:
        raise FixtureGenerationError("Stage has no active StageEntry rows; add participants first.")
    if t == 1:
        raise FixtureGenerationError(
            "Single-elim stage needs at least 2 teams; a 1-team bracket is degenerate."
        )
    if t > bracket_size:
        raise FixtureGenerationError(
            f"Stage has {t} teams but bracket size is {bracket_size}; "
            f"widen se_bracket_size or withdraw teams before generating."
        )


def _round_labels(round_size):
    """Return the ``label`` string for each match in a round of
    ``round_size`` teams.

    Naming convention (spec §2.1):
      - round_size=2  → ["F"]                 (final)
      - round_size=4  → ["SF1", "SF2"]        (semi-finals)
      - round_size=8  → ["QF1".."QF4"]        (quarter-finals)
      - round_size>=16 → ["R{N}:1".."R{N}:{N/2}"] (sized)
    """
    count = round_size // 2
    if round_size == 2:
        return ["F"]
    if round_size == 4:
        return [f"SF{i}" for i in range(1, count + 1)]
    if round_size == 8:
        return [f"QF{i}" for i in range(1, count + 1)]
    return [f"R{round_size}:{i}" for i in range(1, count + 1)]


def _active_entries_ordered(stage):
    """Return active StageEntry rows ordered 1..T by (seed IS NULL, seed, id).

    Locks the rows with ``SELECT FOR UPDATE``: without it, an admin path
    that re-points ``StageEntry.team``, flips ``.status`` to ``withdrawn``,
    or changes ``.seed`` between the read here and the Match writes in
    ``_create_matches`` could leave a fixture referencing a now-stale
    participant. The Stage-level lock in ``generate_single_elim`` is
    not enough — admin/import paths do not take the Stage row. Matches
    the Swiss pattern (see ``soccer/fixtures/swiss.py`` round-3 fix).
    ``select_related("team")`` is included because ``_create_matches``
    immediately dereferences ``entry.team``.

    Mirrors round-robin's ordering so manual seed ties fall back
    deterministically to id.
    """
    return list(
        stage.entries.select_for_update()
        .select_related("team")
        .filter(status=StageEntry.Status.ACTIVE)
        .annotate(
            _seed_null=Case(
                When(seed__isnull=True, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by("_seed_null", "seed", "id")
    )


class MatchSpec(NamedTuple):
    """Pre-persistence description of one SE match.

    Seed indices are 1-based and refer to positions in the ordered
    active-entry list (not ``StageEntry.seed`` values themselves — the
    caller maps 1..T → StageEntry via that ordered list).

    ``home_seed`` / ``away_seed`` is ``None`` when the slot is filled
    by a placeholder string instead of a concrete team. Exactly one
    of ``{seed, placeholder}`` is populated per side.
    """

    sequence: int
    label: str
    home_seed: int | None
    away_seed: int | None
    home_placeholder: str
    away_placeholder: str


class _Slot(NamedTuple):
    """Per-position bracket slot descriptor used while building the plan.

    Exactly one of the state fields is populated per instance. Always
    construct via ``_Slot.team(seed)``, ``_Slot.feeder(label)``, or
    ``_Slot.virtual()`` — the raw ``_Slot(...)`` constructor is legal
    Python but skips the invariant check and should not be used by
    callers.

    - ``team_seed`` (int): a concrete team (1-based seed index).
    - ``feeder_label`` (str): a downstream placeholder pointing at a
      previously-emitted match's label (e.g. ``"QF1"``); the outer
      ``code_prefix`` produces the final ``"Winner of LW#2:QF1"``
      string.
    - ``is_virtual`` True: the seat is beyond ``T``; pair collapses.
    """

    is_virtual: bool = False
    team_seed: int | None = None
    feeder_label: str | None = None

    @classmethod
    def team(cls, seed):
        return cls(is_virtual=False, team_seed=seed, feeder_label=None)

    @classmethod
    def feeder(cls, label):
        return cls(is_virtual=False, team_seed=None, feeder_label=label)

    @classmethod
    def virtual(cls):
        return cls(is_virtual=True, team_seed=None, feeder_label=None)


def _bracket_plan(*, t, bracket_size, has_bronze, code_prefix=""):
    """Return an ordered list of :class:`MatchSpec` for the bracket.

    ``t``: number of real teams (``1 <= t <= bracket_size``).
    ``bracket_size``: power of 2, >= 2.
    ``has_bronze``: include a third-place match when the two SFs are
        both real match rows.
    ``code_prefix``: string prepended to each label to form the feeder
        code inside placeholder strings. Tests pass ``""`` (checking
        only suffixes); the DB-facing caller passes e.g. ``"LW#2:"``
        so placeholders read ``"Winner of LW#2:QF1"``.

    The algorithm walks the bracket round by round, upper half first.
    Round-1 pairings use mirror seeding ``(i, B+1-i)``. A pairing with
    a virtual seat (seed > t) skips creating the R1 match; the real
    team propagates into the R2 slot it would have fed. Later rounds
    use ``Winner of {feeder_code}`` placeholders unless the feed was a
    bye (real team pre-filled).

    The bronze match is emitted last iff ``has_bronze`` AND both SF
    slots are real match rows (bye-propagated SFs count as real).
    """
    _validate_bracket_plan_inputs(t=t, bracket_size=bracket_size)

    specs: list[MatchSpec] = []
    running_sequence = 1

    # Round-1 slot descriptors (one per seat, 1..B). Seeds > T are
    # virtual; the pair-collapse rule below handles them.
    seat_slots = [
        _Slot.virtual() if seat > t else _Slot.team(seat) for seat in range(1, bracket_size + 1)
    ]
    # Reorder seats into bracket-walk order so consecutive pairs are
    # the R1 pairings (upper half first, feeding SF1).
    slots = _seat_bracket_order(seat_slots)

    # Codes emitted at round_size == 4 (the semi-finals). Bronze only
    # fires when BOTH SFs produced real match rows.
    sf_codes_emitted: list[str] = []

    round_size = bracket_size
    while round_size >= 2:
        labels = _round_labels(round_size)
        pairs = [(slots[2 * i], slots[2 * i + 1]) for i in range(round_size // 2)]

        next_slots: list[_Slot] = []
        label_cursor = 0
        for home_slot, away_slot in pairs:
            if home_slot.is_virtual and away_slot.is_virtual:
                # Both sides virtual — the downstream slot is also
                # fully virtual. Only happens deep in oversized
                # brackets (e.g. B=16 with T=8: some R1 pairs collapse
                # upward all the way to an SF bye-pair).
                next_slots.append(_Slot.virtual())
                continue

            if home_slot.is_virtual ^ away_slot.is_virtual:
                # One side virtual → no match row this round; the real
                # side propagates into the next round unchanged.
                real = away_slot if home_slot.is_virtual else home_slot
                next_slots.append(real)
                continue

            # Both sides real → emit a MatchSpec.
            label = labels[label_cursor]
            label_cursor += 1
            code = f"{code_prefix}{label}"

            specs.append(
                MatchSpec(
                    sequence=running_sequence,
                    label=label,
                    home_seed=home_slot.team_seed,
                    away_seed=away_slot.team_seed,
                    home_placeholder=_winner_placeholder(home_slot, code_prefix),
                    away_placeholder=_winner_placeholder(away_slot, code_prefix),
                )
            )
            running_sequence += 1

            # Record SF codes for bronze feeds (round_size == 4).
            if round_size == 4:
                sf_codes_emitted.append(code)

            # Downstream slot is a feeder pointing at this match.
            next_slots.append(_Slot.feeder(label))

        slots = next_slots
        round_size //= 2

    # Bronze: emit iff enabled AND both SFs are real match rows. We
    # check ``len == 2`` directly rather than probing a fixed-length
    # sidechannel — clear semantic contract, fewer surprises if label
    # compaction changes in the future.
    if has_bronze and len(sf_codes_emitted) == 2:
        specs.append(
            MatchSpec(
                sequence=running_sequence,
                label="3RD",
                home_seed=None,
                away_seed=None,
                home_placeholder=f"Runner-up of {sf_codes_emitted[0]}",
                away_placeholder=f"Runner-up of {sf_codes_emitted[1]}",
            )
        )

    return specs


def _validate_bracket_plan_inputs(*, t, bracket_size):
    """Fail-closed invariants for the pure planner.

    ``generate_single_elim`` enforces these via ``FixtureGenerationError``
    before calling in; duplicating as a ``ValueError`` at this layer
    protects future callers (tests, #25 auto-seed preview) from
    infinite recursion in ``_bracket_seed_order`` on malformed input
    and from the memory blow-up of a mathematically-valid but
    product-unsupported bracket size (e.g. ``2**20``).
    """
    if bracket_size not in SUPPORTED_SE_BRACKET_SIZES:
        raise ValueError(
            f"bracket_size must be one of {SUPPORTED_SE_BRACKET_SIZES} (got {bracket_size})."
        )
    if not (2 <= t <= bracket_size):
        raise ValueError(
            f"t must satisfy 2 <= t <= bracket_size (got t={t}, bracket_size={bracket_size})."
        )


def _winner_placeholder(slot, code_prefix):
    """Build the ``"Winner of {code}"`` string for a feeder slot; empty
    string otherwise (team or virtual slots don't carry placeholders)."""
    if slot.feeder_label is None:
        return ""
    return f"Winner of {code_prefix}{slot.feeder_label}"


def _seat_bracket_order(seats):
    """Reorder a seed-indexed seat list into bracket-walk order.

    For B=8 the walk is ``[1, 8, 4, 5, 2, 7, 3, 6]``, so consecutive
    pairs are the R1 pairings ``(1,8), (4,5), (2,7), (3,6)``. The first
    ``N/2`` entries are the upper half of the bracket (feed SF1); the
    remainder feed SF2. The recursive rule producing this is in
    ``_bracket_seed_order``.

    Input ``seats`` is indexed by seed (0-based list, seed 1 at
    index 0). Output is the same items in bracket-walk order.
    """
    n = len(seats)
    # Build the order of SEED NUMBERS in bracket-walk order, then
    # translate back to items.
    seed_order = _bracket_seed_order(n)
    return [seats[s - 1] for s in seed_order]


def _bracket_seed_order(n):
    """Return the list of 1-based seeds in bracket-walk order.

    "Walk order" means: consecutive pairs are the R1 match-ups, and the
    first ``n/2`` entries belong to the upper half of the bracket (feeds
    SF1). This is a layout convention, NOT the visual top-to-bottom
    display order.

    E.g. n=2 → [1, 2]; n=4 → [1, 4, 2, 3]; n=8 → [1, 8, 4, 5, 2, 7, 3, 6].

    Recursive construction: order(2) = [1, 2]; order(2k) takes each
    seed ``s`` in ``order(k)`` and emits the pair ``(s, 2k+1-s)``. The
    ``(1, 2k)`` pair comes first, putting seeds 1 and 2 in opposite
    halves so they only meet in the final.
    """
    if n == 2:
        return [1, 2]
    half = _bracket_seed_order(n // 2)
    out = []
    for s in half:
        out.append(s)
        out.append(n + 1 - s)
    return out
