# Round Robin Fixture Generator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship a Berger-tables round-robin fixture generator that reads active `StageEntry` rows grouped by `StageEntry.group`, produces correctly-ordered `Match` rows (including phantom-bye padding and `rr_legs=2` mirrors), freezes the participating entries, and refuses re-runs on stages that already hold matches.

**Architecture:** Pure-Python generator lives in a new `soccer/fixtures/` package (`errors.py` + `round_robin.py` + thin `__init__.py`). The public call site is `soccer.fixtures.generate_round_robin(stage, *, actor=None)`. All writes happen inside a single `transaction.atomic()` block. Individual `Match.save()` calls run so the existing `_generate_code()` / `_validate()` hooks keep fixtures on-codestream with admin-form saves. `StageEntry.frozen_at` is set via a filtered `.update()` — only active entries whose `frozen_at` is still null get stamped.

**Tech Stack:** Django 6, `pytest-django`, `factory-boy`, `auditlog.context.set_actor`, existing `core.Stage` / `core.StageEntry` / `soccer.Match` / `soccer.SoccerStageConfig` models.

---

## File structure

**Create:**

- `soccer/fixtures/__init__.py` — re-exports `generate_round_robin`, `FixtureGenerationError`.
- `soccer/fixtures/errors.py` — `FixtureGenerationError(ValidationError)`.
- `soccer/fixtures/round_robin.py` — Berger algorithm + `generate_round_robin`.
- `soccer/tests/test_round_robin_fixtures.py` — the full test suite (§11 of the spec).

**Modify:** none. The generator is a brand-new subsystem; existing files (`soccer/models.py`, `soccer/admin.py`, `core/models.py`) stay untouched.

**No migration required.** `frozen_at` already exists on `StageEntry` (added by #7); the generator only writes to it.

---

## Task 1: Scaffolding — package, error class, empty public function

**Files:**
- Create: `soccer/fixtures/__init__.py`
- Create: `soccer/fixtures/errors.py`
- Create: `soccer/fixtures/round_robin.py`

- [ ] **Step 1: Create the error module**

Write `soccer/fixtures/errors.py`:

```python
"""Shared fixture-generation error types.

Subclassing ``django.core.exceptions.ValidationError`` keeps failures
on the same surface as ``Match._validate()`` / admin-form errors — the
caller sees the same exception family whether generation refused at
the guard stage or the ORM rejected a row mid-write.
"""

from django.core.exceptions import ValidationError


class FixtureGenerationError(ValidationError):
    """Raised when fixture generation cannot proceed."""
```

- [ ] **Step 2: Create the round-robin module shell**

Write `soccer/fixtures/round_robin.py`:

```python
"""Round-robin (Berger tables) fixture generator — spec §7.1, issue #20."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from django.db import transaction
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone

from auditlog.context import set_actor

from core.models import StageEntry
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match

if TYPE_CHECKING:
    from core.models import Stage, User

logger = logging.getLogger(__name__)


def generate_round_robin(stage, *, actor=None):
    """Generate round-robin fixtures for ``stage``.

    See ``docs/superpowers/specs/2026-04-20-round-robin-fixtures-design.md``.
    """
    raise NotImplementedError  # filled in by later tasks
```

- [ ] **Step 3: Create the package init with re-exports**

Write `soccer/fixtures/__init__.py`:

```python
"""Fixture generators — soccer.

Public surface:

- ``generate_round_robin`` (spec §7.1, issue #20)
- ``FixtureGenerationError`` (shared base — Swiss #22 and SE #23 will
  raise the same type)
"""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.round_robin import generate_round_robin

__all__ = ["FixtureGenerationError", "generate_round_robin"]
```

- [ ] **Step 4: Sanity-check imports**

Run: `uv run python -c "from soccer.fixtures import generate_round_robin, FixtureGenerationError; print(generate_round_robin, FixtureGenerationError)"`

Expected: prints two repr strings, no ImportError.

- [ ] **Step 5: Commit**

```bash
git add soccer/fixtures/__init__.py soccer/fixtures/errors.py soccer/fixtures/round_robin.py
git commit -F - <<'EOF'
feat(soccer): scaffold fixtures package + FixtureGenerationError (#20)

Introduce the soccer.fixtures package that Swiss (#22) and SE (#23)
will share. FixtureGenerationError subclasses ValidationError so
fixture guards surface on the same exception family as existing
Match._validate() / admin-form rejections.

- Create soccer/fixtures/{__init__,errors,round_robin}.py
- Stub generate_round_robin so later tasks can fill it in via TDD
- Re-export the two public names through the package init
EOF
```

---

## Task 2: Guard — refuse non-RR / missing config / pre-existing matches / empty group

**Files:**
- Modify: `soccer/fixtures/round_robin.py`
- Test: `soccer/tests/test_round_robin_fixtures.py` (create in Step 1)

- [ ] **Step 1: Write the failing guard tests**

Create `soccer/tests/test_round_robin_fixtures.py`:

```python
"""Tests for the round-robin fixture generator (#20)."""

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_round_robin
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


@pytest.mark.django_db
class TestRoundRobinGuards:
    def test_refuses_non_rr_stage(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage)
        with pytest.raises(FixtureGenerationError, match="not a round-robin"):
            generate_round_robin(stage)

    def test_refuses_missing_config(self):
        stage = StageFactory()
        # No SoccerStageConfigFactory call — config missing.
        with pytest.raises(FixtureGenerationError, match="no SoccerStageConfig"):
            generate_round_robin(stage)

    def test_refuses_rr_legs_unset(self):
        stage = StageFactory()
        cfg = SoccerStageConfigFactory(stage=stage)
        cfg.rr_legs = None
        # Bypass full_clean() so the row lands with rr_legs null —
        # the guard is the contract under test.
        type(cfg).objects.filter(pk=cfg.pk).update(rr_legs=None)
        with pytest.raises(FixtureGenerationError, match="no rr_legs"):
            generate_round_robin(stage)

    def test_refuses_existing_matches(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage)
        StageEntryFactory(stage=stage)
        StageEntryFactory(stage=stage)
        MatchFactory(stage=stage, sequence=99)
        with pytest.raises(FixtureGenerationError, match="already has"):
            generate_round_robin(stage)

    def test_refuses_empty_group(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage)
        # group=1 has one withdrawn entry (not active); group=2 has
        # one active entry. Guard fires on group=1.
        withdrawn = StageEntryFactory(stage=stage, group=1)
        withdrawn.status = "withdrawn"
        withdrawn.save()
        StageEntryFactory(stage=stage, group=2)
        with pytest.raises(FixtureGenerationError, match="group 1 has no active"):
            generate_round_robin(stage)

    def test_fixture_generation_error_is_validation_error(self):
        # Paper-trail for the subclass invariant — callers can catch
        # ValidationError and cover both admin-form and generator paths.
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage)
        with pytest.raises(ValidationError):
            generate_round_robin(stage)
```

- [ ] **Step 2: Run the tests and verify they fail**

Run: `uv run pytest soccer/tests/test_round_robin_fixtures.py::TestRoundRobinGuards -v`

Expected: all six tests fail with `NotImplementedError` (the stub).

- [ ] **Step 3: Implement the guards**

Replace the stub in `soccer/fixtures/round_robin.py` with:

```python
def generate_round_robin(stage, *, actor=None):
    _assert_stage_type_is_rr(stage)
    config = _assert_rr_config(stage)
    _assert_no_existing_matches(stage)
    groups = _active_entries_by_group(stage)
    _assert_all_groups_non_empty(stage, groups)
    raise NotImplementedError  # pairing + persistence land in later tasks


def _assert_stage_type_is_rr(stage):
    if stage.stage_type != STAGE_TYPE_ROUND_ROBIN:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a round-robin stage "
            f"(stage_type={stage.stage_type!r})."
        )


def _assert_rr_config(stage):
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} has no SoccerStageConfig."
        )
    if config.rr_legs is None:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has no rr_legs value."
        )
    return config


def _assert_no_existing_matches(stage):
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {count} match(es); "
            f"refusing to re-generate."
        )


def _active_entries_by_group(stage):
    """Return ``{group_key: [StageEntry, ...]}`` ordered by seed then id.

    ``group_key`` is the raw ``StageEntry.group`` value (can be ``None``
    for ungrouped stages). Within each group the order is
    ``(seed IS NULL, seed, id)`` — deterministic and seed-first.
    """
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
    buckets: dict = {}
    for entry in qs:
        buckets.setdefault(entry.group, []).append(entry)
    return buckets


def _assert_all_groups_non_empty(stage, groups):
    # Only guards against groups that are *present in the StageEntry
    # table* but have zero active rows. A stage with zero StageEntry
    # rows at all is a "no groups declared" scenario and the function
    # returns an empty list in later tasks (standings won't have
    # anything to rank). Separate guard because the two states mean
    # different things to the host.
    for group, entries in groups.items():
        if not entries:
            raise FixtureGenerationError(
                f"Stage {stage.name!r} group {group} has no active StageEntry."
            )
```

Note: the `_active_entries_by_group` helper already filters to `ACTIVE`; a group with only withdrawn entries will simply not appear in the resulting dict. To make the "empty group" guard work, the test at Step 1 creates one withdrawn entry in group=1 **and** a sibling entry group=2. With that shape, group=1 is absent from the dict — the "refuses empty group" test would pass trivially. Replace the guard helper with an explicit reading of declared groups:

```python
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
```

- [ ] **Step 4: Run the guard tests and verify five pass, one hangs on NotImplementedError**

Run: `uv run pytest soccer/tests/test_round_robin_fixtures.py::TestRoundRobinGuards -v`

Expected: all six tests pass (each test hits a guard before the trailing `NotImplementedError`).

- [ ] **Step 5: Commit**

```bash
git add soccer/fixtures/round_robin.py soccer/tests/test_round_robin_fixtures.py
git commit -F - <<'EOF'
feat(soccer): guard generate_round_robin against bad preconditions (#20)

All five refuse-to-proceed paths land together because they share
the same error surface (FixtureGenerationError) and test shape.
Withdrawn-only groups count as "declared but empty" — the bucket
walk reads declared groups from the full StageEntry set and then
populates active rows on top, so the guard fires even when every
row in a group is withdrawn.

- Validate stage_type, SoccerStageConfig presence, rr_legs set
- Refuse if any Match already exists on the stage
- Refuse any declared group whose active entry list is empty
- Order entries by (seed IS NULL, seed, id) per spec §5
EOF
```

---

## Task 3: Berger pairing — core algorithm, no persistence

**Files:**
- Modify: `soccer/fixtures/round_robin.py`
- Test: `soccer/tests/test_round_robin_fixtures.py`

This task is pure algorithm. No DB writes yet — we build a list of `(round_index, seat_index_within_round, home_entry, away_entry)` tuples per group and assert on structural invariants.

- [ ] **Step 1: Write failing structural-invariant tests**

Append to `soccer/tests/test_round_robin_fixtures.py`:

```python
from soccer.fixtures.round_robin import _berger_pairings_for_group


@pytest.mark.django_db
class TestBergerPairings:
    def _entries(self, n):
        """Return n active StageEntry rows with seeds 1..n."""
        stage = StageFactory()
        return [StageEntryFactory(stage=stage, seed=i + 1) for i in range(n)]

    def test_n_eq_1_returns_empty(self):
        entries = self._entries(1)
        assert _berger_pairings_for_group(entries, rr_legs=1) == []
        assert _berger_pairings_for_group(entries, rr_legs=2) == []

    def test_n_eq_2_legs_1_single_match(self):
        entries = self._entries(2)
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        assert len(pairs) == 1
        rnd, home, away = pairs[0]
        assert rnd == 0
        assert {home.pk, away.pk} == {entries[0].pk, entries[1].pk}

    def test_n_eq_2_legs_2_mirror_swaps_home_away(self):
        entries = self._entries(2)
        pairs = _berger_pairings_for_group(entries, rr_legs=2)
        assert len(pairs) == 2
        (r0, h0, a0), (r1, h1, a1) = pairs
        assert (r0, r1) == (0, 1)
        assert (h0.pk, a0.pk) == (a1.pk, h1.pk)  # mirror

    def test_even_n_every_pair_plays_once(self):
        entries = self._entries(4)
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        # 4 teams × (4-1) rounds × 4/2 matches = 6
        assert len(pairs) == 6
        # Round count
        rounds = {rnd for rnd, *_ in pairs}
        assert rounds == {0, 1, 2}
        # Every unordered pair exactly once
        seen = {frozenset({h.pk, a.pk}) for _, h, a in pairs}
        assert len(seen) == 6
        expected = {
            frozenset({entries[i].pk, entries[j].pk})
            for i in range(4)
            for j in range(i + 1, 4)
        }
        assert seen == expected

    def test_odd_n_phantom_each_team_sits_once(self):
        entries = self._entries(5)
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        # 5 rounds × 2 real matches per round = 10
        assert len(pairs) == 10
        rounds = {rnd for rnd, *_ in pairs}
        assert rounds == {0, 1, 2, 3, 4}
        # Each team plays in exactly 4 rounds (sits 1 round)
        played_in = {e.pk: set() for e in entries}
        for rnd, home, away in pairs:
            played_in[home.pk].add(rnd)
            played_in[away.pk].add(rnd)
        for pk, rnds in played_in.items():
            assert len(rnds) == 4, f"Team {pk} plays in {rnds}"

    def test_home_away_balance_within_one(self):
        entries = self._entries(6)
        pairs = _berger_pairings_for_group(entries, rr_legs=1)
        home_count = {e.pk: 0 for e in entries}
        away_count = {e.pk: 0 for e in entries}
        for _, home, away in pairs:
            home_count[home.pk] += 1
            away_count[away.pk] += 1
        for pk in home_count:
            assert abs(home_count[pk] - away_count[pk]) <= 1

    def test_legs_2_doubles_every_first_leg_pair(self):
        entries = self._entries(4)
        legs1 = _berger_pairings_for_group(entries, rr_legs=1)
        legs2 = _berger_pairings_for_group(entries, rr_legs=2)
        assert len(legs2) == 2 * len(legs1)
        # Every first-leg (home, away) has a mirror (away, home) in the
        # second half with round >= n-1.
        first_half = {(h.pk, a.pk) for _, h, a in legs1}
        second_half = {
            (h.pk, a.pk) for rnd, h, a in legs2 if rnd >= 3
        }
        assert first_half == {(a, h) for (h, a) in second_half}
```

- [ ] **Step 2: Run the tests and verify they fail**

Run: `uv run pytest soccer/tests/test_round_robin_fixtures.py::TestBergerPairings -v`

Expected: all fail with `ImportError` (`_berger_pairings_for_group` not defined).

- [ ] **Step 3: Implement the Berger algorithm**

Append to `soccer/fixtures/round_robin.py`:

```python
_PHANTOM = object()  # sentinel — never pushed into Match rows


def _berger_pairings_for_group(entries, *, rr_legs):
    """Return ``[(round_index, home_entry, away_entry), ...]`` for one group.

    ``entries`` is the group's ordered active StageEntry list. The
    algorithm pads with a single ``_PHANTOM`` when ``len(entries)`` is
    odd — pairs touching the phantom are skipped (structural padding,
    NOT a Swiss-style bye).

    Home/away alternation: the fixed-seat pair (i == 0) flips every
    round so seat 0 does not accumulate all home slots; inner pairs
    (i > 0) orient by ``i % 2`` (pair-index parity), which keeps
    every team's home/away total within +/-1 for even n.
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
            # Inner pairs orient by pair-index parity (i % 2).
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
    mirror = [
        (rnd + rounds_in_leg, away, home)
        for (rnd, home, away) in first_leg
    ]
    return first_leg + mirror
```

- [ ] **Step 4: Run the pairing tests and verify they pass**

Run: `uv run pytest soccer/tests/test_round_robin_fixtures.py::TestBergerPairings -v`

Expected: all 7 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/fixtures/round_robin.py soccer/tests/test_round_robin_fixtures.py
git commit -F - <<'EOF'
feat(soccer): Berger pairings for round-robin (#20)

Pure-function algorithm with no DB writes — structural invariants
are testable in isolation before match materialisation lands.

- _berger_pairings_for_group(entries, *, rr_legs) returns
  (round_index, home, away) tuples
- Phantom padding for odd n; pairs touching the phantom are skipped
  (NOT is_bye=True)
- Home/away flips the fixed-seat pair every round and orients
  inner pairs by i % 2 parity, keeping every team within +/-1
  home/away balance for even n
- rr_legs=2 appends mirror rounds with swapped orientation
EOF
```

---

## Task 4: Materialise matches + freeze entries (single group, rr_legs=1)

**Files:**
- Modify: `soccer/fixtures/round_robin.py`
- Test: `soccer/tests/test_round_robin_fixtures.py`

Now the generator stops raising `NotImplementedError` and actually persists matches for the single-group case. Multi-group interleaving and mirror-leg behaviour are already exercised by Task 3's pairing tests; this task wires persistence through for the simplest shape first.

- [ ] **Step 1: Write failing persistence tests**

Append to `soccer/tests/test_round_robin_fixtures.py`:

```python
from django.utils import timezone

from core.models import StageEntry


@pytest.mark.django_db
class TestRoundRobinPersistence:
    def test_n_eq_4_creates_six_matches(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        matches = generate_round_robin(stage)
        assert len(matches) == 6
        assert Match.objects.filter(stage=stage).count() == 6
        # Every pair plays exactly once.
        seen = {
            frozenset({m.home_team_id, m.away_team_id})
            for m in Match.objects.filter(stage=stage)
        }
        assert len(seen) == 6

    def test_returned_matches_are_in_sequence_order(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        matches = generate_round_robin(stage)
        sequences = [m.sequence for m in matches]
        assert sequences == sorted(sequences)
        assert sequences == list(range(1, 7))

    def test_match_codes_are_auto_generated(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        matches = generate_round_robin(stage)
        for m in matches:
            assert m.code
            assert m.code.startswith(f"{stage.league.abbrev}#{stage.order}:")
            assert not m.is_bye

    def test_status_is_scheduled(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        matches = generate_round_robin(stage)
        for m in matches:
            assert m.status == Match.Status.SCHEDULED

    def test_group_is_copied_from_entry(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, group=7, seed=i + 1)
        matches = generate_round_robin(stage)
        for m in matches:
            assert m.group == 7

    def test_frozen_at_set_on_active_entries_only(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)
        # Add a withdrawn entry — must NOT be frozen.
        withdrawn = StageEntryFactory(stage=stage, seed=5)
        withdrawn.status = StageEntry.Status.WITHDRAWN
        withdrawn.save()
        before = timezone.now()
        generate_round_robin(stage)
        active = stage.entries.filter(status=StageEntry.Status.ACTIVE)
        for e in active:
            assert e.frozen_at is not None
            assert e.frozen_at >= before
        withdrawn.refresh_from_db()
        assert withdrawn.frozen_at is None

    def test_frozen_at_preserves_existing_timestamp(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        entries = [StageEntryFactory(stage=stage, seed=i + 1) for i in range(4)]
        # Pre-stamp one entry so the generator's filter skips it.
        pinned_time = timezone.now() - datetime.timedelta(days=1)
        StageEntry.objects.filter(pk=entries[0].pk).update(frozen_at=pinned_time)
        generate_round_robin(stage)
        entries[0].refresh_from_db()
        assert entries[0].frozen_at == pinned_time

    def test_n_eq_1_no_matches_but_stage_still_frozen(self, caplog):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        entry = StageEntryFactory(stage=stage, seed=1)
        with caplog.at_level("WARNING", logger="soccer.fixtures.round_robin"):
            matches = generate_round_robin(stage)
        assert matches == []
        assert Match.objects.filter(stage=stage).count() == 0
        entry.refresh_from_db()
        assert entry.frozen_at is not None
        assert any(
            "only 1 active entry" in rec.message for rec in caplog.records
        )

    def test_n_eq_2_legs_1_one_match(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)
        matches = generate_round_robin(stage)
        assert len(matches) == 1

    def test_n_eq_2_legs_2_two_matches_swapped(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=2)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)
        matches = generate_round_robin(stage)
        assert len(matches) == 2
        m1, m2 = matches
        assert (m1.home_team_id, m1.away_team_id) == (m2.away_team_id, m2.home_team_id)
        assert m1.code != m2.code
```

Add the missing `datetime` import at the top of the test file (after the existing imports):

```python
import datetime
```

- [ ] **Step 2: Run the tests and verify they fail**

Run: `uv run pytest soccer/tests/test_round_robin_fixtures.py::TestRoundRobinPersistence -v`

Expected: all fail with `NotImplementedError`.

- [ ] **Step 3: Implement persistence + freezing**

Replace the `raise NotImplementedError` at the end of `generate_round_robin` with:

```python
    matches = _build_and_save_matches(stage, config, groups, actor=actor)
    _freeze_active_entries(stage)
    return matches
```

Append these helpers to `soccer/fixtures/round_robin.py`:

```python
def _build_and_save_matches(stage, config, groups, *, actor):
    rr_legs = config.rr_legs
    created: list[Match] = []
    with transaction.atomic(), _maybe_set_actor(actor):
        # Sequence is stage-wide, emitted round-first across groups
        # (spec §7). Walk each group's pairings once, bucket by round,
        # then interleave.
        per_group_rounds: dict = {}
        for group_key, entries in groups.items():
            if len(entries) == 1:
                logger.warning(
                    "Stage %s group %s has only 1 active entry; "
                    "no matches generated.",
                    stage,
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
        # ``None`` sorts first; numeric groups after it. This matches
        # the interleaving example in the spec (§7).
        sorted_group_keys = sorted(
            per_group_rounds,
            key=lambda g: (0, 0) if g is None else (1, g),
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


def _freeze_active_entries(stage):
    stage.entries.filter(
        status=StageEntry.Status.ACTIVE,
        frozen_at__isnull=True,
    ).update(frozen_at=timezone.now())


class _NullContext:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _maybe_set_actor(actor):
    """Return a ``set_actor`` context when ``actor`` is truthy.

    Keeps the caller boilerplate flat (one ``with`` stack), and leaves
    auditlog attribution a no-op for programmatic / test paths."""
    if actor is None:
        return _NullContext()
    return set_actor(actor)
```

Note: `_freeze_active_entries` runs inside the `transaction.atomic()` block started by `_build_and_save_matches` because `_build_and_save_matches` is called first and returns before `_freeze_active_entries`. To actually wrap freezing in the same transaction, move the freeze call INSIDE the `with transaction.atomic()` block. Rewrite the tail of `generate_round_robin`:

```python
    with transaction.atomic(), _maybe_set_actor(actor):
        matches = _build_and_save_matches_inside_tx(stage, config, groups)
        _freeze_active_entries(stage)
    return matches
```

and drop the inner `transaction.atomic()` from `_build_and_save_matches`. Rename the persistence helper to `_build_and_save_matches_inside_tx` and remove the `actor=` argument from it (actor handling lives at the public entry now):

```python
def _build_and_save_matches_inside_tx(stage, config, groups):
    rr_legs = config.rr_legs
    created: list[Match] = []
    per_group_rounds: dict = {}
    for group_key, entries in groups.items():
        if len(entries) == 1:
            logger.warning(
                "Stage %s group %s has only 1 active entry; "
                "no matches generated.",
                stage,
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
    sorted_group_keys = sorted(
        per_group_rounds,
        key=lambda g: (0, 0) if g is None else (1, g),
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
```

Final `generate_round_robin` body should look like this:

```python
def generate_round_robin(stage, *, actor=None):
    _assert_stage_type_is_rr(stage)
    config = _assert_rr_config(stage)
    _assert_no_existing_matches(stage)
    groups = _active_entries_by_group(stage)
    _assert_all_groups_non_empty(stage, groups)

    with transaction.atomic(), _maybe_set_actor(actor):
        matches = _build_and_save_matches_inside_tx(stage, config, groups)
        _freeze_active_entries(stage)
    return matches
```

- [ ] **Step 4: Run the persistence tests and verify they pass**

Run: `uv run pytest soccer/tests/test_round_robin_fixtures.py::TestRoundRobinPersistence -v`

Expected: all 10 tests PASS.

- [ ] **Step 5: Run the full fixtures test module**

Run: `uv run pytest soccer/tests/test_round_robin_fixtures.py -v`

Expected: all tests (guards + pairings + persistence) pass.

- [ ] **Step 6: Commit**

```bash
git add soccer/fixtures/round_robin.py soccer/tests/test_round_robin_fixtures.py
git commit -F - <<'EOF'
feat(soccer): materialise round-robin matches + freeze entries (#20)

Wires the Berger output through Match.save() (not bulk_create, so the
_generate_code()/_validate() hooks fire) and sets frozen_at on the
stage's active StageEntry rows in the same transaction.atomic() block
as the match writes. Group-size-1 groups log a warning and produce
no matches but still count toward the stage-level freeze.

- Stage-wide sequence counter emitted round-first across groups per
  spec §7 (so scheduling can interleave rounds cleanly later)
- frozen_at stamp filtered on frozen_at IS NULL so re-runs (future
  auto-seed path) don't stomp older timestamps; withdrawn entries
  are left alone
- actor parameter plumbed through auditlog.context.set_actor for
  admin-initiated generation (null in tests / programmatic paths)
EOF
```

---

## Task 5: Multi-group sequence interleaving + atomicity + seed-ordering regression

**Files:**
- Test: `soccer/tests/test_round_robin_fixtures.py`

This task locks in the remaining §11 spec test coverage that wasn't exercised above: multi-group round-first interleaving, atomic rollback on mid-save failure, and the seed-ordering contract.

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_round_robin_fixtures.py`:

```python
from unittest import mock


@pytest.mark.django_db
class TestRoundRobinMultiGroup:
    def test_sequence_is_round_first_across_groups(self):
        """Stage with groups 1 (n=4 → 3 rounds) and 2 (n=6 → 5 rounds),
        rr_legs=1. Spec §7 interleaving table: group-1 round 0, then
        group-2 round 0, then group-1 round 1, ... When group 1 is
        exhausted, remaining rounds carry only group-2 matches."""
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, group=1, seed=i + 1)
        for i in range(6):
            StageEntryFactory(stage=stage, group=2, seed=i + 1)

        matches = generate_round_robin(stage)
        # 3 × 2 = 6 group-1 matches + 5 × 3 = 15 group-2 matches = 21
        assert len(matches) == 21
        # First two sequences belong to group 1 (round 0), next three
        # to group 2 (round 0), then group 1 round 1 again, etc.
        expected_groups = (
            [1, 1, 2, 2, 2]   # round 0: group 1 (2) + group 2 (3)
            + [1, 1, 2, 2, 2]  # round 1
            + [1, 1, 2, 2, 2]  # round 2 — last for group 1
            + [2, 2, 2]        # round 3 — only group 2 remains
            + [2, 2, 2]        # round 4
        )
        assert [m.group for m in matches] == expected_groups

    def test_ungrouped_stage_treated_as_single_group(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, group=None, seed=i + 1)
        matches = generate_round_robin(stage)
        assert len(matches) == 6
        for m in matches:
            assert m.group is None


@pytest.mark.django_db
class TestRoundRobinAtomicity:
    def test_mid_save_failure_rolls_back_everything(self):
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)

        real_save = Match.save
        call_counter = {"n": 0}

        def flaky_save(self, *args, **kwargs):
            call_counter["n"] += 1
            if call_counter["n"] == 3:
                raise RuntimeError("simulated mid-save failure")
            return real_save(self, *args, **kwargs)

        with mock.patch.object(Match, "save", flaky_save):
            with pytest.raises(RuntimeError, match="simulated"):
                generate_round_robin(stage)

        assert Match.objects.filter(stage=stage).count() == 0
        for e in stage.entries.all():
            assert e.frozen_at is None


@pytest.mark.django_db
class TestRoundRobinSeedOrdering:
    def test_round_zero_pairs_top_seed_vs_bottom_seed(self):
        """Berger round 0 pairs seats[0] with seats[-1] (fixed vs
        last). With seeds 1..4 the top-seed entry (seed=1) plays the
        bottom-seed entry (seed=4) in round 0 — independent of the
        insertion-order id — proving the seed-first ordering."""
        stage = StageFactory()
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        # Insert seeds in reverse order so id order != seed order.
        e4 = StageEntryFactory(stage=stage, seed=4)
        e3 = StageEntryFactory(stage=stage, seed=3)
        e2 = StageEntryFactory(stage=stage, seed=2)
        e1 = StageEntryFactory(stage=stage, seed=1)

        generate_round_robin(stage)
        # Round 0 yields two matches (sequences 1 and 2) — one of them
        # must be seed=1 vs seed=4.
        first_two = list(Match.objects.filter(stage=stage).order_by("sequence")[:2])
        top_bottom = frozenset({e1.team_id, e4.team_id})
        pairings = {
            frozenset({m.home_team_id, m.away_team_id}) for m in first_two
        }
        assert top_bottom in pairings
```

- [ ] **Step 2: Run the tests and verify they pass immediately**

Run: `uv run pytest soccer/tests/test_round_robin_fixtures.py::TestRoundRobinMultiGroup soccer/tests/test_round_robin_fixtures.py::TestRoundRobinAtomicity soccer/tests/test_round_robin_fixtures.py::TestRoundRobinSeedOrdering -v`

Expected: all PASS on the first run — the implementation in Task 4 already covers these behaviours; this task is the regression net.

If any test fails, the expectation is that the test exposes a real defect in Task 4. Fix the implementation (not the test) before proceeding.

- [ ] **Step 3: Run the full suite**

Run: `uv run pytest soccer/tests/test_round_robin_fixtures.py -v`

Expected: every test in the module passes.

- [ ] **Step 4: Run a broader regression sweep**

Run: `uv run pytest -x`

Expected: the entire project test suite passes (the generator is additive and shouldn't disturb anything).

- [ ] **Step 5: Commit**

```bash
git add soccer/tests/test_round_robin_fixtures.py
git commit -F - <<'EOF'
test(soccer): pin multi-group interleaving + atomicity + seed order (#20)

These cases weren't exercised by the single-group persistence tests
but are called out in the spec's acceptance list. They act as a
regression net against future edits to _build_and_save_matches_inside_tx
sneaking in group-first sequencing or partial-rollback bugs.

- Multi-group (sizes 4 and 6) with the full expected group-per-
  sequence vector; covers the "group 1 exhausted, group 2 continues"
  tail
- Ungrouped stage treated as a single implicit group keyed by None
- Atomic rollback on a mid-save RuntimeError: zero Match rows land
  AND no StageEntry.frozen_at was set
- Seed-first ordering proved by inserting entries in reverse seed
  order and checking round 0's pairings
EOF
```

---

## Task 6: Changelog + docs round-trip

**Files:**
- Create: `docs/superpowers/changelogs/2026-04-20-round-robin-fixtures.md`

- [ ] **Step 1: Verify the changelog directory convention**

Run: `uv run ls docs/superpowers/ 2>/dev/null`

Expected: lists at least `specs/` and `plans/`. If a `changelogs/` directory already exists, use it. If not, skip this task — the project may use commit-history-only changelogs (check what #18 and #19 did: `git log --oneline --grep="changelog"`). If no changelog convention is evident, skip this task entirely and close the PR without it.

- [ ] **Step 2 (conditional): Write the changelog**

Only if the project uses `docs/superpowers/changelogs/`:

```markdown
# Round Robin fixture generator — landed

Implements #20 per spec `2026-04-20-round-robin-fixtures-design.md`.

## Scope

- `soccer.fixtures.generate_round_robin(stage, *, actor=None)` — public entry.
- `soccer.fixtures.FixtureGenerationError` — shared base for Swiss/SE later.

## Behaviour

- Berger tables; phantom pad for odd `n` (NOT `is_bye=True`).
- `rr_legs=2` mirror rounds appended with home/away swapped.
- Group size 1 → 0 matches + `logger.warning`.
- Group size 0 (declared but all withdrawn) → `FixtureGenerationError`.
- First run sets `StageEntry.frozen_at` on active entries only.
- Re-run on a stage with existing matches → `FixtureGenerationError`.

## Not in scope (later issues)

- Admin button / host UI banner (follow-up UI issue).
- Auto-seed from source stage (#25).
- Swiss (#22), Single Elim (#23).
- Re-run / unfreeze workflow.
```

- [ ] **Step 3: Commit (if written)**

```bash
git add docs/superpowers/changelogs/2026-04-20-round-robin-fixtures.md
git commit -F - <<'EOF'
docs(soccer): changelog for Round Robin fixture generator (#20)
EOF
```

---

## Self-review notes

- **Spec coverage:** Every §11 test in the spec maps to a task step — guards (§4) → Task 2; Berger pairings + home/away balance + phantom (§6) → Task 3; persistence + frozen_at + n=1 warning + group copy (§8–§10) → Task 4; multi-group interleaving + atomicity + seed ordering → Task 5.
- **Placeholder scan:** No TBD/TODO. The one conditional task (changelog) has an explicit "check, then decide" gate with a clear skip condition.
- **Type consistency:** `generate_round_robin` signature is stable from Task 1 through Task 5. `_berger_pairings_for_group(entries, *, rr_legs)` returns `(round_index, home_entry, away_entry)` tuples in Task 3 and the persistence walker in Task 4 unpacks exactly that shape. `per_group_rounds` is a `dict[group_key, dict[round_index, list[(home_entry, away_entry)]]]` in Task 4 and is the only data structure crossing helpers.
- **Import consistency:** `StageEntry` is imported from `core.models` in both `round_robin.py` and the tests, matching how the rest of the soccer package imports it.
- **Transaction shape:** `transaction.atomic()` + `_maybe_set_actor(actor)` wraps BOTH `_build_and_save_matches_inside_tx` and `_freeze_active_entries` — Task 4 Step 3 explicitly corrects the intermediate shape that had the atomic block inside the persistence helper. Task 5's atomicity test proves the correction.

**Orientation-rule correction (post-implementation):** The original
plan prescribed `(round_index + i) % 2` for inner-pair home/away
flipping. Verification at n=6 produced a 5-home/0-away skew for one
team because `round_index` and `i` are correlated through the
rotation cycle. The shipped implementation uses `i % 2` for inner
pairs (fixed-seat pair still flips per round). See commit 9b421b6
and its code-quality review for the trace.
