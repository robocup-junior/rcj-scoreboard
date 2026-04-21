# Swiss Fixture Generator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the Swiss fixture generator for issue #22 — per-round generation, bye-first ordering, constrained backtracking, hard no-rematch invariant — plus the generic `core.StageRound` model that backs per-round identity.

**Architecture:** Adds `core.StageRound` (a league-agnostic "round K of stage S" row) and a nullable `soccer.Match.stage_round` FK. The generator (`soccer/fixtures/swiss.py:generate_swiss_round`) mirrors the round-robin generator's pattern: lock stage, guard, generate one round, persist inside a single transaction. Pairing uses deterministic DFS nearest-rank-first backtracking against a played-pairs set; a dead end raises `FixtureGenerationError` — there is no silent rematch fallback.

**Tech Stack:** Django 5, PostgreSQL (SQLite in tests), pytest-django, factory-boy, django-auditlog.

**Spec:** `docs/superpowers/specs/2026-04-21-swiss-fixture-generator-design.md`

---

## File map

**Create:**
- `core/migrations/0010_stageround.py` — new `StageRound` table + constraints.
- `soccer/migrations/0016_match_stage_round.py` — nullable FK on Match.
- `soccer/fixtures/swiss.py` — generator + DFS pairing + guards.
- `soccer/tests/test_swiss_fixtures.py` — the full test suite.

**Modify:**
- `core/models.py` — add `StageRound` model + auditlog registration.
- `core/tests/factories.py` — add `StageRoundFactory`.
- `soccer/models.py` — add `Match.stage_round` FK; add validation rule in `_record_fk_invariants`.
- `soccer/fixtures/__init__.py` — export `generate_swiss_round`.
- `soccer/tests/test_match_models.py` — add `stage_round` validation tests.

---

## Task 1: Add `core.StageRound` model

**Files:**
- Modify: `core/models.py` (add class before the auditlog registration block at line 627; add `auditlog.register(StageRound)` after line 633)
- Create: `core/migrations/0010_stageround.py`
- Test: `core/tests/test_stageround.py` (new file)

- [ ] **Step 1: Write the failing model tests**

Create `core/tests/test_stageround.py`:

```python
"""Tests for core.StageRound model."""

from django.db import IntegrityError
from django.db.models.deletion import ProtectedError

import pytest

from core.models import StageRound
from core.tests.factories import StageFactory


@pytest.mark.django_db
class TestStageRound:
    def test_create_minimal(self):
        stage = StageFactory()
        r = StageRound.objects.create(stage=stage, index=1)
        assert r.pk is not None
        assert r.created_at is not None
        assert str(r) == f"{stage} round 1"

    def test_unique_stage_index(self):
        stage = StageFactory()
        StageRound.objects.create(stage=stage, index=1)
        with pytest.raises(IntegrityError):
            StageRound.objects.create(stage=stage, index=1)

    def test_index_positive_constraint(self):
        stage = StageFactory()
        with pytest.raises(IntegrityError):
            StageRound.objects.create(stage=stage, index=0)

    def test_cascade_delete_from_stage(self):
        """Deleting the Stage cascades to StageRound (no referenced
        matches yet — the PROTECT on Match.stage_round is a separate
        concern, tested elsewhere)."""
        stage = StageFactory()
        StageRound.objects.create(stage=stage, index=1)
        stage.delete()
        assert StageRound.objects.count() == 0

    def test_ordering(self):
        stage = StageFactory()
        r3 = StageRound.objects.create(stage=stage, index=3)
        r1 = StageRound.objects.create(stage=stage, index=1)
        r2 = StageRound.objects.create(stage=stage, index=2)
        assert list(StageRound.objects.filter(stage=stage)) == [r1, r2, r3]

    def test_reverse_relation_name(self):
        stage = StageFactory()
        r1 = StageRound.objects.create(stage=stage, index=1)
        r2 = StageRound.objects.create(stage=stage, index=2)
        assert list(stage.stage_rounds.all()) == [r1, r2]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest core/tests/test_stageround.py -v`

Expected: All tests fail with `ImportError: cannot import name 'StageRound' from 'core.models'`.

- [ ] **Step 3: Add `StageRound` model to `core/models.py`**

Insert this class BEFORE the `from auditlog.registry import auditlog` line (around line 627), after the last class definition in the file. Use `grep -n "^class " core/models.py` to locate the last class.

```python
class StageRound(models.Model):
    """One round of a bracketed/structured stage.

    Generic across league types: any stage whose matches group naturally
    into rounds (Swiss, Single Elimination, and — in the future —
    Round-Robin with a persisted round index) can reference a
    ``StageRound`` via ``Match.stage_round``. Swiss (#22) is the first
    consumer; RR/SE leave ``stage_round`` null for now.

    Rows are created by fixture generators (never by hand) and held as
    durable audit objects (``Match.stage_round`` uses ``on_delete=PROTECT``
    so a round cannot be dropped while its matches exist).
    """

    stage = models.ForeignKey(
        Stage,
        on_delete=models.CASCADE,
        related_name="stage_rounds",
    )
    index = models.PositiveIntegerField(
        help_text="1-based round index within the stage.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["stage", "index"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "index"],
                name="core_stageround_stage_index_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(index__gte=1),
                name="core_stageround_index_positive",
            ),
        ]

    def __str__(self):
        return f"{self.stage} round {self.index}"
```

- [ ] **Step 4: Register StageRound with auditlog**

In `core/models.py`, after the existing `auditlog.register(StageEntry)` line (around line 633), add:

```python
auditlog.register(StageRound)
```

- [ ] **Step 5: Generate the migration**

Run: `uv run python manage.py makemigrations core --name stageround`

Expected: creates `core/migrations/0010_stageround.py` with a `CreateModel` operation for `StageRound`.

- [ ] **Step 6: Verify the migration applies**

Run: `uv run python manage.py migrate core`

Expected: `Applying core.0010_stageround... OK`.

- [ ] **Step 7: Run the tests to verify they pass**

Run: `uv run pytest core/tests/test_stageround.py -v`

Expected: All 6 tests pass.

- [ ] **Step 8: Commit**

```bash
git add core/models.py core/migrations/0010_stageround.py core/tests/test_stageround.py
git commit -F - <<'EOF'
feat(core): add StageRound model

Previously there was no persisted concept of a "round" for a stage;
match grouping was implicit in ``sequence`` (RR) or absent (Swiss).
This commit adds ``core.StageRound(stage, index, created_at)`` so
Swiss fixture generation (#22) can give each round first-class
identity.

- Add StageRound model with UniqueConstraint(stage, index) and
  CHECK(index >= 1)
- Register with auditlog for per-round audit trail
- League-agnostic: lives in core alongside Stage; soccer.Match will
  reference it via a nullable FK (next commit)
EOF
```

---

## Task 2: Add `StageRoundFactory`

**Files:**
- Modify: `core/tests/factories.py`

- [ ] **Step 1: Add the factory**

Append to `core/tests/factories.py`:

```python
class StageRoundFactory(factory.django.DjangoModelFactory):
    """Creates a StageRound with a sequential index per stage.

    Callers that want a specific index should pass ``index=`` explicitly.
    """

    class Meta:
        model = "core.StageRound"

    stage = factory.SubFactory(StageFactory)
    index = factory.Sequence(lambda n: n + 1)
```

- [ ] **Step 2: Smoke-test the factory**

Run: `uv run python -c "
import django, os
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'rcj_scoreboard.settings')
django.setup()
from core.tests.factories import StageRoundFactory
print('factory imports OK')
"`

Expected: `factory imports OK`.

- [ ] **Step 3: Commit**

```bash
git add core/tests/factories.py
git commit -F - <<'EOF'
test(core): add StageRoundFactory

Used by soccer fixture tests (next commit) and any future test that
needs a StageRound without caring about the specific (stage, index)
combination.
EOF
```

---

## Task 3: Add `Match.stage_round` FK + validation

**Files:**
- Modify: `soccer/models.py` (add field on `Match`, ~line 392-ish; add validation in `_record_fk_invariants`)
- Create: `soccer/migrations/0016_match_stage_round.py`
- Modify: `soccer/tests/test_match_models.py` (add validation tests)

- [ ] **Step 1: Write the failing validation tests**

Append to `soccer/tests/test_match_models.py`:

```python
# --- Match.stage_round invariants (spec 2026-04-21-swiss) ---


@pytest.mark.django_db
class TestMatchStageRoundInvariants:
    def _rr_stage(self):
        from core.tests.factories import StageFactory

        return StageFactory(stage_type="round_robin")

    def _swiss_stage(self):
        from core.tests.factories import StageFactory

        return StageFactory(stage_type="swiss")

    def test_swiss_match_requires_stage_round(self):
        """A Swiss-stage Match with stage_round=None is rejected by
        clean() and save() (Python-only rule — bulk paths bypass, same
        escape-hatch posture as the rest of Match._validation_errors)."""
        from core.tests.factories import TeamFactory

        from soccer.models import Match

        stage = self._swiss_stage()
        home = TeamFactory(league=stage.league)
        away = TeamFactory(league=stage.league)
        m = Match(
            stage=stage, sequence=1, home_team=home, away_team=away,
            status=Match.Status.SCHEDULED,
        )
        with pytest.raises(ValidationError, match="stage_round"):
            m.save()

    def test_non_swiss_match_forbids_stage_round(self):
        """An RR-stage Match with stage_round set is rejected so rounds
        for non-Swiss stages stay implicit until a backfill ships."""
        from core.models import StageRound
        from core.tests.factories import TeamFactory

        from soccer.models import Match

        stage = self._rr_stage()
        other_stage = self._swiss_stage()
        round_ = StageRound.objects.create(stage=other_stage, index=1)
        home = TeamFactory(league=stage.league)
        away = TeamFactory(league=stage.league)
        m = Match(
            stage=stage, sequence=1, home_team=home, away_team=away,
            status=Match.Status.SCHEDULED, stage_round=round_,
        )
        with pytest.raises(ValidationError, match="stage_round"):
            m.save()

    def test_stage_round_stage_must_match_match_stage(self):
        """Swiss match whose stage_round belongs to a different stage
        is rejected — prevents cross-stage contamination."""
        from core.models import StageRound
        from core.tests.factories import TeamFactory

        from soccer.models import Match

        stage_a = self._swiss_stage()
        stage_b = self._swiss_stage()
        round_ = StageRound.objects.create(stage=stage_b, index=1)
        home = TeamFactory(league=stage_a.league)
        away = TeamFactory(league=stage_a.league)
        m = Match(
            stage=stage_a, sequence=1, home_team=home, away_team=away,
            status=Match.Status.SCHEDULED, stage_round=round_,
        )
        with pytest.raises(ValidationError, match="stage_round"):
            m.save()

    def test_swiss_match_with_matching_stage_round_saves(self):
        from core.models import StageRound
        from core.tests.factories import TeamFactory

        from soccer.models import Match
        from soccer.tests.factories import SoccerStageConfigFactory

        stage = self._swiss_stage()
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        round_ = StageRound.objects.create(stage=stage, index=1)
        home = TeamFactory(league=stage.league)
        away = TeamFactory(league=stage.league)
        m = Match(
            stage=stage, sequence=1, home_team=home, away_team=away,
            status=Match.Status.SCHEDULED, stage_round=round_,
        )
        m.save()
        m.refresh_from_db()
        assert m.stage_round_id == round_.pk
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_match_models.py::TestMatchStageRoundInvariants -v`

Expected: All 4 tests fail with `AttributeError: 'Match' object has no attribute 'stage_round'` or similar.

- [ ] **Step 3: Add the `stage_round` FK to `Match`**

In `soccer/models.py`, locate the `Match` class. After the existing field declarations (after `referees = models.ManyToManyField(...)` around line 433-438), before `version = models.PositiveIntegerField(default=0)`, add:

```python
    stage_round = models.ForeignKey(
        "core.StageRound",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="matches",
        help_text=(
            "Swiss-only (v1): which round this match belongs to. "
            "Round-robin and single-elim leave this null."
        ),
    )
```

- [ ] **Step 4: Add the validation branch**

In `soccer/models.py`, locate `_record_fk_invariants` (around line 912). Add a new private method `_record_stage_round_invariants` and call it from `_validation_errors`.

First, in `_validation_errors` (around line 711), add one more line:

```python
    def _validation_errors(self):
        errors: dict[str, list[str]] = {}
        self._record_state_machine_errors(errors)
        self._record_invariant_errors(errors)
        self._record_fk_invariants(errors)
        self._record_stage_round_invariants(errors)  # NEW
        self._record_code_uniqueness(errors)
        return errors
```

Then add the method immediately after `_record_fk_invariants`:

```python
    def _record_stage_round_invariants(self, errors):
        """Enforce spec 2026-04-21-swiss §Match validation:

        - Swiss stage ⇒ stage_round required.
        - Non-Swiss stage ⇒ stage_round must be null.
        - stage_round.stage_id must match self.stage_id.

        Python-only (no DB CheckConstraint) because the rules cross
        ``stage.stage_type`` on a joined table. Bulk paths (``QuerySet
        .update``, raw SQL) can bypass — same operator-owned escape
        hatch as the rest of ``_validation_errors``.
        """
        if not self._has_stage():
            return
        try:
            stage = self.stage
        except Stage.DoesNotExist:
            return
        is_swiss = stage.stage_type == "swiss"
        if is_swiss and self.stage_round_id is None:
            self._add_error(
                errors,
                "stage_round",
                "Swiss matches must reference a stage_round.",
            )
            return
        if not is_swiss and self.stage_round_id is not None:
            self._add_error(
                errors,
                "stage_round",
                (
                    f"stage_round must be null for stage_type="
                    f"{stage.stage_type!r}; only Swiss populates it."
                ),
            )
            return
        if self.stage_round_id is not None:
            try:
                round_ = self.stage_round
            except models.ObjectDoesNotExist:
                return
            if round_.stage_id != self.stage_id:
                self._add_error(
                    errors,
                    "stage_round",
                    "stage_round must belong to the same stage as the match.",
                )
```

(`models.ObjectDoesNotExist` is the base class for all DoesNotExist exceptions; `from django.db import models` is already imported at the top of the file.)

- [ ] **Step 5: Generate the migration**

Run: `uv run python manage.py makemigrations soccer --name match_stage_round`

Expected: creates `soccer/migrations/0016_match_stage_round.py` with an `AddField` operation adding `stage_round` to `Match`.

- [ ] **Step 6: Verify the migration applies**

Run: `uv run python manage.py migrate soccer`

Expected: `Applying soccer.0016_match_stage_round... OK`.

- [ ] **Step 7: Run the validation tests**

Run: `uv run pytest soccer/tests/test_match_models.py::TestMatchStageRoundInvariants -v`

Expected: All 4 tests pass.

- [ ] **Step 8: Run the full Match test suite to catch regressions**

Run: `uv run pytest soccer/tests/test_match_models.py -v`

Expected: All pre-existing tests still pass (the new FK is nullable, so no prior assumption breaks).

- [ ] **Step 9: Commit**

```bash
git add soccer/models.py soccer/migrations/0016_match_stage_round.py soccer/tests/test_match_models.py
git commit -F - <<'EOF'
feat(soccer): add Match.stage_round FK with validation

Previously Match had no explicit round identifier; RR encoded rounds
implicitly via ``sequence`` and Swiss didn't exist yet. This commit
adds a nullable ``stage_round`` FK to ``core.StageRound`` so Swiss
matches (#22) can reference their round as a first-class object.

- Add ``Match.stage_round = FK(StageRound, null=True, on_delete=PROTECT)``;
  PROTECT keeps rounds as durable audit objects
- Add ``_record_stage_round_invariants`` to ``_validation_errors``:
  Swiss stage ⇒ stage_round required; non-Swiss ⇒ stage_round null;
  stage_round.stage must match match.stage
- Migration adds the column nullable so existing RR rows are untouched
EOF
```

---

## Task 4: Generator skeleton + guards

**Files:**
- Create: `soccer/fixtures/swiss.py`
- Modify: `soccer/fixtures/__init__.py`
- Create: `soccer/tests/test_swiss_fixtures.py`

- [ ] **Step 1: Write guard tests**

Create `soccer/tests/test_swiss_fixtures.py`:

```python
"""Tests for the Swiss fixture generator (#22).

Mirrors the structure of ``test_round_robin_fixtures.py``.
"""

import pytest
from django.core.exceptions import ValidationError

from core.models import StageEntry, StageRound
from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_swiss_round
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def _swiss_stage(*, n, swiss_rounds=3):
    """Build a Swiss stage with ``n`` active entries seeded 1..n."""
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    SoccerStageConfigFactory(stage=stage, swiss_rounds=swiss_rounds)
    entries = [StageEntryFactory(stage=stage, seed=i + 1) for i in range(n)]
    return stage, entries


@pytest.mark.django_db
class TestSwissGuards:
    def test_refuses_non_swiss_stage(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        with pytest.raises(FixtureGenerationError, match="not a Swiss"):
            generate_swiss_round(stage)

    def test_refuses_missing_config(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        # No SoccerStageConfigFactory call — config missing.
        with pytest.raises(FixtureGenerationError, match="no SoccerStageConfig"):
            generate_swiss_round(stage)

    def test_refuses_swiss_rounds_unset(self):
        """Round-trip through raw .update() to strip swiss_rounds while
        keeping the exactly-one-type-field CheckConstraint satisfied."""
        from soccer.models import SoccerStageConfig

        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        config = SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        SoccerStageConfig.objects.filter(pk=config.pk).update(
            swiss_rounds=None, rr_legs=1,
        )
        stage = type(stage).objects.get(pk=stage.pk)
        with pytest.raises(FixtureGenerationError, match="no swiss_rounds"):
            generate_swiss_round(stage)

    def test_refuses_n_lt_2(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
        StageEntryFactory(stage=stage, seed=1)
        with pytest.raises(FixtureGenerationError, match="at least 2"):
            generate_swiss_round(stage)

    def test_refuses_when_at_max_rounds(self):
        """Already generated swiss_rounds rounds → refuse."""
        stage, _ = _swiss_stage(n=4, swiss_rounds=1)
        generate_swiss_round(stage)
        with pytest.raises(FixtureGenerationError, match="configured maximum"):
            generate_swiss_round(stage)

    def test_refuses_when_previous_round_incomplete(self):
        """Previous round has a SCHEDULED match → refuse."""
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        generate_swiss_round(stage)
        with pytest.raises(FixtureGenerationError, match="unplayed match"):
            generate_swiss_round(stage)

    def test_fixture_generation_error_is_validation_error(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage, rr_legs=1)
        with pytest.raises(ValidationError):
            generate_swiss_round(stage)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestSwissGuards -v`

Expected: All tests fail with `ImportError: cannot import name 'generate_swiss_round' from 'soccer.fixtures'`.

- [ ] **Step 3: Create `soccer/fixtures/swiss.py` with guards only**

Create `soccer/fixtures/swiss.py`:

```python
"""Swiss fixture generator — spec §7.2, issue #22.

Generates one round at a time: standings → bye (odd N) → DFS-paired
remainder. The hard no-rematch invariant is enforced by the played-pairs
set; a dead end raises ``FixtureGenerationError`` — there is no silent
rematch fallback.

See ``docs/superpowers/specs/2026-04-21-swiss-fixture-generator-design.md``.
"""

from __future__ import annotations

import logging

from django.db import transaction

from core.models import Stage, StageEntry, StageRound
from soccer.fixtures.common import actor_context, freeze_active_entries
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SWISS, Match

logger = logging.getLogger(__name__)


def generate_swiss_round(stage, *, actor=None) -> StageRound:
    """Generate the next Swiss round for ``stage``.

    See the design doc for the full flow. All reads and writes happen
    inside a single ``transaction.atomic()`` block that starts with a
    row-level lock on the ``Stage``; concurrent generators serialise.

    Returns the freshly-created ``StageRound``. Raises
    ``FixtureGenerationError`` on any guard failure or when the round
    cannot be paired without rematches (hard no-rematch invariant).
    """
    with transaction.atomic(), actor_context(actor):
        locked_stage = (
            Stage.objects.select_for_update()
            .select_related("soccer_config", "league")
            .get(pk=stage.pk)
        )
        _assert_stage_type_is_swiss(locked_stage)
        config = _assert_swiss_config(locked_stage)
        next_index = _assert_under_max_rounds(locked_stage, config)
        _assert_previous_round_complete(locked_stage, next_index)
        _assert_enough_active_entries(locked_stage)

        # Next tasks will add: standings → bye → DFS pairing → persist.
        raise FixtureGenerationError(
            f"Swiss generator for stage {locked_stage.name!r} "
            f"round {next_index}: not yet implemented."
        )


def _assert_stage_type_is_swiss(stage):
    if stage.stage_type != STAGE_TYPE_SWISS:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a Swiss stage (stage_type={stage.stage_type!r})."
        )


def _assert_swiss_config(stage):
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    if config.swiss_rounds is None:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has no swiss_rounds value "
            f"despite stage_type=swiss — the row bypassed clean() "
            f"(check for a stray .update() that set rr_legs or "
            f"se_bracket_size on this row)."
        )
    return config


def _assert_under_max_rounds(stage, config):
    """Return the 1-based index of the round about to be generated.

    Raises if the stage already has ``swiss_rounds`` rounds.
    """
    last = (
        StageRound.objects.filter(stage=stage)
        .order_by("-index")
        .values_list("index", flat=True)
        .first()
    )
    next_index = (last or 0) + 1
    if next_index > config.swiss_rounds:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {config.swiss_rounds} "
            f"round(s) generated (the configured maximum)."
        )
    return next_index


def _assert_previous_round_complete(stage, next_index):
    """Refuse if any match in the most recent round is still SCHEDULED.

    Acceptable prior-round statuses: completed / forfeited /
    withdrawn_forfeit / cancelled.
    """
    if next_index <= 1:
        return
    prev = StageRound.objects.filter(stage=stage, index=next_index - 1).first()
    if prev is None:
        return
    unplayed = prev.matches.filter(status=Match.Status.SCHEDULED).count()
    if unplayed:
        raise FixtureGenerationError(
            f"Cannot generate round {next_index}: round {next_index - 1} "
            f"has {unplayed} unplayed match(es). Finish (or cancel) them first."
        )


def _assert_enough_active_entries(stage):
    n = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
    if n < 2:
        raise FixtureGenerationError(
            f"Swiss needs at least 2 active entries, stage has {n}."
        )
```

- [ ] **Step 4: Export the generator**

Edit `soccer/fixtures/__init__.py`:

```python
"""Fixture generators — soccer.

Public surface:

- ``generate_round_robin`` (spec §7.1, issue #20)
- ``generate_swiss_round`` (spec §7.2, issue #22)
- ``FixtureGenerationError`` (shared base)
"""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.round_robin import generate_round_robin
from soccer.fixtures.swiss import generate_swiss_round

__all__ = [
    "FixtureGenerationError",
    "generate_round_robin",
    "generate_swiss_round",
]
```

- [ ] **Step 5: Run the guard tests**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestSwissGuards -v`

Expected: 5 of 7 tests pass. Two tests fail (`test_refuses_when_at_max_rounds` and `test_refuses_when_previous_round_incomplete`) because the generator raises "not yet implemented" before creating a StageRound they can use to set up the "already at max rounds" / "previous round incomplete" state.

Mark this as expected for now — those two tests will start passing after Task 6 lands the real persistence path. Skip them temporarily with a marker:

In `soccer/tests/test_swiss_fixtures.py`, mark the two tests with `@pytest.mark.skip(reason="waiting on Task 6 persistence path")`:

```python
    @pytest.mark.skip(reason="waiting on Task 6 persistence path")
    def test_refuses_when_at_max_rounds(self):
        ...
    @pytest.mark.skip(reason="waiting on Task 6 persistence path")
    def test_refuses_when_previous_round_incomplete(self):
        ...
```

Re-run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestSwissGuards -v`

Expected: 5 pass, 2 skipped.

- [ ] **Step 6: Commit**

```bash
git add soccer/fixtures/swiss.py soccer/fixtures/__init__.py soccer/tests/test_swiss_fixtures.py
git commit -F - <<'EOF'
feat(soccer): add Swiss fixture generator skeleton + guards

Previously soccer/fixtures/ exposed only the RR generator. This
commit introduces ``generate_swiss_round(stage, *, actor=None)`` with
the full guard stack in place; the pairing + persistence path lands
in follow-up commits.

- Add soccer/fixtures/swiss.py with stage-type, config, round-cap,
  previous-round-complete, and N>=2 guards
- Each guard raises FixtureGenerationError with a host-readable
  message; subclass of ValidationError so admin-form callers catch it
- Export generate_swiss_round from soccer.fixtures
- Add TestSwissGuards covering the guard surface (two tests skip
  pending Task 6 persistence)
EOF
```

---

## Task 5: Pairing + bye selection (pure functions, in-memory tests)

**Files:**
- Modify: `soccer/fixtures/swiss.py` (add pure helper functions)
- Modify: `soccer/tests/test_swiss_fixtures.py` (add pure-function tests)

- [ ] **Step 1: Write pure-function tests**

Append to `soccer/tests/test_swiss_fixtures.py`:

```python
# ---- pure helpers ----


class _FakeTeam:
    """Stand-in for a team with a pk, used in pure-function tests so
    the DFS pairer can be exercised without a DB round-trip."""

    def __init__(self, pk, name):
        self.pk = pk
        self.name = name

    def __repr__(self):
        return f"<_FakeTeam pk={self.pk} {self.name}>"


class TestDfsPair:
    def test_empty(self):
        from soccer.fixtures.swiss import _dfs_pair

        assert _dfs_pair([], set()) == []

    def test_two_teams_no_prior(self):
        from soccer.fixtures.swiss import _dfs_pair

        a = _FakeTeam(1, "A")
        b = _FakeTeam(2, "B")
        assert _dfs_pair([a, b], set()) == [(a, b)]

    def test_two_teams_already_played_returns_none(self):
        from soccer.fixtures.swiss import _dfs_pair

        a = _FakeTeam(1, "A")
        b = _FakeTeam(2, "B")
        played = {frozenset({1, 2})}
        assert _dfs_pair([a, b], played) is None

    def test_four_teams_nearest_rank_first(self):
        from soccer.fixtures.swiss import _dfs_pair

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(4)]
        # No prior matches — top team pairs with #2 (nearest rank).
        assert _dfs_pair(list(t), set()) == [(t[0], t[1]), (t[2], t[3])]

    def test_four_teams_backtracks_when_top_pair_played(self):
        """Top (rank 0) already played #2 (rank 1) → DFS tries rank 2
        → if that succeeds the remainder is (#2, #4)."""
        from soccer.fixtures.swiss import _dfs_pair

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(4)]
        played = {frozenset({1, 2})}
        assert _dfs_pair(list(t), played) == [(t[0], t[2]), (t[1], t[3])]

    def test_six_teams_all_rank0_opponents_blocked(self):
        """Rank 0 has played #2 and #3 → pairs with #4. Remaining:
        [#2, #3, #5, #6] → (#2,#3),(#5,#6) if those haven't played."""
        from soccer.fixtures.swiss import _dfs_pair

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(6)]
        played = {frozenset({1, 2}), frozenset({1, 3})}
        assert _dfs_pair(list(t), played) == [
            (t[0], t[3]),
            (t[1], t[2]),
            (t[4], t[5]),
        ]

    def test_no_rematch_free_solution_returns_none(self):
        """N=4: after 3 rounds every pair has played — the 4th round
        cannot be paired without rematches."""
        from soccer.fixtures.swiss import _dfs_pair

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(4)]
        played = {
            frozenset({1, 2}), frozenset({3, 4}),
            frozenset({1, 3}), frozenset({2, 4}),
            frozenset({1, 4}), frozenset({2, 3}),
        }
        assert _dfs_pair(list(t), played) is None


class TestSelectBye:
    def test_no_prior_byes_picks_lowest_rank(self):
        from soccer.fixtures.swiss import _select_bye

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(5)]
        # active_ranked is highest-rank-first (spec convention).
        # Lowest-ranked = last element.
        picked = _select_bye(t, prior_bye_team_ids=set())
        assert picked is t[-1]

    def test_skips_team_with_prior_bye(self):
        from soccer.fixtures.swiss import _select_bye

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(5)]
        picked = _select_bye(t, prior_bye_team_ids={t[-1].pk})
        assert picked is t[-2]

    def test_returns_none_when_all_had_byes(self):
        from soccer.fixtures.swiss import _select_bye

        t = [_FakeTeam(i + 1, f"T{i + 1}") for i in range(3)]
        picked = _select_bye(t, prior_bye_team_ids={x.pk for x in t})
        assert picked is None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestDfsPair soccer/tests/test_swiss_fixtures.py::TestSelectBye -v`

Expected: All fail with `ImportError: cannot import name '_dfs_pair' from 'soccer.fixtures.swiss'`.

- [ ] **Step 3: Implement the pure helpers**

Append to `soccer/fixtures/swiss.py`:

```python
def _dfs_pair(teams_by_rank, played_pairs):
    """Pair ``teams_by_rank`` with DFS nearest-rank-first backtracking.

    ``teams_by_rank`` is a list ordered highest-rank-first (e.g. the
    output of ``standings.compute`` filtered to active entries, minus
    the bye recipient). ``played_pairs`` is a set of
    ``frozenset({team_a.pk, team_b.pk})`` covering every prior match
    in this stage whose status is not CANCELLED.

    Returns a list of ``(home, away)`` tuples, one per pair, in rank
    order, or ``None`` if no rematch-free pairing exists.

    Determinism: the candidate-enumeration order is fixed by
    ``teams_by_rank``, so given the same inputs the function always
    returns the same output. The first solution is the one where each
    high-ranked team takes the highest-ranked rematch-free opponent.
    """
    if not teams_by_rank:
        return []
    top = teams_by_rank[0]
    rest = teams_by_rank[1:]
    for i, candidate in enumerate(rest):
        if frozenset({top.pk, candidate.pk}) in played_pairs:
            continue
        tail = rest[:i] + rest[i + 1:]
        sub = _dfs_pair(tail, played_pairs)
        if sub is not None:
            return [(top, candidate), *sub]
    return None


def _select_bye(active_ranked, *, prior_bye_team_ids):
    """Pick the lowest-ranked team that has NOT yet had a bye.

    ``active_ranked`` is the active-entry team list ordered
    highest-rank-first. ``prior_bye_team_ids`` is a set of
    ``team.pk`` for teams that already hold an ``is_bye=True`` row
    in the stage.

    Returns the selected team (an object with ``.pk``) or ``None`` if
    every team in ``active_ranked`` already has a bye — the caller
    surfaces that as ``FixtureGenerationError``.
    """
    for team in reversed(active_ranked):
        if team.pk not in prior_bye_team_ids:
            return team
    return None
```

- [ ] **Step 4: Run the pure-function tests**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestDfsPair soccer/tests/test_swiss_fixtures.py::TestSelectBye -v`

Expected: All 10 tests pass.

- [ ] **Step 5: Commit**

```bash
git add soccer/fixtures/swiss.py soccer/tests/test_swiss_fixtures.py
git commit -F - <<'EOF'
feat(soccer): add Swiss DFS pairing and bye selection helpers

Pure-function helpers for the Swiss generator: ``_dfs_pair`` performs
nearest-rank-first backtracking, ``_select_bye`` walks the active
roster from lowest rank upward and returns the first team without a
prior bye.

- _dfs_pair is deterministic given (teams_by_rank, played_pairs); the
  first solution always pairs each team with its highest-ranked
  rematch-free opponent
- _select_bye returns None when every team already has a bye — caller
  surfaces as FixtureGenerationError
- Covered by 10 unit tests that exercise the helpers without a DB
EOF
```

---

## Task 6: Persistence path (round + matches) + wire up remaining flow

**Files:**
- Modify: `soccer/fixtures/swiss.py` (replace the "not yet implemented" raise with the full persistence path)
- Modify: `soccer/tests/test_swiss_fixtures.py` (unskip guard tests, add round-1 determinism test)

- [ ] **Step 1: Write round-1 tests**

Append to `soccer/tests/test_swiss_fixtures.py`:

```python
@pytest.mark.django_db
class TestSwissRound1:
    def test_even_n_no_bye(self):
        """N=4 → 2 matches, no bye row."""
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        matches = list(round_.matches.all())
        assert len(matches) == 2
        assert not any(m.is_bye for m in matches)
        assert round_.index == 1

    def test_odd_n_single_bye(self):
        """N=5 → 2 regular matches + 1 bye; exactly 3 Match rows."""
        stage, _ = _swiss_stage(n=5, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        matches = list(round_.matches.all())
        assert len(matches) == 3
        byes = [m for m in matches if m.is_bye]
        assert len(byes) == 1
        assert byes[0].away_team_id is None

    def test_bye_canonicalized_to_10_0_points_win(self):
        stage, _ = _swiss_stage(n=3, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        bye = round_.matches.get(is_bye=True)
        t = stage.league.tournament
        assert bye.status == Match.Status.COMPLETED
        assert bye.home_goals == 10
        assert bye.away_goals == 0
        assert bye.home_points == t.points_win
        assert bye.away_points == 0

    def test_matches_all_reference_the_new_round(self):
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        for m in round_.matches.all():
            assert m.stage_round_id == round_.pk
            assert m.stage_id == stage.pk

    def test_every_team_in_exactly_one_match(self):
        stage, _ = _swiss_stage(n=6, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        touched = []
        for m in round_.matches.all():
            touched.append(m.home_team_id)
            if m.away_team_id is not None:
                touched.append(m.away_team_id)
        assert sorted(touched) == sorted(
            stage.entries.values_list("team_id", flat=True)
        )

    def test_sequence_contiguous_from_1(self):
        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        round_ = generate_swiss_round(stage)
        seqs = sorted(m.sequence for m in round_.matches.all())
        assert seqs == [1, 2]

    def test_freezes_active_entries(self):
        from django.utils import timezone

        stage, entries = _swiss_stage(n=4, swiss_rounds=3)
        for e in entries:
            assert e.frozen_at is None
        before = timezone.now()
        generate_swiss_round(stage)
        for e in stage.entries.all():
            assert e.frozen_at is not None
            assert e.frozen_at >= before

    def test_determinism_same_setup_same_result(self):
        """Two stages built with identical seeding produce the same
        ``frozenset``-unordered pairings. We compare pair-sets (not
        sequences) because the orientation rule may flip by pair
        index, but the team partition must match."""
        from core.tests.factories import LeagueFactory, TournamentFactory

        def _build(tournament):
            league = LeagueFactory(tournament=tournament)
            stage = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS)
            SoccerStageConfigFactory(stage=stage, swiss_rounds=3)
            for i in range(5):
                StageEntryFactory(stage=stage, seed=i + 1)
            return stage

        t = TournamentFactory()
        stage_a = _build(t)
        stage_b = _build(t)
        r_a = generate_swiss_round(stage_a)
        r_b = generate_swiss_round(stage_b)

        # Canonicalize by team *seed*, not pk — pks differ across the
        # two stages but seeds 1..5 are identical.
        def _pair_set(round_):
            seed_by_team = {
                e.team_id: e.seed
                for e in round_.stage.entries.all()
            }
            return {
                frozenset(
                    (seed_by_team[t] for t in (m.home_team_id, m.away_team_id) if t is not None)
                )
                for m in round_.matches.all()
            }

        assert _pair_set(r_a) == _pair_set(r_b)
```

- [ ] **Step 2: Remove the `@pytest.mark.skip` markers**

In `soccer/tests/test_swiss_fixtures.py`, remove both `@pytest.mark.skip(reason="waiting on Task 6 persistence path")` decorators (from `test_refuses_when_at_max_rounds` and `test_refuses_when_previous_round_incomplete`).

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestSwissRound1 -v`

Expected: All fail with `FixtureGenerationError: ... not yet implemented.`.

- [ ] **Step 4: Implement the persistence path**

In `soccer/fixtures/swiss.py`, replace the `generate_swiss_round` body and add new helpers. Full updated body:

```python
def generate_swiss_round(stage, *, actor=None) -> StageRound:
    """Generate the next Swiss round for ``stage``.

    See the design doc for the full flow. All reads and writes happen
    inside a single ``transaction.atomic()`` block that starts with a
    row-level lock on the ``Stage``; concurrent generators serialise.

    Returns the freshly-created ``StageRound``. Raises
    ``FixtureGenerationError`` on any guard failure or when the round
    cannot be paired without rematches (hard no-rematch invariant).
    """
    with transaction.atomic(), actor_context(actor):
        locked_stage = (
            Stage.objects.select_for_update()
            .select_related("soccer_config", "league")
            .get(pk=stage.pk)
        )
        _assert_stage_type_is_swiss(locked_stage)
        config = _assert_swiss_config(locked_stage)
        next_index = _assert_under_max_rounds(locked_stage, config)
        _assert_previous_round_complete(locked_stage, next_index)
        _assert_enough_active_entries(locked_stage)

        active_ranked = _active_ranked(locked_stage)
        prior_bye_ids = _prior_bye_team_ids(locked_stage)
        bye_team = None
        if len(active_ranked) % 2 == 1:
            bye_team = _select_bye(active_ranked, prior_bye_team_ids=prior_bye_ids)
            if bye_team is None:
                raise FixtureGenerationError(
                    f"Round {next_index}: all remaining active teams have "
                    f"already received a bye; host must intervene "
                    f"(drop a team, or finish the Swiss stage early)."
                )

        to_pair = [t for t in active_ranked if bye_team is None or t.pk != bye_team.pk]
        played_pairs = _played_pairs(locked_stage)
        pairing = _dfs_pair(to_pair, played_pairs)
        if pairing is None:
            raise FixtureGenerationError(
                f"Swiss round {next_index} cannot be paired without "
                f"rematches. Options: finish the stage early, add teams, "
                f"or reduce swiss_rounds."
            )

        round_ = StageRound.objects.create(stage=locked_stage, index=next_index)

        next_seq = _next_sequence(locked_stage)
        if bye_team is not None:
            _create_bye_match(locked_stage, round_, bye_team, next_seq)
            next_seq += 1
        for pair_index, (a, b) in enumerate(pairing):
            home, away = (a, b) if pair_index % 2 == 0 else (b, a)
            Match(
                stage=locked_stage,
                stage_round=round_,
                group=None,
                sequence=next_seq,
                home_team=home,
                away_team=away,
                status=Match.Status.SCHEDULED,
                is_bye=False,
            ).save()
            next_seq += 1

        freeze_active_entries(locked_stage)
    return round_


def _active_ranked(stage):
    """Return active-entry teams ordered highest-rank-first per
    ``soccer.standings.compute``.

    Withdrawn entries keep their past matches but drop out of future
    pairings. We filter ``compute``'s output because it already
    includes withdrawn rows for complete historical standings display.
    """
    from soccer.standings import compute

    rows = compute(stage)
    active_team_ids = set(
        stage.entries.filter(status=StageEntry.Status.ACTIVE).values_list(
            "team_id", flat=True
        )
    )
    return [row.team for row in rows if row.team.pk in active_team_ids]


def _prior_bye_team_ids(stage):
    return set(
        Match.objects.filter(stage=stage, is_bye=True).values_list(
            "home_team_id", flat=True
        )
    )


def _played_pairs(stage):
    """Return every pair of team ids that already has a non-cancelled
    regular match in the stage.

    Bye rows (``away_team=NULL``) are naturally excluded by the
    ``away_team__isnull=False`` filter. Cancelled matches are excluded
    so hosts can free a pair by explicitly cancelling its fixture.
    """
    qs = Match.objects.filter(
        stage=stage,
        home_team__isnull=False,
        away_team__isnull=False,
    ).exclude(status=Match.Status.CANCELLED)
    return {
        frozenset({home_id, away_id})
        for home_id, away_id in qs.values_list("home_team_id", "away_team_id")
    }


def _next_sequence(stage):
    last = (
        Match.objects.filter(stage=stage)
        .order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
    )
    return (last or 0) + 1


def _create_bye_match(stage, round_, team, sequence):
    """Persist a bye match. ``Match.save()`` auto-fills 10:0 /
    points_win and flips status to COMPLETED."""
    match = Match(
        stage=stage,
        stage_round=round_,
        group=None,
        sequence=sequence,
        home_team=team,
        away_team=None,
        is_bye=True,
        status=Match.Status.SCHEDULED,  # auto-filled to COMPLETED
    )
    match.save()
    return match
```

- [ ] **Step 5: Run the Swiss test suite**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py -v`

Expected: All Round 1 tests pass (7 tests). Both previously-skipped guard tests also pass now.

- [ ] **Step 6: Commit**

```bash
git add soccer/fixtures/swiss.py soccer/tests/test_swiss_fixtures.py
git commit -F - <<'EOF'
feat(soccer): complete Swiss round-1 generation path

Wires the guards, DFS pairing, and bye selection together behind a
single ``transaction.atomic()``. Round 1 creates a StageRound + its
Matches (including a bye row for odd N) and freezes active entries.

- generate_swiss_round returns the new StageRound
- Bye is awarded first (odd N) using standings' deterministic fallback
  for round 1; bye rows persist via Match.save() so 10:0/points_win
  auto-fill and the is_bye canonicalization fire
- Remaining teams paired via DFS nearest-rank-first; pair-index parity
  drives home/away (matches the RR generator's convention)
- Failed pairing (no rematch-free solution) rolls back the whole
  transaction — no partial StageRound or Match rows survive
- Round-1 tests cover: even/odd N, bye shape, sequence contiguity,
  freezing, and determinism across two independently-built stages
EOF
```

---

## Task 7: Round K>1 — bye rotation + no-rematch across rounds

**Files:**
- Modify: `soccer/tests/test_swiss_fixtures.py` (add round K tests)

- [ ] **Step 1: Write round-K tests**

Append to `soccer/tests/test_swiss_fixtures.py`:

```python
def _play_out_round(round_, results):
    """Mark every match in ``round_`` as completed.

    ``results`` is a ``{frozenset({home_team_id, away_team_id}): (h, a)}``
    dict of goal scores. Byes are auto-completed by Match.save() and
    need no entry here. Raises KeyError if a regular match's pair is
    missing from ``results``.
    """
    from django.utils import timezone

    from core.tests.factories import UserFactory

    user = UserFactory()
    for m in round_.matches.all():
        if m.is_bye:
            continue
        key = frozenset({m.home_team_id, m.away_team_id})
        h, a = results[key]
        m.home_goals = h
        m.away_goals = a
        m.status = Match.Status.COMPLETED
        m.reported_by = user
        m.reported_at = timezone.now()
        m.save()


@pytest.mark.django_db
class TestSwissRoundK:
    def test_no_rematch_in_round_2(self):
        stage, entries = _swiss_stage(n=4, swiss_rounds=3)
        r1 = generate_swiss_round(stage)
        # Arbitrary non-draw results so standings differentiate:
        results = {}
        for m in r1.matches.filter(is_bye=False):
            results[frozenset({m.home_team_id, m.away_team_id})] = (3, 0)
        _play_out_round(r1, results)

        r2 = generate_swiss_round(stage)
        round1_pairs = {
            frozenset({m.home_team_id, m.away_team_id})
            for m in r1.matches.filter(is_bye=False)
        }
        round2_pairs = {
            frozenset({m.home_team_id, m.away_team_id})
            for m in r2.matches.filter(is_bye=False)
        }
        assert round1_pairs.isdisjoint(round2_pairs)
        assert r2.index == 2

    def test_bye_rotates_to_team_without_a_bye(self):
        stage, entries = _swiss_stage(n=5, swiss_rounds=5)
        r1 = generate_swiss_round(stage)
        r1_bye_team = r1.matches.get(is_bye=True).home_team_id
        # Score the non-bye matches so round 2 has real standings:
        results = {}
        for m in r1.matches.filter(is_bye=False):
            results[frozenset({m.home_team_id, m.away_team_id})] = (3, 0)
        _play_out_round(r1, results)

        r2 = generate_swiss_round(stage)
        r2_bye_team = r2.matches.get(is_bye=True).home_team_id
        assert r2_bye_team != r1_bye_team

    def test_cancelled_match_frees_pair_for_later_rounds(self):
        """Spec: cancelled matches do NOT count as played — host can
        re-pair the same teams later."""
        stage, entries = _swiss_stage(n=4, swiss_rounds=3)
        r1 = generate_swiss_round(stage)
        # Cancel one match and forfeit the others so round 2 can be
        # generated. Cancelled does NOT fill the pair.
        cancelled = r1.matches.filter(is_bye=False).first()
        cancelled.status = Match.Status.CANCELLED
        cancelled.save()
        # Score the remaining matches.
        from django.utils import timezone

        from core.tests.factories import UserFactory

        user = UserFactory()
        for m in r1.matches.exclude(pk=cancelled.pk):
            if m.is_bye:
                continue
            m.home_goals = 1
            m.away_goals = 0
            m.status = Match.Status.COMPLETED
            m.reported_by = user
            m.reported_at = timezone.now()
            m.save()

        r2 = generate_swiss_round(stage)
        r2_pairs = {
            frozenset({m.home_team_id, m.away_team_id})
            for m in r2.matches.filter(is_bye=False)
        }
        cancelled_pair = frozenset({cancelled.home_team_id, cancelled.away_team_id})
        # The cancelled pair is eligible to be re-paired (not guaranteed,
        # but the played-pairs set no longer contains it).
        from soccer.fixtures.swiss import _played_pairs

        assert cancelled_pair not in _played_pairs(stage)
```

- [ ] **Step 2: Run the tests**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestSwissRoundK -v`

Expected: All 3 tests pass (no new production code required — Task 6 already handled the round-K path).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_swiss_fixtures.py
git commit -F - <<'EOF'
test(soccer): add Swiss round K>1 coverage (bye rotation, cancelled-frees-pair)

Verifies the generator's round-K behaviour against concrete scenarios:

- No rematch across rounds (pairs from r1 cannot reappear in r2)
- Bye rotates off the r1 bye recipient in r2
- Cancelled match leaves its team pair eligible for future pairing,
  mirroring spec §7.2 ("cancelled does not count as played")

No production code change — Task 6's path already handles round K>1
correctly. These tests pin the behaviour against regressions.
EOF
```

---

## Task 8: Full-Swiss property tests (no rematches, at-most-one-bye)

**Files:**
- Modify: `soccer/tests/test_swiss_fixtures.py`

- [ ] **Step 1: Add the property-style tests**

Append to `soccer/tests/test_swiss_fixtures.py`:

```python
@pytest.mark.django_db
class TestSwissNoRematchProperty:
    """Run a full-length Swiss for N ∈ {2..6} and assert the hard
    invariants hold at the end."""

    def _run_full_swiss(self, n, swiss_rounds):
        """Generate every round of an n-team Swiss, filling in scores
        deterministically between rounds so standings differentiate."""
        from django.utils import timezone

        from core.tests.factories import UserFactory

        stage, _ = _swiss_stage(n=n, swiss_rounds=swiss_rounds)
        user = UserFactory()
        rounds = []
        for _ in range(swiss_rounds):
            r = generate_swiss_round(stage)
            rounds.append(r)
            for m in r.matches.all():
                if m.is_bye:
                    continue
                # Deterministic: lower-pk team wins 2:1.
                low = min(m.home_team_id, m.away_team_id)
                m.home_goals = 2 if m.home_team_id == low else 1
                m.away_goals = 1 if m.home_team_id == low else 2
                m.status = Match.Status.COMPLETED
                m.reported_by = user
                m.reported_at = timezone.now()
                m.save()
        return stage, rounds

    @pytest.mark.parametrize("n,rounds", [(2, 1), (3, 3), (4, 3), (5, 5), (6, 5)])
    def test_no_pair_repeats_and_at_most_one_bye_per_team(self, n, rounds):
        stage, _ = self._run_full_swiss(n=n, swiss_rounds=rounds)

        regular = Match.objects.filter(stage=stage, is_bye=False)
        pair_counts: dict[frozenset, int] = {}
        for m in regular:
            pair = frozenset({m.home_team_id, m.away_team_id})
            pair_counts[pair] = pair_counts.get(pair, 0) + 1
        assert all(count == 1 for count in pair_counts.values()), (
            f"N={n}: duplicate pairs {pair_counts!r}"
        )

        bye_counts: dict[int, int] = {}
        for m in Match.objects.filter(stage=stage, is_bye=True):
            bye_counts[m.home_team_id] = bye_counts.get(m.home_team_id, 0) + 1
        assert all(count == 1 for count in bye_counts.values()), (
            f"N={n}: some team got >1 bye {bye_counts!r}"
        )

    def test_n2_single_round(self):
        """N=2 even → swiss_rounds_max = 1; single match, no bye."""
        stage, rounds = self._run_full_swiss(n=2, swiss_rounds=1)
        assert len(rounds) == 1
        assert Match.objects.filter(stage=stage).count() == 1
        assert Match.objects.filter(stage=stage, is_bye=True).count() == 0
```

- [ ] **Step 2: Run the property tests**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestSwissNoRematchProperty -v`

Expected: All parametrized cases pass.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_swiss_fixtures.py
git commit -F - <<'EOF'
test(soccer): full-Swiss property tests (no rematches, at-most-one-bye)

Runs a complete Swiss tournament for N ∈ {2, 3, 4, 5, 6} at
swiss_rounds = max_rounds_for(N), filling in deterministic results
between rounds, and asserts the hard invariants at the end:

- Every team pair appears in at most one regular match
- Every team receives at most one bye

These are the acceptance-criteria property tests for issue #22
("no-rematch proven across full-length Swiss runs", "N=2 / N=3 / N=4
edges").
EOF
```

---

## Task 9: Failure-path tests (no-rematch-possible + bye-all-used + transaction rollback)

**Files:**
- Modify: `soccer/tests/test_swiss_fixtures.py`

- [ ] **Step 1: Add the failure tests**

Append to `soccer/tests/test_swiss_fixtures.py`:

```python
@pytest.mark.django_db
class TestSwissFailureModes:
    def test_no_rematch_free_solution_fails_and_rolls_back(self):
        """Force a state where the only pairing for round K is a
        rematch. Generator must raise and leave no StageRound /
        Match rows."""
        from django.utils import timezone

        from core.tests.factories import UserFactory

        # Pre-seed a N=4 stage at swiss_rounds=4 (one past max_rounds_for(4)=3).
        # The factory bypasses clean() — this simulates a host override /
        # data-migration bypass so we can drive the generator into the
        # impossible-pairing state round 4 forces.
        stage, entries = _swiss_stage(n=4, swiss_rounds=4)
        user = UserFactory()

        # Use the generator for the first 3 rounds (they are feasible).
        prev_pairs = set()
        for _ in range(3):
            r = generate_swiss_round(stage)
            for m in r.matches.all():
                if m.is_bye:
                    continue
                prev_pairs.add(frozenset({m.home_team_id, m.away_team_id}))
                low = min(m.home_team_id, m.away_team_id)
                m.home_goals = 2 if m.home_team_id == low else 1
                m.away_goals = 1 if m.home_team_id == low else 2
                m.status = Match.Status.COMPLETED
                m.reported_by = user
                m.reported_at = timezone.now()
                m.save()

        # After 3 rounds, every pair among 4 teams has played exactly
        # once. Round 4 must rematch → generator must fail cleanly.
        rounds_before = StageRound.objects.filter(stage=stage).count()
        matches_before = Match.objects.filter(stage=stage).count()
        with pytest.raises(FixtureGenerationError, match="cannot be paired without rematches"):
            generate_swiss_round(stage)
        # Transaction rollback — no new StageRound or Match rows.
        assert StageRound.objects.filter(stage=stage).count() == rounds_before
        assert Match.objects.filter(stage=stage).count() == matches_before

    def test_all_teams_had_bye_fails_cleanly(self):
        """N=3, every team has already had a bye → round 4 (if somehow
        allowed) fails at the bye-selection gate."""
        from django.utils import timezone

        from core.tests.factories import UserFactory

        stage, entries = _swiss_stage(n=3, swiss_rounds=4)
        user = UserFactory()
        # Play out the three feasible rounds — all teams get a bye.
        for _ in range(3):
            r = generate_swiss_round(stage)
            for m in r.matches.all():
                if m.is_bye:
                    continue
                low = min(m.home_team_id, m.away_team_id)
                m.home_goals = 2 if m.home_team_id == low else 1
                m.away_goals = 1 if m.home_team_id == low else 2
                m.status = Match.Status.COMPLETED
                m.reported_by = user
                m.reported_at = timezone.now()
                m.save()

        rounds_before = StageRound.objects.filter(stage=stage).count()
        matches_before = Match.objects.filter(stage=stage).count()
        with pytest.raises(FixtureGenerationError, match="already received a bye"):
            generate_swiss_round(stage)
        assert StageRound.objects.filter(stage=stage).count() == rounds_before
        assert Match.objects.filter(stage=stage).count() == matches_before
```

- [ ] **Step 2: Run the failure-path tests**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestSwissFailureModes -v`

Expected: Both tests pass.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_swiss_fixtures.py
git commit -F - <<'EOF'
test(soccer): Swiss failure-mode + transaction-rollback coverage

Covers the two explicit "host must intervene" error paths from
spec §7.2:

- No rematch-free pairing exists (N=4 after all 6 pairs played); the
  generator must refuse round 4 and leave no partial StageRound or
  Match rows behind
- Every active team already has a bye (N=3 odd after 3 rounds); the
  bye-selection gate fails and the transaction rolls back

Both scenarios use a raw SoccerStageConfig.update() to bypass the
``max_rounds_for`` feasibility gate and construct the impossible
request — simulating a host override / data-migration bypass.
EOF
```

---

## Task 10: Mid-Swiss withdrawal test

**Files:**
- Modify: `soccer/tests/test_swiss_fixtures.py`

- [ ] **Step 1: Add the withdrawal test**

Append to `soccer/tests/test_swiss_fixtures.py`:

```python
@pytest.mark.django_db
class TestSwissWithdrawal:
    def test_withdrawn_team_not_paired_after_withdrawal(self):
        """Withdraw a team after round 1. Round 2 must exclude them
        from pairing; parity flips correctly (N=5 → N=4 → even, no
        bye for round 2)."""
        from django.utils import timezone

        from core.tests.factories import UserFactory

        stage, entries = _swiss_stage(n=5, swiss_rounds=3)
        user = UserFactory()
        r1 = generate_swiss_round(stage)
        for m in r1.matches.all():
            if m.is_bye:
                continue
            m.home_goals, m.away_goals = 2, 1
            m.status = Match.Status.COMPLETED
            m.reported_by = user
            m.reported_at = timezone.now()
            m.save()

        # Withdraw one active entry.
        victim = entries[0]
        victim.status = StageEntry.Status.WITHDRAWN
        victim.save()

        r2 = generate_swiss_round(stage)
        active_now = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
        assert active_now == 4
        # N=4 even → no bye in round 2.
        assert not r2.matches.filter(is_bye=True).exists()
        # Withdrawn team must not appear in any new Match row.
        for m in r2.matches.all():
            assert m.home_team_id != victim.team_id
            assert m.away_team_id != victim.team_id
```

- [ ] **Step 2: Run the withdrawal test**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestSwissWithdrawal -v`

Expected: Passes.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_swiss_fixtures.py
git commit -F - <<'EOF'
test(soccer): Swiss mid-stage withdrawal keeps remaining teams consistent

Withdraws one of five active entries between rounds 1 and 2. The
generator must:

- Exclude the withdrawn team from round 2 pairings entirely
- Flip parity correctly (N=5 → N=4 → no bye in round 2)
- Leave round 1 matches (including the withdrawn team's) untouched

Spec §7.2 acceptance: "mid-Swiss team withdrawal: remaining N may
flip parity; next round's bye logic handles."
EOF
```

---

## Task 11: Auditlog attribution tests

**Files:**
- Modify: `soccer/tests/test_swiss_fixtures.py`

- [ ] **Step 1: Add the auditlog tests**

Append to `soccer/tests/test_swiss_fixtures.py`:

```python
@pytest.mark.django_db
class TestSwissActor:
    def test_actor_attributed_on_matches_and_round(self):
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        from core.tests.factories import UserFactory

        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        user = UserFactory()

        round_ = generate_swiss_round(stage, actor=user)
        matches = list(round_.matches.all())

        match_ct = ContentType.objects.get_for_model(Match)
        match_entries = LogEntry.objects.filter(
            content_type=match_ct,
            object_pk__in=[str(m.pk) for m in matches],
            action=LogEntry.Action.CREATE,
        )
        assert match_entries.count() == len(matches)
        for entry in match_entries:
            assert entry.actor_id == user.pk

        round_ct = ContentType.objects.get_for_model(StageRound)
        [round_entry] = LogEntry.objects.filter(
            content_type=round_ct,
            object_pk=str(round_.pk),
            action=LogEntry.Action.CREATE,
        )
        assert round_entry.actor_id == user.pk

    def test_actor_none_leaves_entries_unattributed(self):
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        stage, _ = _swiss_stage(n=4, swiss_rounds=3)
        round_ = generate_swiss_round(stage)  # actor=None default

        match_ct = ContentType.objects.get_for_model(Match)
        match_entries = LogEntry.objects.filter(
            content_type=match_ct,
            object_pk__in=[str(m.pk) for m in round_.matches.all()],
            action=LogEntry.Action.CREATE,
        )
        for entry in match_entries:
            assert entry.actor_id is None

        round_ct = ContentType.objects.get_for_model(StageRound)
        round_entries = LogEntry.objects.filter(
            content_type=round_ct,
            object_pk=str(round_.pk),
            action=LogEntry.Action.CREATE,
        )
        for entry in round_entries:
            assert entry.actor_id is None
```

- [ ] **Step 2: Run the auditlog tests**

Run: `uv run pytest soccer/tests/test_swiss_fixtures.py::TestSwissActor -v`

Expected: Both tests pass.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_swiss_fixtures.py
git commit -F - <<'EOF'
test(soccer): auditlog actor attribution for Swiss round generation

Confirms the ``actor=`` kwarg on ``generate_swiss_round`` threads
through to the CREATE LogEntry on the StageRound row and on every
created Match (including the bye). ``actor=None`` (default) leaves
entries unattributed.

Mirrors the pattern already in test_round_robin_fixtures.py for the
RR generator — a paper trail that the shared ``actor_context`` helper
in soccer/fixtures/common.py behaves identically for both generators.
EOF
```

---

## Task 12: Final verification — full test suite

**Files:**
- None (verification only).

- [ ] **Step 1: Run the full project test suite**

Run: `uv run pytest -v`

Expected: All tests pass. No regressions in RR (`test_round_robin_fixtures.py`), Match model (`test_match_models.py`), or standings (`test_standings.py`).

- [ ] **Step 2: Run `ruff check` and `ruff format`**

Run: `uv run ruff check soccer/ core/ && uv run ruff format --check soccer/ core/`

Expected: No warnings, no formatting diffs. If formatting complains, run `uv run ruff format soccer/ core/` and commit the formatter's changes.

- [ ] **Step 3: Verify migrations are clean**

Run: `uv run python manage.py makemigrations --check --dry-run`

Expected: `No changes detected`.

- [ ] **Step 4: Sanity-check the public surface**

Run: `uv run python -c "
import django, os
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'rcj_scoreboard.settings')
django.setup()
from soccer.fixtures import FixtureGenerationError, generate_round_robin, generate_swiss_round
print('public surface OK:', FixtureGenerationError, generate_round_robin, generate_swiss_round)
"`

Expected: Prints the three symbols without error.

- [ ] **Step 5: (Optional) final commit if ruff format made any changes**

```bash
git status
# if any diff from `ruff format`:
git add -u
git commit -F - <<'EOF'
style: ruff format pass after Swiss generator lands
EOF
```

---

## Rollback plan (safety net)

If any task fails mid-flight and leaves the tree in a broken state:

1. `git status` to see what's staged/unstaged.
2. Back out the current task only: `git stash` or `git checkout -- <file>`.
3. The preceding commits (previous tasks) remain green — each task ends on a passing test run.
4. Migrations: if you applied a broken migration, revert with `uv run python manage.py migrate soccer <previous-number>` (or `core <previous-number>`) before editing the migration file.

---

## Coverage check against issue #22 acceptance criteria

| Acceptance criterion | Task(s) |
|---|---|
| Feasibility at stage save (`max_rounds_for(N)`) | Already enforced in `SoccerStageConfig.clean()` (`soccer/models.py:238-255`) — unchanged by this plan |
| (1) compute standings, (2) sort by tiebreaker chain | Task 6 (`_active_ranked` uses `soccer.standings.compute`) |
| (3) bye first, lowest-ranked without a bye | Task 5 (`_select_bye`) + Task 6 (integration) + Task 7 (`test_bye_rotates_to_team_without_a_bye`) |
| If all have had byes, FAIL the round | Task 5 (`_select_bye` returns None) + Task 6 (raises) + Task 9 (`test_all_teams_had_bye_fails_cleanly`) |
| (4) constrained pairing with backtracking | Task 5 (`_dfs_pair`) + Task 6 (integration) |
| (5) hard no-rematch invariant | Task 5 (`_dfs_pair` rejects played pairs) + Task 6 (raises on dead end) + Task 8 (full-Swiss property tests) + Task 9 (rollback test) |
| Byes stored as `Match(is_bye=True)` per §8.3 | Task 6 (`_create_bye_match`) + Task 6 test `test_bye_canonicalized_to_10_0_points_win` |
| Mid-Swiss withdrawal flips parity | Task 6 (`_active_ranked` filters to ACTIVE) + Task 10 |
| No silent rematches — clear host message | Task 6 (explicit error message) + Task 9 |
| Pairing determinism | Task 5 (unit) + Task 6 (`test_determinism_same_setup_same_result`) |
| No-rematch proven across full-length Swiss | Task 8 |
| N=2 / N=3 / N=4 edges | Task 8 (parametrized) |
| `max_rounds_for` bound enforcement | Already enforced (see above) |
| Bye-all-used failure | Task 9 |
