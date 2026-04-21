# Single Elim Fixture Generator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement `soccer.fixtures.single_elim.generate_single_elim(stage, *, actor=None)` — a single-elimination bracket fixture generator that persists Match rows with round-aware codes (`QF1`, `SF1`, `F`, `3RD`, `R16:3`, …) and placeholder strings (`"Winner of …"`, `"Runner-up of …"`) for later rounds. Unblocks issue #24.

**Architecture:** Mirror the existing `round_robin.py` / `swiss.py` module shape. The brains of the generator is a pure function `_bracket_plan(T, B, has_bronze) → list[MatchSpec]`, unit-tested without the DB. Persistence (`_create_matches`) writes Match rows with `Match.code` set explicitly so the existing `_normalize_code()` skips auto-generation. Everything runs inside a `transaction.atomic()` block that locks the `Stage` row with `select_for_update()`.

**Tech Stack:** Django 5.x ORM, pytest + pytest-django, factory-boy, `auditlog.context.set_actor`. Python 3.14.

**Spec reference:** `docs/superpowers/specs/2026-04-21-single-elim-fixture-generator-design.md`

---

## File structure

- **Create** `soccer/fixtures/single_elim.py` — generator module. Exports `generate_single_elim`. Internal helpers: `MatchSpec` (NamedTuple), `_round_labels`, `_bracket_plan`, `_seeded_entries`, `_create_matches`, guard helpers.
- **Modify** `soccer/fixtures/__init__.py` — re-export `generate_single_elim`.
- **Create** `soccer/tests/test_fixtures_single_elim.py` — unit tests for pure helpers + DB-backed integration tests.

No changes to `soccer/models.py`, `soccer/fixtures/common.py`, `soccer/fixtures/round_robin.py`, `soccer/fixtures/swiss.py`, or migrations.

---

## Task 1: Skeleton module + first guard (stage type)

**Files:**
- Create: `soccer/fixtures/single_elim.py`
- Modify: `soccer/fixtures/__init__.py`
- Create: `soccer/tests/test_fixtures_single_elim.py`

- [ ] **Step 1: Write the failing test**

Add to `soccer/tests/test_fixtures_single_elim.py`:

```python
"""Tests for the Single Elim fixture generator (#23)."""

import pytest

from core.tests.factories import StageFactory
from soccer.fixtures import FixtureGenerationError, generate_single_elim
from soccer.models import STAGE_TYPE_ROUND_ROBIN
from soccer.tests.factories import SoccerStageConfigFactory


@pytest.mark.django_db
class TestSingleElimGuards:
    def test_refuses_non_se_stage(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage)
        with pytest.raises(FixtureGenerationError, match="not a single-elim"):
            generate_single_elim(stage)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py -v`
Expected: collection error — `cannot import name 'generate_single_elim' from 'soccer.fixtures'`.

- [ ] **Step 3: Write minimal implementation**

Create `soccer/fixtures/single_elim.py`:

```python
"""Single-elim (seeded bracket) fixture generator — spec §7.3, issue #23.

See ``docs/superpowers/specs/2026-04-21-single-elim-fixture-generator-design.md``.
"""

from __future__ import annotations

from django.db import transaction

from core.models import Stage
from soccer.fixtures.common import actor_context
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SINGLE_ELIM


def generate_single_elim(stage, *, actor=None):
    """Generate single-elim fixtures for ``stage``.

    See the design doc for the full flow. Runs inside a single
    ``transaction.atomic()`` block with ``SELECT FOR UPDATE`` on the
    Stage row — concurrent generators serialise here (real guarantee
    on PostgreSQL; documented no-op on SQLite).
    """
    with transaction.atomic(), actor_context(actor):
        locked_stage = (
            Stage.objects.select_for_update().select_related("league").get(pk=stage.pk)
        )
        _assert_stage_type_is_se(locked_stage)
        return []


def _assert_stage_type_is_se(stage):
    if stage.stage_type != STAGE_TYPE_SINGLE_ELIM:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a single-elim stage "
            f"(stage_type={stage.stage_type!r})."
        )
```

Extend `soccer/fixtures/__init__.py`:

```python
"""Fixture generators — soccer.

Public surface:

- ``generate_round_robin`` (spec §7.1, issue #20)
- ``generate_swiss_round`` (spec §7.2, issue #22)
- ``generate_single_elim`` (spec §7.3, issue #23)
- ``FixtureGenerationError`` (shared base)
"""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.round_robin import generate_round_robin
from soccer.fixtures.single_elim import generate_single_elim
from soccer.fixtures.swiss import generate_swiss_round

__all__ = [
    "FixtureGenerationError",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss_round",
]
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py -v`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add soccer/fixtures/single_elim.py soccer/fixtures/__init__.py soccer/tests/test_fixtures_single_elim.py
git commit -F - <<'EOF'
feat(soccer): scaffold Single Elim fixture generator (#23)

Previously ``soccer.fixtures`` exposed only RR and Swiss; this
commit adds the module skeleton and first guard for the SE
generator so later tasks can layer on the bracket logic.

- Add ``soccer/fixtures/single_elim.py`` with a stub
  ``generate_single_elim(stage, *, actor=None)`` that locks the
  Stage row and refuses non-SE stage types.
- Re-export the new callable from ``soccer.fixtures`` so tests
  and callers use the public surface.
- Add first guard test (non-SE stage_type → FixtureGenerationError).
EOF
```

---

## Task 2: Remaining guards (config, existing matches, team count)

**Files:**
- Modify: `soccer/fixtures/single_elim.py`
- Modify: `soccer/tests/test_fixtures_single_elim.py`

- [ ] **Step 1: Write the failing tests**

Append to the `TestSingleElimGuards` class:

```python
    def test_refuses_missing_config(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        # No SoccerStageConfigFactory call — config missing.
        with pytest.raises(FixtureGenerationError, match="no SoccerStageConfig"):
            generate_single_elim(stage)

    def test_refuses_se_bracket_size_unset(self):
        """Raw .update() forces se_bracket_size=None on an SE config row
        (setting rr_legs=2 keeps the exactly_one_type_field CheckConstraint
        happy). Only SoccerStageConfig.clean() normally rejects this;
        the fixture guard is the last line of defence."""
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        config = SoccerStageConfigFactory(stage=stage)
        type(config).objects.filter(pk=config.pk).update(
            se_bracket_size=None, rr_legs=2
        )
        stage = type(stage).objects.get(pk=stage.pk)
        with pytest.raises(FixtureGenerationError, match="no se_bracket_size"):
            generate_single_elim(stage)

    def test_refuses_existing_matches(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)
        MatchFactory(stage=stage, sequence=99)
        with pytest.raises(FixtureGenerationError, match="already has"):
            generate_single_elim(stage)

    def test_refuses_zero_teams(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        with pytest.raises(FixtureGenerationError, match="no active StageEntry"):
            generate_single_elim(stage)

    def test_refuses_one_team(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        StageEntryFactory(stage=stage, seed=1)
        with pytest.raises(FixtureGenerationError, match="at least 2 teams"):
            generate_single_elim(stage)

    def test_refuses_teams_exceeding_bracket(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for i in range(5):
            StageEntryFactory(stage=stage, seed=i + 1)
        with pytest.raises(FixtureGenerationError, match="5 teams.*bracket.*4"):
            generate_single_elim(stage)
```

Add the imports at the top of the file:

```python
from core.tests.factories import StageEntryFactory
from soccer.models import STAGE_TYPE_SINGLE_ELIM
from soccer.tests.factories import MatchFactory
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py -v`
Expected: 6 tests, 5 failing (new ones) with various errors; the stage-type test still passes.

- [ ] **Step 3: Extend the implementation**

Replace the body of `generate_single_elim` and add guard helpers. Final `soccer/fixtures/single_elim.py`:

```python
"""Single-elim (seeded bracket) fixture generator — spec §7.3, issue #23.

See ``docs/superpowers/specs/2026-04-21-single-elim-fixture-generator-design.md``.
"""

from __future__ import annotations

from django.db import transaction

from core.models import Stage, StageEntry
from soccer.fixtures.common import actor_context
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match


def generate_single_elim(stage, *, actor=None):
    """Generate single-elim fixtures for ``stage``. See the design doc."""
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
        return []


def _assert_stage_type_is_se(stage):
    if stage.stage_type != STAGE_TYPE_SINGLE_ELIM:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a single-elim stage "
            f"(stage_type={stage.stage_type!r})."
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


def _active_entries_ordered(stage):
    """Return active StageEntry rows ordered 1..T by (seed IS NULL, seed, id).

    Mirrors round-robin's ordering so manual ties fall back deterministically
    to id.
    """
    from django.db.models import Case, IntegerField, Value, When

    return list(
        stage.entries.filter(status=StageEntry.Status.ACTIVE)
        .annotate(
            _seed_null=Case(
                When(seed__isnull=True, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by("_seed_null", "seed", "id")
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py -v`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add soccer/fixtures/single_elim.py soccer/tests/test_fixtures_single_elim.py
git commit -F - <<'EOF'
feat(soccer): add guards to Single Elim generator (#23)

Previously the SE generator only checked stage_type; this commit
completes the guard wall so malformed inputs fail loudly before
any bracket logic runs.

- Refuse missing SoccerStageConfig and se_bracket_size=None.
- Refuse stages with existing Match rows (no silent regenerate,
  matches RR/Swiss pattern).
- Refuse team counts 0 and 1 (degenerate) and T > bracket_size
  (host must widen the config first).
- Add ``_active_entries_ordered`` using the same
  (seed IS NULL, seed, id) ordering as round-robin so ties fall
  back deterministically.
EOF
```

---

## Task 3: `_round_labels` pure helper

**Files:**
- Modify: `soccer/fixtures/single_elim.py`
- Modify: `soccer/tests/test_fixtures_single_elim.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_fixtures_single_elim.py`:

```python
from soccer.fixtures.single_elim import _round_labels


class TestRoundLabels:
    """Pure helper — maps round-entering team count → per-match labels.

    The suffix after the colon in ``R{N}:{i}`` matches the textbook
    abbreviation for named rounds: ``F`` (size 2), ``SF{1..2}`` (size 4),
    ``QF{1..4}`` (size 8), ``R{N}:{i}`` for sizes 16+.
    """

    def test_size_2_returns_final(self):
        assert _round_labels(round_size=2) == ["F"]

    def test_size_4_returns_two_semis(self):
        assert _round_labels(round_size=4) == ["SF1", "SF2"]

    def test_size_8_returns_four_quarters(self):
        assert _round_labels(round_size=8) == ["QF1", "QF2", "QF3", "QF4"]

    def test_size_16_uses_sized_labels(self):
        assert _round_labels(round_size=16) == [f"R16:{i}" for i in range(1, 9)]

    def test_size_32_uses_sized_labels(self):
        assert _round_labels(round_size=32) == [f"R32:{i}" for i in range(1, 17)]
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py::TestRoundLabels -v`
Expected: ImportError — `_round_labels` not defined.

- [ ] **Step 3: Implement the helper**

Append to `soccer/fixtures/single_elim.py`:

```python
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
```

- [ ] **Step 4: Run to verify they pass**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py::TestRoundLabels -v`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add soccer/fixtures/single_elim.py soccer/tests/test_fixtures_single_elim.py
git commit -F - <<'EOF'
feat(soccer): add _round_labels helper for SE codes (#23)

Previously there was no canonical source for round labels; this
commit centralises the naming convention in one pure function
that the bracket planner (next task) will call.

- ``round_size=2`` → ``["F"]``
- ``round_size=4`` → ``["SF1", "SF2"]``
- ``round_size=8`` → ``["QF1".."QF4"]``
- ``round_size>=16`` → ``["R{N}:1".."R{N}:{N/2}"]``
EOF
```

---

## Task 4: `_bracket_plan` for full brackets (T = B)

**Files:**
- Modify: `soccer/fixtures/single_elim.py`
- Modify: `soccer/tests/test_fixtures_single_elim.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
from soccer.fixtures.single_elim import MatchSpec, _bracket_plan


class TestBracketPlanFull:
    """Full brackets (T == B). Covers B=2, B=4, B=8, B=16; with/without bronze.

    ``_bracket_plan`` is pure: inputs are integers T, B, has_bronze; output
    is an ordered list of MatchSpec namedtuples. Seats use 1-based
    indices; None means "virtual" (covered in TestBracketPlanVirtual).
    """

    def test_b2_no_bronze(self):
        plan = _bracket_plan(t=2, bracket_size=2, has_bronze=False)
        assert plan == [
            MatchSpec(
                sequence=1, label="F",
                home_seed=1, away_seed=2,
                home_placeholder="", away_placeholder="",
            ),
        ]

    def test_b2_bronze_flag_ignored(self):
        # B=2 has no semis, so bronze is silently skipped.
        plan = _bracket_plan(t=2, bracket_size=2, has_bronze=True)
        assert [m.label for m in plan] == ["F"]

    def test_b4_no_bronze(self):
        plan = _bracket_plan(t=4, bracket_size=4, has_bronze=False)
        assert [m.label for m in plan] == ["SF1", "SF2", "F"]
        # SF1: seed 1 vs seed 4 (upper seed home)
        assert plan[0].home_seed == 1 and plan[0].away_seed == 4
        # SF2: seed 2 vs seed 3
        assert plan[1].home_seed == 2 and plan[1].away_seed == 3
        # Final: placeholders, no teams
        assert plan[2].home_seed is None and plan[2].away_seed is None
        assert plan[2].home_placeholder.endswith("SF1")
        assert plan[2].away_placeholder.endswith("SF2")
        assert plan[2].home_placeholder.startswith("Winner of ")

    def test_b4_with_bronze(self):
        plan = _bracket_plan(t=4, bracket_size=4, has_bronze=True)
        assert [m.label for m in plan] == ["SF1", "SF2", "F", "3RD"]
        bronze = plan[-1]
        assert bronze.home_seed is None and bronze.away_seed is None
        assert bronze.home_placeholder.startswith("Runner-up of ")
        assert bronze.home_placeholder.endswith("SF1")
        assert bronze.away_placeholder.endswith("SF2")

    def test_b8_with_bronze(self):
        plan = _bracket_plan(t=8, bracket_size=8, has_bronze=True)
        assert [m.label for m in plan] == [
            "QF1", "QF2", "QF3", "QF4",
            "SF1", "SF2", "F", "3RD",
        ]
        # QF seeding: 1v8, 4v5, 3v6, 2v7 — upper half (QF1, QF2) feeds
        # SF1; lower half (QF3, QF4) feeds SF2.
        assert (plan[0].home_seed, plan[0].away_seed) == (1, 8)
        assert (plan[1].home_seed, plan[1].away_seed) == (4, 5)
        assert (plan[2].home_seed, plan[2].away_seed) == (3, 6)
        assert (plan[3].home_seed, plan[3].away_seed) == (2, 7)
        # SF1 fed by QF1 and QF2; SF2 fed by QF3 and QF4.
        assert plan[4].home_placeholder.endswith("QF1")
        assert plan[4].away_placeholder.endswith("QF2")
        assert plan[5].home_placeholder.endswith("QF3")
        assert plan[5].away_placeholder.endswith("QF4")

    def test_b16_no_bronze(self):
        plan = _bracket_plan(t=16, bracket_size=16, has_bronze=False)
        labels = [m.label for m in plan]
        assert labels[:8] == [f"R16:{i}" for i in range(1, 9)]
        assert labels[8:12] == ["QF1", "QF2", "QF3", "QF4"]
        assert labels[12:14] == ["SF1", "SF2"]
        assert labels[14] == "F"
        assert len(labels) == 15
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py::TestBracketPlanFull -v`
Expected: ImportError — `MatchSpec` / `_bracket_plan` not defined.

- [ ] **Step 3: Implement `MatchSpec` and `_bracket_plan`**

Append to `soccer/fixtures/single_elim.py`. Place `MatchSpec` and helpers before the public callable if you like — keep the existing public function at the top or move it, your call. For now append at the bottom:

```python
from typing import NamedTuple


class MatchSpec(NamedTuple):
    """Pre-persistence description of one SE match.

    Seed indices are 1-based and refer to positions in the ordered
    active-entry list (not StageEntry.seed values themselves — the
    caller maps 1..T → StageEntry via that ordered list).

    ``home_seed`` / ``away_seed`` is ``None`` when the slot is
    filled by a placeholder string instead of a concrete team.
    Exactly one of ``{seed, placeholder}`` is populated per side.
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
    ``has_bronze``: include a third-place match when the two SFs are both
        real match rows.
    ``code_prefix``: string prepended to each label to form the feeder
        code inside placeholder strings. Tests pass ``""`` (checking only
        suffixes); the DB-facing caller passes e.g. ``"LW#2:"`` so
        placeholders read ``"Winner of LW#2:QF1"``.

    The algorithm walks the bracket round by round, upper half first.
    Round 1 pairings use mirror seeding ``(i, B+1-i)``. A pairing with a
    virtual seat (seed > t) skips creating the R1 match; the real team
    propagates into the R2 slot it would have fed. Later rounds use
    ``Winner of {feeder_code}`` placeholders unless the feed was a bye
    (real team pre-filled).

    The bronze match is emitted last iff ``has_bronze`` AND both SF
    slots are real match rows.
    """
    # `node` structure: dict with keys round_size, position, home, away,
    # where home/away is either an int seed (1..B) or a string "v" + seed
    # for virtual. Rounds after R1 use a pair of child nodes.
    #
    # We build rounds from R1 → final, tracking per-slot "what fills
    # this slot" as either:
    #   ("team", seed_int)                    # real team or bye-propagated
    #   ("feeder", feeder_label_str)          # "Winner of …"
    #   ("virtual",)                          # both sides virtual → skip
    #
    # For each round, we compute a list of slot descriptors length
    # round_size; pair them into matches of round_size/2 slots next round.

    specs = []
    running_sequence = 1

    def _is_virtual(seed):
        return seed > t

    # Round 1 slot descriptors (one per seat, 1..B).
    # Each seat either: ("team", seed) if real, ("virtual",) if seed > t.
    slot_descriptors = []
    for seat in range(1, bracket_size + 1):
        if _is_virtual(seat):
            slot_descriptors.append(("virtual",))
        else:
            slot_descriptors.append(("team", seat))

    # Collect per-round labels to use for feeder codes in later rounds.
    # sf1_code / sf2_code track the generated SF codes so the bronze
    # match can reference them — None if that SF was skipped.
    sf_codes = [None, None]

    round_size = bracket_size
    while round_size >= 2:
        labels = _round_labels(round_size)

        # Pair the slot descriptors into (home, away) pairs that form
        # match rows for this round. Match ordering follows bracket
        # pre-order: for a round with N slots, pairs are (0,1), (2,3),
        # (4,5), ...  This is the "upper half first" ordering.
        pairs = [
            (slot_descriptors[2 * i], slot_descriptors[2 * i + 1])
            for i in range(round_size // 2)
        ]

        # First walk: assign a label to each real match (skip full-virtual
        # pairs). Labels advance through ``_round_labels`` in order.
        next_slots = []  # descriptors for the NEXT round
        label_cursor = 0
        for pair_idx, (home_slot, away_slot) in enumerate(pairs):
            home_is_virtual = home_slot[0] == "virtual"
            away_is_virtual = away_slot[0] == "virtual"

            if home_is_virtual and away_is_virtual:
                # No real team on either side → round this match disappears
                # from the bracket entirely. Next round's slot is also
                # fully virtual.
                next_slots.append(("virtual",))
                continue

            if home_is_virtual ^ away_is_virtual:
                # Exactly one side virtual → no R{round} match row.
                # Propagate the real team into the next-round slot.
                real_slot = away_slot if home_is_virtual else home_slot
                # real_slot is either ("team", seed) or ("feeder", label)
                # At R1 it's always ("team", seed) because feeders only
                # appear in later rounds.
                next_slots.append(real_slot)
                continue

            # Both sides real → emit a MatchSpec for this round.
            label = labels[label_cursor]
            label_cursor += 1
            code = f"{code_prefix}{label}"

            home_seed = home_slot[1] if home_slot[0] == "team" else None
            away_seed = away_slot[1] if away_slot[0] == "team" else None
            home_placeholder = (
                f"Winner of {code_prefix}{home_slot[1]}"
                if home_slot[0] == "feeder"
                else ""
            )
            away_placeholder = (
                f"Winner of {code_prefix}{away_slot[1]}"
                if away_slot[0] == "feeder"
                else ""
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

            # Track SF codes for bronze feed (indexed by pair_idx: 0 → SF1, 1 → SF2).
            if round_size == 4:
                sf_codes[pair_idx] = code

            # Next round's slot is a feeder pointing at this match.
            next_slots.append(("feeder", label))

        slot_descriptors = next_slots
        round_size //= 2

    # Bronze: append iff enabled AND both SFs are real.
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
```

**Implementation note for the engineer:** the feeder-label string in `slot_descriptors` stores only the local round-within-bracket label (e.g. `"QF1"`). When a later round emits a placeholder for it, the `code_prefix` is prepended again. Tests assert on suffix behaviour so this is visible.

- [ ] **Step 4: Run to verify they pass**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py::TestBracketPlanFull -v`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add soccer/fixtures/single_elim.py soccer/tests/test_fixtures_single_elim.py
git commit -F - <<'EOF'
feat(soccer): implement full-bracket _bracket_plan (#23)

Previously the SE generator returned ``[]`` after its guards;
this commit adds the pure bracket planner and the MatchSpec
NamedTuple that describes one pre-persistence match.

- Walk the bracket round by round, upper half first, tracking
  per-slot descriptors (team / feeder / virtual).
- R1 mirror seeding ``(i, B+1-i)``; upper seed is home.
- Later rounds carry ``"Winner of {feeder_code}"`` placeholders.
- Bronze match appended only when ``has_bronze`` AND both SFs
  are real match rows (guarded at the end of the walk).
- Covers full brackets of sizes 2, 4, 8, 16 in tests; virtual
  seats handled in the next task.
EOF
```

---

## Task 5: `_bracket_plan` with virtual seats (T < B)

**Files:**
- Modify: `soccer/tests/test_fixtures_single_elim.py`

(`_bracket_plan` is already written to handle virtual seats; this task proves it.)

- [ ] **Step 1: Write the failing tests**

Append:

```python
class TestBracketPlanVirtual:
    """T < B. Virtual seats propagate real teams into next round; some
    rounds may produce fewer than B/2, B/4, ... matches."""

    def test_b4_t3_one_bye_one_real_sf(self):
        plan = _bracket_plan(t=3, bracket_size=4, has_bronze=True)
        # SF1 would be seed 1 vs seed 4 (virtual) → skipped; seed 1
        # pre-fills the final. SF2 = seed 2 vs seed 3 real.
        assert [m.label for m in plan] == ["SF1", "F"]
        # The one real R1 match (3 vs 2) gets label SF1 by renumbering.
        sf1 = plan[0]
        assert (sf1.home_seed, sf1.away_seed) == (2, 3)
        # Final: seed 1 pre-filled on home (upper half carried through);
        # away waits for Winner of SF1.
        final = plan[1]
        assert final.home_seed == 1
        assert final.away_seed is None
        assert final.away_placeholder.endswith("SF1")
        # Bronze skipped — only one SF real.
        assert not any(m.label == "3RD" for m in plan)

    def test_b4_t2_both_sfs_skipped(self):
        plan = _bracket_plan(t=2, bracket_size=4, has_bronze=True)
        # Seeds 3, 4 virtual; SF1 = 1 vs 4 → bye, SF2 = 2 vs 3 → bye.
        # Final = seed 1 vs seed 2 directly. No bronze.
        assert [m.label for m in plan] == ["F"]
        final = plan[0]
        assert (final.home_seed, final.away_seed) == (1, 2)

    def test_b8_t6_worked_example(self):
        plan = _bracket_plan(t=6, bracket_size=8, has_bronze=True,
                             code_prefix="LW#2:")
        # QF1 = 1 vs 8v → skip; QF2 = 4 vs 5 → real (label QF1);
        # QF3 = 3 vs 6 → real (label QF2); QF4 = 2 vs 7v → skip.
        labels = [m.label for m in plan]
        assert labels == ["QF1", "QF2", "SF1", "SF2", "F", "3RD"]
        qf1, qf2 = plan[0], plan[1]
        assert (qf1.home_seed, qf1.away_seed) == (4, 5)
        assert (qf2.home_seed, qf2.away_seed) == (3, 6)
        sf1, sf2 = plan[2], plan[3]
        # SF1 home = seed 1 (from bye); away = "Winner of LW#2:QF1".
        assert sf1.home_seed == 1 and sf1.away_seed is None
        assert sf1.away_placeholder == "Winner of LW#2:QF1"
        # SF2 home = "Winner of LW#2:QF2"; away = seed 2 (from bye).
        assert sf2.home_seed is None and sf2.away_seed == 2
        assert sf2.home_placeholder == "Winner of LW#2:QF2"
        bronze = plan[-1]
        assert bronze.label == "3RD"
        assert bronze.home_placeholder == "Runner-up of LW#2:SF1"
        assert bronze.away_placeholder == "Runner-up of LW#2:SF2"

    def test_b8_t5_three_byes(self):
        plan = _bracket_plan(t=5, bracket_size=8, has_bronze=True)
        # Only QF2 (seeds 4 vs 5) is real; QF1 (1 vs 8v), QF3 (3 vs 6v),
        # QF4 (2 vs 7v) all skip. SF1 pre-fills seed 1 home and the
        # one-real-QF winner away. SF2 pre-fills seeds 3 and 2.
        labels = [m.label for m in plan]
        assert labels == ["QF1", "SF1", "SF2", "F"]
        # Bronze skipped — SF2 has no feeders, but SF1 does… both SFs
        # are "real" in the sense of being emitted match rows.
        # Actually inspect: SF1 still has a placeholder side, so it is
        # a match row. SF2 has both sides pre-filled (seeds 3 and 2),
        # but still a match row. Both SFs real → bronze should EXIST.
        # If this test fails, re-check the bronze rule.
        #
        # NOTE: A "real SF" means any SF that is itself emitted as a
        # MatchSpec (even with both sides pre-filled). Bronze only
        # skips when an SF pairing was collapsed to a bye-propagation.

    def test_b8_t5_bronze_present(self):
        plan = _bracket_plan(t=5, bracket_size=8, has_bronze=True)
        assert any(m.label == "3RD" for m in plan)

    def test_b16_t10_propagates_into_qfs(self):
        plan = _bracket_plan(t=10, bracket_size=16, has_bronze=False)
        # Real R16 matches: exactly 10 - 8 = 2 of them (seeds 7v vs 8v
        # virtuals pair up; the specific pairs are 7 vs 10, 8 vs 9).
        r16_count = sum(1 for m in plan if m.label.startswith("R16:"))
        # 16 - 10 = 6 virtual seats; each R16 pairing touching a virtual
        # seat skips, and 6 virtual seats eliminate (up to) 6 R16 pairs.
        # Remaining R16 matches = 8 - 6 = 2.
        assert r16_count == 2
        # QFs still emit 4 matches (some sides pre-filled from byes).
        qf_count = sum(1 for m in plan if m.label.startswith("QF"))
        assert qf_count == 4
```

- [ ] **Step 2: Run to verify the virtual-seat tests**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py::TestBracketPlanVirtual -v`
Expected: all pass. If any fail, either the implementation from Task 4 has a bug (fix the implementation, not the test) OR the test's math is wrong (verify by hand, then adjust the test).

**Debug hint:** if `test_b8_t5_three_byes` fails, print the full plan and walk the bracket tree manually. Seeds 6, 7, 8 are virtual. R1 pairings: (1,8v), (4,5), (3,6v), (2,7v). Only (4,5) is real — it gets label `QF1`. Upper half (QF1, QF2 slots): QF1 virtual-vs-virtual → no, actually QF1 (1 vs 8v) is one-side-virtual (seed 1 propagates). QF2 (4 vs 5) is real. So SF1 gets (team 1) vs (feeder QF1). Lower half: QF3 (3 vs 6v) one-side-virtual, seed 3 propagates; QF4 (2 vs 7v) one-side-virtual, seed 2 propagates. SF2 gets (team 3) vs (team 2). Both SFs are real match rows with both-sides set (SF2) or one placeholder (SF1). Bronze is present.

- [ ] **Step 3: (if tests failed) Fix the implementation**

If the planner needs a fix, adjust `_bracket_plan` in `soccer/fixtures/single_elim.py` until the tests pass. Keep changes minimal.

- [ ] **Step 4: Re-run full suite**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py -v`
Expected: all passing.

- [ ] **Step 5: Commit**

```bash
git add soccer/tests/test_fixtures_single_elim.py
# also add soccer/fixtures/single_elim.py if you fixed a bug
git commit -F - <<'EOF'
test(soccer): cover virtual-seat propagation in _bracket_plan (#23)

Previously the planner handled T == B only; this commit adds tests
that exercise T < B (virtual-seat byes) and pins the observed
behaviour around R1 label renumbering and bronze visibility.

- B=4/T=3: one real SF, seed 1 pre-fills final home, bronze skipped.
- B=4/T=2: both SFs collapse to byes, final pre-fills both seeds.
- B=8/T=6: worked example from the spec (QF1, QF2 renumbered; SF1
  and SF2 both real; bronze present).
- B=8/T=5: three byes, one real QF, both SFs emit as rows, bronze
  present (a bye-propagated SF is still a "real" SF for bronze).
- B=16/T=10: exactly two real R16 matches; four QFs always emit.
EOF
```

---

## Task 6: `_create_matches` — persist MatchSpecs as Match rows

**Files:**
- Modify: `soccer/fixtures/single_elim.py`
- Modify: `soccer/tests/test_fixtures_single_elim.py`

- [ ] **Step 1: Write the failing integration test**

Append:

```python
from soccer.models import Match


@pytest.mark.django_db
class TestSingleElimEndToEnd:
    """DB-backed: generate_single_elim persists Match rows with the right
    codes, placeholders, sequence numbering, and home/away orientation."""

    def _se_stage(self, *, bracket_size, team_count, has_third_place=True):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        stage.league.tournament.has_third_place_match = has_third_place
        stage.league.tournament.save(update_fields=["has_third_place_match"])
        SoccerStageConfigFactory(stage=stage, se_bracket_size=bracket_size)
        entries = [
            StageEntryFactory(stage=stage, seed=i + 1) for i in range(team_count)
        ]
        return stage, entries

    def test_b4_t4_with_bronze_persists_correctly(self):
        stage, entries = self._se_stage(bracket_size=4, team_count=4)
        matches = generate_single_elim(stage)

        assert [m.sequence for m in matches] == [1, 2, 3, 4]
        codes = [m.code for m in matches]
        abbrev = stage.league.abbrev
        order = stage.order
        expected_codes = [
            f"{abbrev}#{order}:SF1",
            f"{abbrev}#{order}:SF2",
            f"{abbrev}#{order}:F",
            f"{abbrev}#{order}:3RD",
        ]
        assert codes == expected_codes

        sf1, sf2, final, bronze = matches
        # Upper seed is home.
        assert sf1.home_team == entries[0].team and sf1.away_team == entries[3].team
        assert sf2.home_team == entries[1].team and sf2.away_team == entries[2].team
        # Final and bronze have placeholders only.
        assert final.home_team is None and final.away_team is None
        assert final.home_placeholder == f"Winner of {abbrev}#{order}:SF1"
        assert final.away_placeholder == f"Winner of {abbrev}#{order}:SF2"
        assert bronze.home_placeholder == f"Runner-up of {abbrev}#{order}:SF1"
        assert bronze.away_placeholder == f"Runner-up of {abbrev}#{order}:SF2"
        # None of the rows are ``is_bye`` (spec §7.3: SE has no bye rows).
        assert all(not m.is_bye for m in matches)
        # All rows scheduled.
        assert all(m.status == Match.Status.SCHEDULED for m in matches)

    def test_b8_t6_worked_example_persists(self):
        stage, entries = self._se_stage(bracket_size=8, team_count=6)
        matches = generate_single_elim(stage)
        by_code = {m.code: m for m in matches}
        abbrev = stage.league.abbrev
        order = stage.order

        assert f"{abbrev}#{order}:QF1" in by_code
        assert f"{abbrev}#{order}:QF2" in by_code
        assert f"{abbrev}#{order}:QF3" not in by_code
        assert f"{abbrev}#{order}:QF4" not in by_code

        qf1 = by_code[f"{abbrev}#{order}:QF1"]
        assert qf1.home_team == entries[3].team  # seed 4
        assert qf1.away_team == entries[4].team  # seed 5

        sf1 = by_code[f"{abbrev}#{order}:SF1"]
        assert sf1.home_team == entries[0].team  # seed 1 (bye)
        assert sf1.away_team is None
        assert sf1.away_placeholder == f"Winner of {abbrev}#{order}:QF1"

    def test_no_bronze_when_disabled(self):
        stage, _ = self._se_stage(bracket_size=4, team_count=4, has_third_place=False)
        matches = generate_single_elim(stage)
        assert not any(m.code.endswith(":3RD") for m in matches)

    def test_b8_t5_bronze_present_with_feeders(self):
        stage, _ = self._se_stage(bracket_size=8, team_count=5)
        matches = generate_single_elim(stage)
        bronze = [m for m in matches if m.code.endswith(":3RD")]
        assert len(bronze) == 1
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py::TestSingleElimEndToEnd -v`
Expected: failures — `generate_single_elim` still returns `[]`.

- [ ] **Step 3: Implement `_create_matches` and wire it up**

Modify `generate_single_elim` and add `_create_matches`. Final body of `generate_single_elim`:

```python
def generate_single_elim(stage, *, actor=None):
    """Generate single-elim fixtures for ``stage``. See the design doc."""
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
```

Add import at the top of the file:

```python
from soccer.fixtures.common import actor_context, freeze_active_entries
```

Add the helper:

```python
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
```

- [ ] **Step 4: Run the new integration tests**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py::TestSingleElimEndToEnd -v`
Expected: 4 passed.

- [ ] **Step 5: Run the full test file**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py -v`
Expected: all passing.

- [ ] **Step 6: Commit**

```bash
git add soccer/fixtures/single_elim.py soccer/tests/test_fixtures_single_elim.py
git commit -F - <<'EOF'
feat(soccer): persist MatchSpecs as Match rows (#23)

Previously ``generate_single_elim`` returned ``[]`` after its
guards; this commit wires up the bracket planner and the new
``_create_matches`` helper so SE fixtures actually land in the DB.

- Set ``Match.code`` explicitly from the spec's ``label`` (the
  existing ``_normalize_code`` skips auto-generation when code
  is truthy), giving SE rows human-readable codes like
  ``LW#2:QF1`` / ``LW#2:3RD``.
- Read ``tournament.has_third_place_match`` from the Stage chain
  inside the transaction so bronze visibility follows host
  config.
- Integration tests cover B=4/T=4 (bronze on), B=4/T=4 (bronze
  off), B=8/T=6 (the spec's worked example), B=8/T=5 (three
  byes, bronze still present).
- Call ``freeze_active_entries(stage)`` at the end to stamp
  ``frozen_at`` — matches RR/Swiss behaviour so downstream
  standings consumers see a consistent snapshot.
EOF
```

---

## Task 7: Actor attribution + frozen-entries integration tests

**Files:**
- Modify: `soccer/tests/test_fixtures_single_elim.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType


@pytest.mark.django_db
class TestSingleElimAuditAndFreeze:
    def test_actor_stamps_auditlog(self):
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.create_user(
            username="host", password="irrelevant"
        )
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)

        matches = generate_single_elim(stage, actor=user)
        ct = ContentType.objects.get_for_model(Match)
        for match in matches:
            logs = LogEntry.objects.filter(
                content_type=ct, object_pk=str(match.pk), action=LogEntry.Action.CREATE
            )
            assert logs.exists()
            assert all(log.actor_id == user.id for log in logs)

    def test_freezes_active_entries(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        entries = [StageEntryFactory(stage=stage, seed=i + 1) for i in range(4)]

        for e in entries:
            assert e.frozen_at is None

        generate_single_elim(stage)

        for e in entries:
            e.refresh_from_db()
            assert e.frozen_at is not None
```

- [ ] **Step 2: Run to verify they pass**

Run: `uv run pytest soccer/tests/test_fixtures_single_elim.py::TestSingleElimAuditAndFreeze -v`
Expected: 2 passed (`freeze_active_entries` is already wired; `actor_context` handles the auditlog).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_fixtures_single_elim.py
git commit -F - <<'EOF'
test(soccer): pin actor attribution and frozen_at for SE (#23)

Previously we had no test asserting auditlog actor attribution
or StageEntry freezing for the SE generator; this commit closes
that gap so a future refactor can't silently drop either.

- Actor attribution: every Match CREATE log entry carries the
  ``actor_id`` passed to ``generate_single_elim``.
- Frozen entries: ``frozen_at`` flips from null to non-null on
  every active StageEntry after generation.
EOF
```

---

## Task 8: Final polish (module docstring, __init__ docstring, coverage cross-check)

**Files:**
- Modify: `soccer/fixtures/single_elim.py`
- Modify: `soccer/fixtures/__init__.py` (only if needed)

- [ ] **Step 1: Re-read the design doc section-by-section against the module**

Open `docs/superpowers/specs/2026-04-21-single-elim-fixture-generator-design.md` side by side with `soccer/fixtures/single_elim.py` and verify:
- Every guard in §4 is implemented.
- `_bracket_plan` matches §3 (round labels, virtual-seat propagation, bronze rule).
- Code format from §2.1 is produced.
- Placeholder grammar from §2.2 is produced.
- Transaction / lock shape matches §5.

Fix any deviations. Each fix is a mini-TDD cycle: add a failing test, implement, commit.

- [ ] **Step 2: Tighten the module docstring**

The top-of-file docstring should already reference the design doc (from Task 1). If not, ensure it reads something like:

```python
"""Single-elim (seeded bracket) fixture generator — spec §7.3, issue #23.

Brains lives in ``_bracket_plan`` — a pure function that walks the
bracket round by round, upper half first, tracking per-slot
descriptors (team / feeder / virtual). R1 pairings follow mirror
seeding; virtual seats (``seed > T``) skip their R1 match and
propagate the real team directly into the next-round slot.

See ``docs/superpowers/specs/2026-04-21-single-elim-fixture-generator-design.md``.
"""
```

- [ ] **Step 3: Run the full soccer test suite**

Run: `uv run pytest soccer/ -v`
Expected: all passing. If something in RR, Swiss, or models broke, investigate — the SE work shouldn't have touched those.

- [ ] **Step 4: Commit (if any changes)**

```bash
git add soccer/fixtures/single_elim.py
git commit -F - <<'EOF'
docs(soccer): tighten Single Elim module docstring (#23)

Previously the top-of-file docstring was the Task-1 stub; this
commit summarises the final algorithm so a future reader can
orient without opening the spec first.
EOF
```

If no changes were needed, skip the commit.

---

## Self-review checklist

Before declaring the plan done, verify:

- [ ] Every acceptance-criterion bullet on issue #23 maps to a task:
  - [x] Power-of-2 bracket sizes 2/4/8/16 → Task 4 full-bracket tests + Task 6 DB integration.
  - [x] First-round pairings seed 1 vs B, 2 vs B-1 etc. → Task 4 assertions on `(home_seed, away_seed)`.
  - [x] T < B upper-seed byes, R2 pre-filled directly → Task 5 virtual-seat tests + Task 6 DB-level verification.
  - [x] Later-round placeholders "Winner of ..." → Task 4 + Task 6 assertions.
  - [x] Bronze match toggle + code suffix `:3RD` → Task 4/5/6 bronze coverage.
  - [x] Tests: power-of-2 sizes, T<B byes, bronze on/off, placeholder strings correct → covered across Tasks 4–6.

- [ ] Placeholder scan: no `TBD`/`TODO`/"appropriate error handling"/"similar to" in the plan. (Plan uses concrete code and exact commands throughout.)

- [ ] Type consistency:
  - [x] `MatchSpec` fields: `sequence`, `label`, `home_seed`, `away_seed`, `home_placeholder`, `away_placeholder`.
  - [x] Function names: `generate_single_elim`, `_bracket_plan`, `_round_labels`, `_create_matches`, `_active_entries_ordered`, `_assert_*`.
  - [x] `_bracket_plan` is keyword-only (`*`, `t=`, `bracket_size=`, `has_bronze=`, `code_prefix=`).

- [ ] Commit messages follow the project's Conventional Commits convention + body style (diagnosis, short prose, bullets).
