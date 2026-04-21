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

from typing import NamedTuple

from django.db import transaction
from django.db.models import Case, IntegerField, Value, When

from core.models import Stage, StageEntry
from soccer.fixtures.common import actor_context, freeze_active_entries
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match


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
    specs = []
    running_sequence = 1

    # Round-1 slot descriptors (one per seat, 1..B). Each seat is
    # either ("team", seed_int) if real or ("virtual",) if seed > t.
    slot_descriptors = []
    for seat in range(1, bracket_size + 1):
        if seat > t:
            slot_descriptors.append(("virtual",))
        else:
            slot_descriptors.append(("team", seat))

    # Pair seats with mirror seeding: (1, B), (2, B-1), ... but in
    # bracket-tree order rather than seed order. Standard seeded
    # bracket: the upper half of seats is [1, B, 4, 5, ...] for B=8
    # so that pairings (1 vs B), (4 vs 5) are in the top half feeding
    # SF1, and (3 vs 6), (2 vs 7) are in the bottom half feeding SF2.
    # We build that ordering once, then the per-round loop just walks
    # consecutive pairs.
    slot_descriptors = _seat_bracket_order(slot_descriptors)

    # Track the SF codes so the bronze match can reference them.
    # Indexed by pair_idx within the size-4 round: 0 → SF1, 1 → SF2.
    sf_codes = [None, None]

    round_size = bracket_size
    while round_size >= 2:
        labels = _round_labels(round_size)
        pairs = [
            (slot_descriptors[2 * i], slot_descriptors[2 * i + 1]) for i in range(round_size // 2)
        ]

        next_slots = []
        label_cursor = 0
        for pair_idx, (home_slot, away_slot) in enumerate(pairs):
            home_virtual = home_slot[0] == "virtual"
            away_virtual = away_slot[0] == "virtual"

            if home_virtual and away_virtual:
                # No real team on either side → the downstream slot is
                # also fully virtual. This only occurs when B is far
                # larger than T (e.g. B=16, T=8 leaves some subtrees
                # empty at round 1 but they collapse upward).
                next_slots.append(("virtual",))
                continue

            if home_virtual ^ away_virtual:
                # Exactly one side virtual → no match row for this
                # round; the real side propagates into the next round.
                real_slot = away_slot if home_virtual else home_slot
                next_slots.append(real_slot)
                continue

            # Both sides real → emit a MatchSpec.
            label = labels[label_cursor]
            label_cursor += 1
            code = f"{code_prefix}{label}"

            home_seed = home_slot[1] if home_slot[0] == "team" else None
            away_seed = away_slot[1] if away_slot[0] == "team" else None
            home_placeholder = (
                f"Winner of {code_prefix}{home_slot[1]}" if home_slot[0] == "feeder" else ""
            )
            away_placeholder = (
                f"Winner of {code_prefix}{away_slot[1]}" if away_slot[0] == "feeder" else ""
            )

            specs.append(
                MatchSpec(
                    sequence=running_sequence,
                    label=label,
                    home_seed=home_seed,
                    away_seed=away_seed,
                    home_placeholder=home_placeholder,
                    away_placeholder=away_placeholder,
                )
            )
            running_sequence += 1

            # Record SF codes for bronze feeds (round_size == 4).
            if round_size == 4 and pair_idx < 2:
                sf_codes[pair_idx] = code

            # Downstream slot is a feeder referring to this label.
            next_slots.append(("feeder", label))

        slot_descriptors = next_slots
        round_size //= 2

    # Bronze: emit iff enabled AND both SFs are real match rows.
    if has_bronze and bracket_size >= 4 and all(sf_codes):
        specs.append(
            MatchSpec(
                sequence=running_sequence,
                label="3RD",
                home_seed=None,
                away_seed=None,
                home_placeholder=f"Runner-up of {sf_codes[0]}",
                away_placeholder=f"Runner-up of {sf_codes[1]}",
            )
        )

    return specs


def _seat_bracket_order(seats):
    """Reorder a seed-indexed seat list into bracket-tree order.

    Standard seeded bracket: for B=8, pairings are laid out as
    ``[(1,8), (4,5), (3,6), (2,7)]`` — upper half (first two pairs)
    feeds SF1; lower half feeds SF2. Recursively: the bracket of
    size N is [top-half bracket of N/2, bottom-half bracket of N/2]
    where each half's seats come from a classic "shuffle" based on
    the seed ranks.

    Input ``seats`` is indexed by seed (0-based list, seed 1 at
    index 0). Output is the same items in bracket-walk order, so
    consecutive pairs in the list are the R1 pairings.
    """
    n = len(seats)
    # Build the order of SEED NUMBERS in bracket-walk order, then
    # translate back to items.
    seed_order = _bracket_seed_order(n)
    return [seats[s - 1] for s in seed_order]


def _bracket_seed_order(n):
    """Return the list of 1-based seeds in standard-bracket walk order.

    E.g. n=2 → [1, 2]; n=4 → [1, 4, 2, 3]; n=8 → [1, 8, 4, 5, 3, 6, 2, 7].

    Recursive construction: order(2) = [1, 2]; order(2k) interleaves
    ``order(k)`` with its mirror ``(2k+1 - s for s in order(k))`` so
    the top seed faces the bottom seed in R1 and the brackets balance.
    """
    if n == 2:
        return [1, 2]
    half = _bracket_seed_order(n // 2)
    out = []
    for s in half:
        out.append(s)
        out.append(n + 1 - s)
    return out
