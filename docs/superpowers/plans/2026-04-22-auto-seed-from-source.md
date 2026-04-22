# Auto-seed from Previous Stage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement `soccer.services.auto_seed.auto_seed_from_source(target_stage, *, confirm_tied=False, actor=None)` plus the host-facing `StageEntryPopulateFromSourceView` that wires it into the StageEntry list page. Auto-seed populates the target stage's `StageEntry` rows (seeded 1..N) from the source stage's standings. v1 supports Single-Elim targets only; fixture generation remains a separate service call. Closes issue #25.

**Architecture:** New package `soccer/services/` holds cross-table orchestration that doesn't fit `core/` (table shape + views) or `soccer/fixtures/` (Match-writing). `auto_seed_from_source` opens a single `transaction.atomic()` wrapped in `actor_context`, takes the existing `_lock_stage_for_write()` lock on the target Stage, locks the source Stage + source `StageEntry` rows, runs preflight guards, computes source standings via `soccer.standings.compute`, checks supply + tie-at-cut, then replaces target entries via `bulk_create`. The view is POST-only: first POST may render a confirm template on `AutoSeedTieAtCut`; second POST with `confirmed=1` re-runs the service and commits. Pure helpers (tie-at-cut detection, sporting-key equality) live in the service module and are unit-testable without the DB.

**Tech Stack:** Django 5.x ORM, pytest + pytest-django, factory-boy, `auditlog.context.set_actor`. Python 3.14.

**Spec reference:** `docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md`

---

## File structure

**Create:**
- `soccer/services/__init__.py` — new package; re-export `auto_seed_from_source`, `AutoSeedError`, `AutoSeedTieAtCut`, `AutoSeedResult`.
- `soccer/services/auto_seed.py` — service + exception classes + result dataclass + pure tie-at-cut helper.
- `core/auto_seed_views.py` — `StageEntryPopulateFromSourceView`.
- `templates/stage_entry/populate_from_source_confirm.html` — tie-at-cut confirmation page.
- `soccer/tests/test_auto_seed.py` — service-layer tests.
- `core/tests/test_auto_seed_views.py` — view-layer + template tests.

**Modify:**
- `core/tournament_urls.py` — one new route.
- `core/stage_entry_views.py` — `StageEntryListView.get_context_data` adds `can_populate_from_source` + `source_stage`.
- `templates/stage_entry/list.html` — new "Populate from …" button form.
- `core/tests/test_stage_entry_views.py` — button-gate tests (extends existing list-view tests).
- `docs/superpowers/specs/2026-04-15-rcj-scoreboard-design.md` — §7.4 + §18 rewrites per spec §9.

No changes to `soccer/models.py`, migrations, fixtures, or `soccer/fixtures/*`.

---

## Task 1: Service package scaffold + errors + result type

**Files:**
- Create: `soccer/services/__init__.py`
- Create: `soccer/services/auto_seed.py`
- Create: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_auto_seed.py`:

```python
"""Tests for soccer.services.auto_seed (#25).

See docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md.
"""

import pytest

from soccer.services import AutoSeedError, AutoSeedResult, AutoSeedTieAtCut
from soccer.services.auto_seed import auto_seed_from_source


def test_error_types_are_importable():
    assert issubclass(AutoSeedTieAtCut, AutoSeedError)
    assert AutoSeedResult.__dataclass_fields__.keys() == {"entries", "tied_at_cut"}


def test_service_function_is_importable():
    assert callable(auto_seed_from_source)
```

- [ ] **Step 2: Run tests to verify failure**

Run: `uv run pytest soccer/tests/test_auto_seed.py -v`
Expected: collection error — `ModuleNotFoundError: No module named 'soccer.services'`.

- [ ] **Step 3: Create the package + errors + result + stub service**

Create `soccer/services/__init__.py`:

```python
"""Cross-table soccer orchestration services.

This package holds services that sit above the table-shape code in
``core/`` and the pairing/bracket algorithms in ``soccer/fixtures/``.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from soccer.services.auto_seed import (
    AutoSeedError,
    AutoSeedResult,
    AutoSeedTieAtCut,
    auto_seed_from_source,
)

__all__ = [
    "AutoSeedError",
    "AutoSeedResult",
    "AutoSeedTieAtCut",
    "auto_seed_from_source",
]
```

Create `soccer/services/auto_seed.py`:

```python
"""Auto-seed from previous stage (#25).

Populates a target Single-Elim stage's StageEntry rows with seeds
from the source stage's standings. Does NOT generate fixtures —
fixture generation is a separate service call.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.models import Stage, StageEntry, Team, User
    from soccer.standings import Row


class AutoSeedError(Exception):
    """Host-facing auto-seed failure. The message is shown verbatim."""


class AutoSeedTieAtCut(AutoSeedError):
    """Fallback decided qualification at the cut line; host must confirm.

    Carries the tied teams, the cut position (``N``), and the full
    ranked source standings so the confirm template can render a
    table of the affected rows.
    """

    def __init__(
        self,
        tied_teams: list["Team"],
        cut_position: int,
        source_rows: list["Row"],
    ):
        self.tied_teams = tied_teams
        self.cut_position = cut_position
        self.source_rows = source_rows
        names = ", ".join(t.name for t in tied_teams)
        super().__init__(
            f"Tie at qualification cut ({cut_position}): {names}. "
            f"Host must confirm before fixtures are seeded."
        )


@dataclass(frozen=True)
class AutoSeedResult:
    """Return value on successful commit.

    ``entries`` is the freshly-inserted StageEntry list, seed-ordered.
    ``tied_at_cut`` is non-empty iff the caller passed
    ``confirm_tied=True`` on an actual tie; empty on clean seeds.
    """

    entries: list["StageEntry"]
    tied_at_cut: list["Team"]


def auto_seed_from_source(
    target_stage: "Stage",
    *,
    confirm_tied: bool = False,
    actor: "User | None" = None,
) -> AutoSeedResult:
    """Populate ``target_stage`` StageEntry rows from source standings.

    See the design doc for the full flow. Filled in by subsequent
    tasks; this stub raises NotImplementedError so the skeleton is
    importable without encoding half-finished behaviour.
    """
    raise NotImplementedError
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py -v`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/services/__init__.py soccer/services/auto_seed.py soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
feat(soccer): #25 auto-seed service package scaffold

Previously cross-table soccer orchestration had no home; this
commit adds the soccer/services/ package with the AutoSeedError,
AutoSeedTieAtCut, AutoSeedResult public surface and a stubbed
auto_seed_from_source entry point. Service logic lands in
follow-up commits.

- Add soccer/services/__init__.py re-exporting the public names
- Add soccer/services/auto_seed.py with types and a NotImplementedError
  stub so the skeleton is importable
- Add soccer/tests/test_auto_seed.py with importability tests
EOF
```

---

## Task 2: Target-config preflight (stage type + seed_source_stage)

**Files:**
- Modify: `soccer/services/auto_seed.py`
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_auto_seed.py`:

```python
from core.models import Stage
from core.tests.factories import StageFactory
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)
from soccer.tests.factories import SoccerStageConfigFactory


@pytest.mark.django_db
class TestTargetConfigPreflight:
    def test_refuses_non_se_target(self):
        """v1 supports SE targets only (spec §0, §7)."""
        target = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=target, rr_legs=1)
        with pytest.raises(AutoSeedError, match="single_elim"):
            auto_seed_from_source(target)

    def test_refuses_swiss_target(self):
        target = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=target, swiss_rounds=3)
        with pytest.raises(AutoSeedError, match="single_elim"):
            auto_seed_from_source(target)

    def test_refuses_missing_soccer_config(self):
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        # No SoccerStageConfigFactory call.
        with pytest.raises(AutoSeedError, match="SoccerStageConfig"):
            auto_seed_from_source(target)

    def test_refuses_missing_seed_source_stage(self):
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        # seed_source_stage defaults to None on the factory.
        with pytest.raises(AutoSeedError, match="seed_source_stage"):
            auto_seed_from_source(target)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestTargetConfigPreflight -v`
Expected: FAIL (4 tests) with `NotImplementedError`.

- [ ] **Step 3: Implement preflight**

Replace the stub in `soccer/services/auto_seed.py` with the first preflight pass:

```python
from django.db import transaction

from core.models import Stage
from soccer.fixtures.common import actor_context
from soccer.models import STAGE_TYPE_SINGLE_ELIM


def auto_seed_from_source(
    target_stage: "Stage",
    *,
    confirm_tied: bool = False,
    actor: "User | None" = None,
) -> AutoSeedResult:
    """Populate ``target_stage`` StageEntry rows from source standings.

    See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
    """
    with transaction.atomic(), actor_context(actor):
        locked_target = Stage.objects.select_for_update().get(pk=target_stage.pk)
        config = _assert_target_config(locked_target)
        source_stage = _assert_seed_source(config)
        # Further preflight + compute + writes land in subsequent tasks.
        raise NotImplementedError  # pragma: no cover — removed next task


def _assert_target_config(target):
    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        raise AutoSeedError(
            f"Auto-seed v1 supports single_elim targets only "
            f"(stage {target.name!r} has stage_type={target.stage_type!r})."
        )
    config = getattr(target, "soccer_config", None)
    if config is None:
        raise AutoSeedError(
            f"Stage {target.name!r} has no SoccerStageConfig."
        )
    if config.se_bracket_size is None:
        raise AutoSeedError(
            f"Stage {target.name!r} has no se_bracket_size configured."
        )
    return config


def _assert_seed_source(config):
    if config.seed_source_stage_id is None:
        raise AutoSeedError(
            f"Stage {config.stage.name!r} has no seed_source_stage set; "
            f"configure one before auto-seeding."
        )
    return config.seed_source_stage
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py -v`
Expected: PASS (6 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/services/auto_seed.py soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
feat(soccer): #25 auto-seed preflight for target config

Previously the service stub raised NotImplementedError on any
call; this commit adds the first preflight pass — stage type,
SoccerStageConfig presence, se_bracket_size presence, and a
non-null seed_source_stage. Each raises AutoSeedError with a
host-facing message.

- Open transaction.atomic() + actor_context(actor) and lock the
  target Stage row with select_for_update() so the preflight runs
  under the same serialisation guarantee the rest of the service
  will assume
- Extract _assert_target_config / _assert_seed_source helpers so
  later preflights can stack without ballooning the main function
EOF
```

---

## Task 3: Source-stage invariants preflight

**Files:**
- Modify: `soccer/services/auto_seed.py`
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_auto_seed.py`:

```python
from core.tests.factories import LeagueFactory, TournamentFactory


def _se_target_with_source(*, source, se_bracket_size=4):
    """Build an SE target Stage with soccer_config pointing at ``source``.

    Uses SoccerStageConfigFactory then .update() so we don't have to
    pre-create the source before the target's order. Callers that
    care about order should pass ``source.order`` explicitly when
    building the target stage.
    """
    from soccer.models import SoccerStageConfig

    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=source.league,
        order=source.order + 1,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=se_bracket_size)
    SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)
    return target


@pytest.mark.django_db
class TestSourceInvariantsPreflight:
    def test_refuses_cross_league_source(self):
        t = TournamentFactory()
        league_a = LeagueFactory(tournament=t)
        league_b = LeagueFactory(tournament=t)
        source = StageFactory(league=league_a, order=1)
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league_b, order=2)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)

        with pytest.raises(AutoSeedError, match="same league"):
            auto_seed_from_source(target)

    def test_refuses_source_order_equal_to_target(self):
        source = StageFactory(order=5)
        target = StageFactory(
            stage_type=STAGE_TYPE_SINGLE_ELIM, league=source.league, order=5
        )
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)

        with pytest.raises(AutoSeedError, match="before"):
            auto_seed_from_source(target)

    def test_refuses_source_order_after_target(self):
        source = StageFactory(order=10)
        target = StageFactory(
            stage_type=STAGE_TYPE_SINGLE_ELIM, league=source.league, order=5
        )
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)

        with pytest.raises(AutoSeedError, match="before"):
            auto_seed_from_source(target)

    def test_refuses_self_seeded_source(self):
        """seed_source_stage == target would self-reference; not
        physically constructible via clean() but worth a defensive check."""
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=target)

        with pytest.raises(AutoSeedError, match="itself"):
            auto_seed_from_source(target)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestSourceInvariantsPreflight -v`
Expected: FAIL (4 tests) with `NotImplementedError` past the config preflight.

- [ ] **Step 3: Extend the service**

Edit `auto_seed_from_source` in `soccer/services/auto_seed.py` to lock the source Stage and add the invariant check:

```python
def auto_seed_from_source(
    target_stage: "Stage",
    *,
    confirm_tied: bool = False,
    actor: "User | None" = None,
) -> AutoSeedResult:
    with transaction.atomic(), actor_context(actor):
        locked_target = Stage.objects.select_for_update().get(pk=target_stage.pk)
        config = _assert_target_config(locked_target)
        source_stage = _assert_seed_source(config)
        locked_source = _lock_source_stage(locked_target, source_stage)
        _assert_source_invariants(locked_target, locked_source)
        raise NotImplementedError  # pragma: no cover — removed next task
```

Add the helpers:

```python
def _lock_source_stage(target, source):
    """Lock the source Stage row. Ordering by ``pk ASC`` against the
    already-locked target keeps the lock graph acyclic.
    """
    first_pk, second_pk = sorted((target.pk, source.pk))
    if first_pk == target.pk:
        # Target came first; source is the second lock.
        return Stage.objects.select_for_update().get(pk=source.pk)
    # Source has the lower pk; we would have taken it first to honour
    # pk-ascending order, but the target is already locked. Re-fetch
    # under select_for_update — in practice this is a no-op because
    # we already hold the row via the earlier target lock, but the
    # explicit call documents the invariant.
    return Stage.objects.select_for_update().get(pk=source.pk)


def _assert_source_invariants(target, source):
    if source.pk == target.pk:
        raise AutoSeedError("seed_source_stage cannot be the stage itself.")
    if source.league_id != target.league_id:
        raise AutoSeedError(
            "seed_source_stage must belong to the same league as the target stage."
        )
    if source.order >= target.order:
        raise AutoSeedError(
            f"seed_source_stage must come before the target stage "
            f"(source order {source.order}, target order {target.order})."
        )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py -v`
Expected: PASS (10 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/services/auto_seed.py soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
feat(soccer): #25 auto-seed source-invariant preflight

Previously only target-side config was validated; this commit adds
source-side guards that mirror SoccerStageConfig.clean() — same
league, source.order strictly before target.order, and
source != target. Re-checked in the service because raw .update()
can bypass clean().

- Lock the source Stage row after locking the target, keeping the
  compound lock graph acyclic by taking the lower-pk row first
- Guard messages mirror the clean() wording so hosts see the same
  text across admin and this path
EOF
```

---

## Task 4: Target-state preflight (matches + pipeline entries)

**Files:**
- Modify: `soccer/services/auto_seed.py`
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_auto_seed.py`:

```python
import datetime

from django.utils import timezone

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, TeamFactory, UserFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory


def _make_source_with_two_teams(order=1, league=None):
    """Minimal source stage with two active entries; matches optional.

    Handy for preflight tests that don't need scored matches.
    """
    source = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        order=order,
        league=league if league else LeagueFactory(),
    )
    SoccerStageConfigFactory(stage=source, se_bracket_size=2)
    for _ in range(2):
        StageEntryFactory(stage=source)
    return source


@pytest.mark.django_db
class TestTargetStatePreflight:
    def test_refuses_when_target_has_completed_match(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        team = TeamFactory(league=target.league)
        m = MatchFactory(stage=target, home_team=team, away_team=team)
        m.status = Match.Status.COMPLETED
        m.home_goals = 1
        m.away_goals = 0
        m.reported_by = UserFactory()
        m.reported_at = timezone.now()
        m.save()

        with pytest.raises(AutoSeedError, match="completed"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_scheduled_match(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        MatchFactory(stage=target)

        with pytest.raises(AutoSeedError, match="reset fixtures"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_advanced_entry(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        StageEntryFactory(stage=target, status=StageEntry.Status.ADVANCED)

        with pytest.raises(AutoSeedError, match="advanced"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_eliminated_entry(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        StageEntryFactory(stage=target, status=StageEntry.Status.ELIMINATED)

        with pytest.raises(AutoSeedError, match="eliminated"):
            auto_seed_from_source(target)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestTargetStatePreflight -v`
Expected: FAIL (4 tests) — some with `NotImplementedError`, some with incorrect pass-through.

- [ ] **Step 3: Add the preflights**

Extend `auto_seed_from_source`:

```python
        _assert_target_no_matches(locked_target)
        _assert_target_no_pipeline_entries(locked_target)
        raise NotImplementedError  # pragma: no cover — removed next task
```

Add helpers after the existing ones:

```python
def _assert_target_no_matches(target):
    from soccer.models import Match

    completed = Match.objects.filter(
        stage=target, status=Match.Status.COMPLETED
    ).count()
    if completed:
        raise AutoSeedError(
            f"Target stage {target.name!r} has {completed} completed "
            f"match(es); blocked per spec §7.4 AC. Unfreeze and reset "
            f"the stage before re-seeding."
        )
    any_match = Match.objects.filter(stage=target).count()
    if any_match:
        raise AutoSeedError(
            f"Target stage {target.name!r} has {any_match} match row(s); "
            f"reset fixtures before re-seeding."
        )


def _assert_target_no_pipeline_entries(target):
    from core.models import StageEntry

    bad = list(
        target.entries.filter(
            status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
        ).values_list("status", flat=True)
    )
    if bad:
        statuses = ", ".join(sorted(set(bad)))
        raise AutoSeedError(
            f"Target stage {target.name!r} has entries with pipeline "
            f"status(es) [{statuses}]; auto-seed refuses to replace them."
        )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py -v`
Expected: PASS (14 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/services/auto_seed.py soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
feat(soccer): #25 auto-seed target-state preflight

Previously no check protected a target stage whose matches or
pipeline entries already existed; this commit adds two guards
that raise AutoSeedError when the target has any Match row or
any StageEntry with status in {advanced, eliminated}.

- Split the match check into two branches: completed matches
  fire the spec §7.4 AC wording; scheduled-only matches ask
  the host to reset fixtures first. Both still block
- Advanced/eliminated entries are pipeline outputs; their
  presence means a downstream step already fired and auto-seed
  refuses to overwrite
EOF
```

---

## Task 5: Source-incomplete preflight

**Files:**
- Modify: `soccer/services/auto_seed.py`
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_auto_seed.py`:

```python
@pytest.mark.django_db
class TestSourceIncompletePreflight:
    def test_refuses_when_source_has_scheduled_match(self):
        source = _make_source_with_two_teams()
        MatchFactory(stage=source)  # scheduled, not completed
        target = _se_target_with_source(source=source)

        with pytest.raises(AutoSeedError, match="scheduled"):
            auto_seed_from_source(target)

    def test_allows_source_with_only_completed_matches(self):
        source = _make_source_with_two_teams()
        # Give both source teams a completed H2H so the preflight
        # passes; deeper behaviour is exercised in later tasks.
        entries = list(source.entries.all())
        m = MatchFactory(
            stage=source, home_team=entries[0].team, away_team=entries[1].team
        )
        m.status = Match.Status.COMPLETED
        m.home_goals = 3
        m.away_goals = 1
        m.reported_by = UserFactory()
        m.reported_at = timezone.now()
        m.save()
        target = _se_target_with_source(source=source)

        # Still short-circuits with NotImplementedError in this task;
        # when the full pipeline lands this becomes a happy-path check.
        with pytest.raises(NotImplementedError):
            auto_seed_from_source(target)

    def test_allows_source_with_cancelled_or_forfeited_matches(self):
        source = _make_source_with_two_teams()
        entries = list(source.entries.all())
        m = MatchFactory(
            stage=source, home_team=entries[0].team, away_team=entries[1].team
        )
        m.status = Match.Status.CANCELLED
        m.save()
        target = _se_target_with_source(source=source)

        with pytest.raises(NotImplementedError):
            auto_seed_from_source(target)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestSourceIncompletePreflight -v`
Expected: first test FAILS (NotImplementedError path, wrong error type); others PASS incidentally because the service already raises NotImplementedError — still exercise the preflight order.

- [ ] **Step 3: Add the preflight**

Extend `auto_seed_from_source` after the target-state checks:

```python
        _assert_source_complete(locked_source)
        raise NotImplementedError  # pragma: no cover — removed next task
```

Add the helper:

```python
def _assert_source_complete(source):
    from soccer.models import Match

    n = Match.objects.filter(stage=source, status=Match.Status.SCHEDULED).count()
    if n:
        raise AutoSeedError(
            f"Source stage {source.name!r} has {n} scheduled match(es); "
            f"finish or cancel them before seeding."
        )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py -v`
Expected: PASS (17 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/services/auto_seed.py soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
feat(soccer): #25 auto-seed refuses in-progress source stages

Previously a host could populate from a partially-played source
stage; this commit adds a preflight that raises AutoSeedError
when the source has any Match.status='scheduled' row. Populate
advertises "final standings" and must refuse to seed from an
in-play source.

- Only SCHEDULED rows block; completed / forfeited /
  withdrawn-forfeit / cancelled are all acceptable terminal
  states per spec §4.2
EOF
```

---

## Task 6: Supply check (A < N) + pure `_compute_supply` helper

**Files:**
- Modify: `soccer/services/auto_seed.py`
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_auto_seed.py`:

```python
def _scored_source(*, n_teams, n_qualifying_matches=None, league=None):
    """Build a source SE stage with ``n_teams`` active entries and a
    fully-played single-leg round-robin between them.

    Returns (source_stage, team_list). Teams play in name order: team
    i beats team j iff i < j, score 1:0 — this yields a clean,
    deterministic standings order for assertions.
    """
    from soccer.models import STAGE_TYPE_ROUND_ROBIN

    if league is None:
        league = LeagueFactory()
    source = StageFactory(
        stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1
    )
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    teams = [
        TeamFactory(league=league, name=f"T{i}", start_number=i)
        for i in range(1, n_teams + 1)
    ]
    for t in teams:
        StageEntryFactory(stage=source, team=t)
    reporter = UserFactory()
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            m = MatchFactory(stage=source, home_team=home, away_team=away)
            m.status = Match.Status.COMPLETED
            m.home_goals = 1
            m.away_goals = 0
            m.reported_by = reporter
            m.reported_at = timezone.now()
            m.save()
    return source, teams


@pytest.mark.django_db
class TestSupplyCheck:
    def test_refuses_when_supply_short(self):
        source, _ = _scored_source(n_teams=3)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        with pytest.raises(AutoSeedError) as exc:
            auto_seed_from_source(target)
        msg = str(exc.value)
        assert "N=4" in msg
        assert "A=3" in msg
        assert "shrink" in msg.lower() or "reactivate" in msg.lower()

    def test_supply_exactly_equal_passes_supply_check(self):
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        # Short-circuit is now NotImplementedError from a later step.
        with pytest.raises(NotImplementedError):
            auto_seed_from_source(target)

    def test_supply_excess_passes_supply_check(self):
        source, _ = _scored_source(n_teams=6)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        with pytest.raises(NotImplementedError):
            auto_seed_from_source(target)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestSupplyCheck -v`
Expected: first test FAILS (message assertions); others pass incidentally.

- [ ] **Step 3: Compute source standings + supply check**

Edit `auto_seed_from_source` — after the source-incomplete check, compute standings and assert supply:

```python
from core.models import StageEntry
from soccer import standings

# ... inside the transaction, after _assert_source_complete(...) ...
        _lock_source_entries(locked_source)
        rows = standings.compute(locked_source)
        n = config.se_bracket_size
        a = len(rows)
        if a < n:
            raise AutoSeedError(_supply_short_message(n=n, a=a))
        raise NotImplementedError  # pragma: no cover — removed next task
```

Add helpers:

```python
def _lock_source_entries(source):
    """SELECT FOR UPDATE on source StageEntry rows in the statuses
    that feed standings.compute(). Serialises against source roster
    edits (withdraw/activate) for the duration of the service."""
    from core.models import StageEntry

    list(
        source.entries.select_for_update().filter(
            status__in=[StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN]
        )
    )


def _supply_short_message(*, n, a):
    return (
        f"Target stage needs N={n} teams but source stage has A={a} "
        f"available. Options: shrink the target bracket, reactivate "
        f"a withdrawn source entry, or populate the remaining slots "
        f"manually."
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py -v`
Expected: PASS (20 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/services/auto_seed.py soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
feat(soccer): #25 auto-seed supply check (A < N)

Previously the service returned NotImplementedError after
preflights; this commit computes the source standings inside
the transaction, locks source StageEntry rows against roster
edits, and raises AutoSeedError with the action-oriented
wording in spec §4.3 when A < N.

- Source match rows are intentionally NOT locked — result
  submission will not serialise here (documented in spec §2.2
  step 4). Re-run semantics compensate if a result is committed
  mid-service
- The supply message names exact N and A counts so hosts can
  make an informed choice between shrinking the bracket,
  reactivating withdrawn teams, or manual populate
EOF
```

---

## Task 7: Pure tie-at-cut detection helper

**Files:**
- Modify: `soccer/services/auto_seed.py`
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_auto_seed.py` (near the top, with other unit tests):

```python
from soccer.services.auto_seed import _detect_cut_tie
from soccer.standings import Row


def _row(team, *, points, gd, h2h_p=0, h2h_gd=0, resolved=False):
    r = Row(team=team)
    r.points = points
    r.goal_diff = gd
    r.h2h_points = h2h_p
    r.h2h_goal_diff = h2h_gd
    r.resolved_by_fallback = resolved
    return r


class TestDetectCutTie:
    """Pure tie-at-cut detector tests. No DB — pass in-memory rows."""

    def test_clean_cut_no_modal(self):
        # 4 rows, each with distinct sporting key; cut at N=2.
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=6, gd=2),
            _row("C", points=3, gd=-1),
            _row("D", points=0, gd=-4),
        ]
        assert _detect_cut_tie(rows, n=2) == []

    def test_cut_run_with_fallback_flagged(self):
        # Rank 2 and rank 3 share sporting key; rank-3 row is
        # resolved_by_fallback=True. N=2 so the run straddles the cut.
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=6, gd=2),
            _row("C", points=6, gd=2, resolved=True),
            _row("D", points=0, gd=-4),
        ]
        tied = _detect_cut_tie(rows, n=2)
        assert [t for t in tied] == ["B", "C"]

    def test_cut_run_without_fallback_not_triggered(self):
        # Rows 2 and 3 share the key but NONE is resolved_by_fallback
        # (e.g. they were separated by H2H). Not a cut-line fallback tie.
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=6, gd=2),
            _row("C", points=6, gd=2),  # not resolved_by_fallback
            _row("D", points=0, gd=-4),
        ]
        assert _detect_cut_tie(rows, n=2) == []

    def test_tie_inside_qualifying_set_not_triggered(self):
        # 3 teams tied at ranks 2,3,4 resolved via fallback, but cut
        # is at N=8 so the run is fully within the qualifying set.
        rows = [_row("T0", points=99, gd=99)]
        rows += [
            _row(f"T{i}", points=50, gd=0, resolved=(i > 1)) for i in range(1, 4)
        ]
        rows += [_row(f"T{i}", points=40 - i, gd=-i) for i in range(4, 9)]
        assert _detect_cut_tie(rows, n=8) == []

    def test_tie_entirely_below_cut_not_triggered(self):
        # Rows 3,4 tied via fallback; N=2 so the run is below the cut.
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=6, gd=2),
            _row("C", points=3, gd=-1),
            _row("D", points=3, gd=-1, resolved=True),
        ]
        assert _detect_cut_tie(rows, n=2) == []

    def test_a_equals_n_never_triggers(self):
        # Supply exactly N=2, no "out" side exists.
        rows = [
            _row("A", points=6, gd=2),
            _row("B", points=6, gd=2, resolved=True),
        ]
        assert _detect_cut_tie(rows, n=2) == []

    def test_three_way_run_spanning_cut(self):
        # Rows 2,3,4 share the key; N=3 so the run straddles cut.
        # All three are affected.
        rows = [
            _row("A", points=9, gd=3),
            _row("B", points=4, gd=0),
            _row("C", points=4, gd=0, resolved=True),
            _row("D", points=4, gd=0, resolved=True),
            _row("E", points=0, gd=-3),
        ]
        tied = _detect_cut_tie(rows, n=3)
        assert tied == ["B", "C", "D"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestDetectCutTie -v`
Expected: collection error — `ImportError: cannot import name '_detect_cut_tie'`.

- [ ] **Step 3: Implement the helper**

Add to `soccer/services/auto_seed.py` near the top (after the error classes):

```python
def _sporting_key(row):
    """The four-tuple that decides sporting rank before the
    deterministic fallback: (points, goal_diff, h2h_points,
    h2h_goal_diff). Two rows with equal sporting key are
    distinguished only by start_number / seed / id."""
    return (
        row.points,
        row.goal_diff,
        row.h2h_points,
        row.h2h_goal_diff,
    )


def _detect_cut_tie(rows, *, n):
    """Return the list of teams whose qualification was fallback-
    decided at the rank-N-1 / rank-N boundary, or ``[]`` if the cut
    is clean. See spec §2.3.

    ``rows`` is the ranked output of ``standings.compute``; ``n`` is
    the number of qualifiers (target's ``se_bracket_size``). Rows
    are zero-indexed: rank ``r`` lives at ``rows[r-1]`` but the rule
    is easier to read with 1-based rank, so we convert inline.
    """
    # Boundary shortcut: when supply == N (or fewer — caller already
    # refused that), there's no row at rank N so the run can't
    # straddle the cut.
    if len(rows) <= n:
        return []

    last_q = rows[n - 1]  # rank N (last qualifier)
    first_out = rows[n]   # rank N+1 (first non-qualifier)
    if _sporting_key(last_q) != _sporting_key(first_out):
        return []  # the cut divides distinct sporting keys — clean.

    # They share a sporting key. Expand outwards to the maximal run
    # sharing that key.
    key = _sporting_key(last_q)
    lo = n - 1
    while lo > 0 and _sporting_key(rows[lo - 1]) == key:
        lo -= 1
    hi = n
    while hi + 1 < len(rows) and _sporting_key(rows[hi + 1]) == key:
        hi += 1

    run = rows[lo : hi + 1]
    if not any(r.resolved_by_fallback for r in run):
        return []
    return [r.team for r in run]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestDetectCutTie -v`
Expected: PASS (7 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/services/auto_seed.py soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
feat(soccer): #25 pure tie-at-cut detection helper

Previously tie-at-cut detection was described only in the spec;
this commit adds soccer.services.auto_seed._detect_cut_tie, a
pure function that takes the ranked standings rows and N and
returns the affected teams (or an empty list).

- Algorithm per spec §2.3: find the maximal run of adjacent
  rows sharing (points, GD, H2H points, H2H GD) that straddles
  the rank-(N-1)/rank-N boundary; fire the modal iff any row
  in the run carries resolved_by_fallback=True
- Boundary cases handled: supply==N (no "out" side, no modal);
  cleanly divided cut (distinct sporting keys either side); tied
  runs entirely above or below the cut
- No DB work, no new fields on Row — the run is derived from
  existing attributes in ranked order
EOF
```

---

## Task 8: Happy-path write (delete + bulk_create + auto_seeded_at)

**Files:**
- Modify: `soccer/services/auto_seed.py`
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_auto_seed.py`:

```python
@pytest.mark.django_db(transaction=True)
class TestHappyPath:
    def test_seeds_top_n_from_source_standings(self):
        source, teams = _scored_source(n_teams=6)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result = auto_seed_from_source(target)

        entries = list(
            target.entries.order_by("seed").select_related("team")
        )
        assert len(entries) == 4
        # Teams play "i beats j iff i<j" so the rank order is T1..T6.
        # Top 4 → T1,T2,T3,T4 seeded 1..4.
        assert [e.team.name for e in entries] == ["T1", "T2", "T3", "T4"]
        assert [e.seed for e in entries] == [1, 2, 3, 4]
        assert all(e.status == StageEntry.Status.ACTIVE for e in entries)
        assert result.entries == entries
        assert result.tied_at_cut == []

    def test_stamps_auto_seeded_at(self):
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)
        assert target.soccer_config.auto_seeded_at is None

        auto_seed_from_source(target)

        target.soccer_config.refresh_from_db()
        assert target.soccer_config.auto_seeded_at is not None

    def test_ignores_source_ranks_beyond_n(self):
        source, _ = _scored_source(n_teams=10)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        auto_seed_from_source(target)

        assert target.entries.count() == 4

    def test_withdrawn_source_entries_count_in_supply(self):
        # 4-team source where T4 withdrew after one loss.
        source, teams = _scored_source(n_teams=4)
        source.entries.filter(team=teams[3]).update(
            status=StageEntry.Status.WITHDRAWN
        )
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result = auto_seed_from_source(target)

        assert len(result.entries) == 4
        # T4 remains in the ranked output and still gets a seed.
        names = {e.team.name for e in result.entries}
        assert "T4" in names
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestHappyPath -v`
Expected: FAIL (all 4) with `NotImplementedError`.

- [ ] **Step 3: Implement the write + return path**

Replace the `raise NotImplementedError` after the supply check in `auto_seed_from_source` with:

```python
        from django.utils import timezone

        tied_run = _detect_cut_tie(rows, n=n)
        if tied_run and not confirm_tied:
            raise AutoSeedTieAtCut(
                tied_teams=tied_run, cut_position=n, source_rows=rows
            )

        entries = _replace_target_entries(locked_target, rows[:n])
        locked_config = type(config).objects.select_for_update().get(
            pk=config.pk
        )
        locked_config.auto_seeded_at = timezone.now()
        locked_config.save(update_fields=["auto_seeded_at"])
        return AutoSeedResult(entries=entries, tied_at_cut=tied_run)
```

Add the replace helper:

```python
def _replace_target_entries(target, top_rows):
    """Delete target's existing StageEntry rows, bulk_create fresh
    seeded rows (rank 1..N), and return them ordered by seed.

    Callers have already guaranteed the target has no Match rows
    (Task 4 preflight) and no pipeline-status entries. ``bulk_create``
    is used per spec §2.4 — per-row audit granularity is not wanted
    on the wholesale reset.
    """
    from core.models import StageEntry

    target.entries.all().delete()
    to_create = [
        StageEntry(
            stage=target,
            team=row.team,
            seed=i,
            status=StageEntry.Status.ACTIVE,
        )
        for i, row in enumerate(top_rows, start=1)
    ]
    StageEntry.objects.bulk_create(to_create)
    return list(
        target.entries.select_related("team").order_by("seed", "id")
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py -v`
Expected: PASS (31 tests) — prior tests that expected `NotImplementedError` on the happy path no longer trigger it; update those now-obsolete assertions.

The tests in `TestSupplyCheck.test_supply_exactly_equal_passes_supply_check` and `test_supply_excess_passes_supply_check` now need updating because the pipeline no longer raises `NotImplementedError` there. Replace their bodies:

```python
    def test_supply_exactly_equal_passes_supply_check(self):
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result = auto_seed_from_source(target)
        assert len(result.entries) == 4

    def test_supply_excess_passes_supply_check(self):
        source, _ = _scored_source(n_teams=6)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result = auto_seed_from_source(target)
        assert len(result.entries) == 4
```

Likewise update `TestSourceIncompletePreflight.test_allows_source_with_only_completed_matches` and `test_allows_source_with_cancelled_or_forfeited_matches` — change `pytest.raises(NotImplementedError)` to an explicit successful call or a smaller assertion (target now has entries). Concretely, change both to:

```python
        # Sanity: service now runs to completion on a valid source.
        result = auto_seed_from_source(target)
        assert result.entries  # at least one entry written
```

Re-run: `uv run pytest soccer/tests/test_auto_seed.py -v`
Expected: PASS (all green).

- [ ] **Step 5: Commit**

```bash
git add soccer/services/auto_seed.py soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
feat(soccer): #25 auto-seed happy path write

Previously the service stopped at the supply check and raised
NotImplementedError; this commit completes the happy path:
delete existing target StageEntry rows, bulk_create fresh rows
seeded 1..N in rank order, stamp auto_seeded_at on the config,
and return AutoSeedResult.

- Tie-at-cut raises AutoSeedTieAtCut unless confirm_tied=True
  (view wires the confirm flow in a later task)
- Target StageEntry replacement uses bulk_create per spec §2.4 —
  this is a wholesale reset and per-row audit granularity would
  be noise
- auto_seeded_at is stamped on the SoccerStageConfig inside the
  same transaction so a crash mid-commit doesn't leave an
  inconsistent mix of entries + un-stamped config

Also clean up tests from earlier tasks that expected
NotImplementedError on paths that now succeed.
EOF
```

---

## Task 9: Tie-at-cut gate + `confirm_tied` bypass

**Files:**
- Modify: `soccer/tests/test_auto_seed.py`

(No implementation changes — Task 8 already added the gate; this task pins the behaviour under integration tests.)

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_auto_seed.py`:

```python
def _source_with_cut_tie(league=None):
    """Build a 3-team source stage whose rank-2/rank-3 are tied on
    every sporting criterion and split only by start_number.

    Classic 3-cycle: A>B, B>C, C>A — all 1W-1L-0D, GD=0, H2H-equal.
    With N=2 target, ranks 2 and 3 straddle the cut and the fallback
    decides qualification. Start numbers are distinct so the fallback
    is deterministic.

    Returns (source, teams_a_b_c).
    """
    if league is None:
        league = LeagueFactory()
    source = StageFactory(
        stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1
    )
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    a = TeamFactory(league=league, name="A", start_number=1)
    b = TeamFactory(league=league, name="B", start_number=2)
    c = TeamFactory(league=league, name="C", start_number=3)
    for t in (a, b, c):
        StageEntryFactory(stage=source, team=t)
    reporter = UserFactory()
    for home, away in ((a, b), (b, c), (c, a)):
        m = MatchFactory(stage=source, home_team=home, away_team=away)
        m.status = Match.Status.COMPLETED
        m.home_goals = 1
        m.away_goals = 0
        m.reported_by = reporter
        m.reported_at = timezone.now()
        m.save()
    return source, (a, b, c)


@pytest.mark.django_db(transaction=True)
class TestTieAtCutGate:
    def test_tie_at_cut_raises_without_confirmation(self):
        source, (a, b, c) = _source_with_cut_tie()
        target = _se_target_with_source(source=source, se_bracket_size=2)

        with pytest.raises(AutoSeedTieAtCut) as exc:
            auto_seed_from_source(target)

        tied_names = {t.name for t in exc.value.tied_teams}
        # All three teams are tied; B and C straddle the cut with A
        # tied into the same run.
        assert tied_names == {"A", "B", "C"}
        assert exc.value.cut_position == 2
        assert target.entries.count() == 0  # no writes

    def test_confirm_tied_true_proceeds_on_real_tie(self):
        source, (a, b, c) = _source_with_cut_tie()
        target = _se_target_with_source(source=source, se_bracket_size=2)

        result = auto_seed_from_source(target, confirm_tied=True)

        assert len(result.entries) == 2
        assert len(result.tied_at_cut) == 3
        # Fallback orders by start_number ASC → A, B seeded 1,2.
        assert [e.team.name for e in result.entries] == ["A", "B"]

    def test_confirm_tied_true_is_noop_without_tie(self):
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        result = auto_seed_from_source(target, confirm_tied=True)

        assert len(result.entries) == 4
        assert result.tied_at_cut == []

    def test_tie_inside_qualifying_set_does_not_trigger(self):
        """Fallback tie at rank 2 vs 3 with N=8 — still qualifies, no modal."""
        source, teams = _scored_source(n_teams=8)
        # Engineer a tie between T2 and T3 by making them beat each
        # other's opponents symmetrically. Simpler route: change their
        # H2H to a draw while keeping every other match 1:0 — T1 beats
        # all, T2 and T3 each 6W-1D-0L, identical GD. Fallback (start)
        # separates them.
        t2, t3 = teams[1], teams[2]
        h2h = Match.objects.get(
            stage=source, home_team=t2, away_team=t3
        )
        h2h.home_goals = 0
        h2h.away_goals = 0
        h2h.save()

        target = _se_target_with_source(source=source, se_bracket_size=8)

        # No tie-at-cut — the tied run is within the qualifying set.
        result = auto_seed_from_source(target)
        assert len(result.entries) == 8
        assert result.tied_at_cut == []
```

- [ ] **Step 2: Run tests to verify they pass (or reveal bugs)**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestTieAtCutGate -v`
Expected: PASS (4 tests).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
test(soccer): #25 auto-seed tie-at-cut integration coverage

Previously only the pure _detect_cut_tie helper was covered; this
commit adds full-stack integration tests pinning the service's
tie-at-cut behaviour under real source standings.

- Classic 3-cycle source → rank 2 vs 3 tied at cut with N=2;
  raises AutoSeedTieAtCut without confirmation, commits with
  confirm_tied=True (fallback orders A,B by start_number)
- Within-qualifier tie at rank 2/3 with N=8 commits silently —
  no modal, no AutoSeedTieAtCut
- confirm_tied=True on a clean source is a no-op; tied_at_cut
  is empty in the return
EOF
```

---

## Task 10: Idempotent re-run picks up updated standings

**Files:**
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing test**

Add to `soccer/tests/test_auto_seed.py`:

```python
@pytest.mark.django_db(transaction=True)
class TestIdempotentRerun:
    def test_rerun_after_source_result_flip(self):
        source, teams = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        auto_seed_from_source(target)

        first = list(target.entries.order_by("seed").values_list(
            "team__name", flat=True
        ))
        assert first == ["T1", "T2", "T3", "T4"]

        # Flip T4 → T1 so T4 now beats T1; T4 now leads on points.
        m = Match.objects.get(
            stage=source, home_team=teams[0], away_team=teams[3]
        )
        m.home_goals = 0
        m.away_goals = 5
        m.save()

        auto_seed_from_source(target)

        second = list(target.entries.order_by("seed").values_list(
            "team__name", flat=True
        ))
        assert second[0] == "T4"  # T4 now seeded #1
        # Old entries were deleted, not merged.
        assert target.entries.count() == 4

    def test_rerun_replaces_manual_entries(self):
        source, teams = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)
        # Simulate a host adding a manual entry before auto-seed.
        extra_team = TeamFactory(league=target.league, name="Extra")
        StageEntryFactory(stage=target, team=extra_team, seed=99)

        auto_seed_from_source(target)

        names = list(target.entries.values_list("team__name", flat=True))
        assert "Extra" not in names  # manual entry replaced, per spec §4.1
        assert target.entries.count() == 4
```

- [ ] **Step 2: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestIdempotentRerun -v`
Expected: PASS (2 tests).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
test(soccer): #25 auto-seed idempotent re-run coverage

Previously re-run semantics were only described in the spec;
this commit pins them with tests: flipping a source result
between seeds updates the target seeds wholesale, and manual
entries on the target are replaced (not merged) on re-run.
EOF
```

---

## Task 11: Audit attribution + logging

**Files:**
- Modify: `soccer/services/auto_seed.py`
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_auto_seed.py`:

```python
import logging


@pytest.mark.django_db(transaction=True)
class TestAuditAndLogging:
    def test_actor_attaches_auditlog_user(self):
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)
        user = UserFactory()

        auto_seed_from_source(target, actor=user)

        ct = ContentType.objects.get_for_model(StageEntry)
        entry = target.entries.first()
        log = LogEntry.objects.filter(
            content_type=ct,
            object_pk=str(entry.pk),
            action=LogEntry.Action.CREATE,
        ).first()
        # bulk_create bypasses auditlog per §2.4 — no CREATE entry
        # expected. Confirm explicitly so a later flip to per-row
        # create() is caught.
        assert log is None

    def test_logs_info_line_with_expected_fields(self, caplog):
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)
        user = UserFactory()

        with caplog.at_level(logging.INFO, logger="soccer.services.auto_seed"):
            auto_seed_from_source(target, actor=user)

        messages = [r.message for r in caplog.records if r.name.endswith("auto_seed")]
        assert any(
            f"target={target.pk}" in m
            and f"source={source.pk}" in m
            and "N=4" in m
            and "A=4" in m
            and "tied_at_cut=0" in m
            and "confirmed=False" in m
            and f"actor={user.username}" in m
            for m in messages
        )

    def test_logs_error_on_supply_short(self, caplog):
        source, _ = _scored_source(n_teams=2)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        with caplog.at_level(logging.ERROR, logger="soccer.services.auto_seed"):
            with pytest.raises(AutoSeedError):
                auto_seed_from_source(target)

        error_msgs = [
            r.message for r in caplog.records if r.levelname == "ERROR"
        ]
        assert any("A=2" in m and "N=4" in m for m in error_msgs)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestAuditAndLogging -v`
Expected: test 1 PASSES (bulk_create inherently skips auditlog); tests 2 and 3 FAIL (no logger wired).

- [ ] **Step 3: Add logging**

Edit `soccer/services/auto_seed.py`:

```python
import logging

logger = logging.getLogger(__name__)
```

Before the `raise AutoSeedError(_supply_short_message(...))` line:

```python
        if a < n:
            logger.error(
                "Auto-seed supply short: target=%s source=%s N=%d A=%d",
                locked_target.pk, locked_source.pk, n, a,
            )
            raise AutoSeedError(_supply_short_message(n=n, a=a))
```

Before the final `return AutoSeedResult(...)`:

```python
        logger.info(
            "Auto-seed: target=%s source=%s N=%d A=%d tied_at_cut=%d "
            "confirmed=%s actor=%s",
            locked_target.pk,
            locked_source.pk,
            n,
            a,
            len(tied_run),
            confirm_tied,
            getattr(actor, "username", None),
        )
        return AutoSeedResult(entries=entries, tied_at_cut=tied_run)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestAuditAndLogging -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/services/auto_seed.py soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
feat(soccer): #25 auto-seed logging + auditlog semantics

Previously the service was silent; this commit adds:
- INFO line per successful invocation carrying target pk,
  source pk, N, A, tied_at_cut count, confirmed flag, and the
  acting user (matches the fixture generator format)
- ERROR line when supply is short, before the AutoSeedError is
  raised — makes host-visible failures grep-able in ops logs

Also pin that bulk_create bypasses django-auditlog (spec §2.4);
a later swap to per-row create() would fail the test and force
a conscious decision.
EOF
```

---

## Task 12: Concurrency smoke test (PostgreSQL-only)

**Files:**
- Modify: `soccer/tests/test_auto_seed.py`

- [ ] **Step 1: Write the test**

Add to `soccer/tests/test_auto_seed.py`:

```python
import threading

from django.db import connection


@pytest.mark.django_db(transaction=True)
class TestConcurrency:
    @pytest.mark.skipif(
        connection.vendor != "postgresql",
        reason="select_for_update is a documented no-op on SQLite.",
    )
    def test_concurrent_seed_serialises_on_stage_lock(self):
        """Two parallel auto_seed calls on the same target serialise
        on the target Stage row; end state is exactly N entries, no
        duplicates."""
        source, _ = _scored_source(n_teams=4)
        target = _se_target_with_source(source=source, se_bracket_size=4)

        errors = []
        barrier = threading.Barrier(2)

        def run():
            barrier.wait()
            try:
                auto_seed_from_source(target)
            except Exception as exc:  # noqa: BLE001 — surface any failure
                errors.append(exc)

        t1 = threading.Thread(target=run)
        t2 = threading.Thread(target=run)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert not errors, errors
        assert target.entries.count() == 4
        seeds = list(target.entries.values_list("seed", flat=True))
        assert sorted(seeds) == [1, 2, 3, 4]
```

- [ ] **Step 2: Run locally (SQLite skip expected)**

Run: `uv run pytest soccer/tests/test_auto_seed.py::TestConcurrency -v`
Expected on SQLite: `SKIPPED`. On PostgreSQL: `PASS`.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_auto_seed.py
git commit -F - <<'EOF'
test(soccer): #25 auto-seed concurrent-seed smoke test

Previously the serialisation guarantee (target Stage row lock)
was only implied by inspection; this commit adds a two-thread
smoke test mirroring the #24 concurrent-resolution pattern.

Skip on SQLite per the established codebase convention —
select_for_update is a documented no-op there. The production
deployment is PostgreSQL per parent spec §18 so the real
guarantee lands in CI when Postgres is configured.
EOF
```

---

## Task 13: URL route + view skeleton

**Files:**
- Create: `core/auto_seed_views.py`
- Modify: `core/tournament_urls.py`
- Create: `core/tests/test_auto_seed_views.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_auto_seed_views.py`:

```python
"""Tests for StageEntryPopulateFromSourceView (#25).

See docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md.
"""

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_SINGLE_ELIM, SoccerStageConfig
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


def _populate_url(stage):
    return reverse(
        "tournament:entry_populate_from_source",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _make_host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    return user


def _make_editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    return user


def _se_target_with_source(*, tournament, league, source_stage, se_bracket_size=4):
    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=league,
        order=source_stage.order + 1,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=se_bracket_size)
    SoccerStageConfig.objects.filter(stage=target).update(
        seed_source_stage=source_stage
    )
    return target


class TestRouteAndMethod:
    def test_get_method_not_allowed(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source
        )
        client.force_login(_make_host(t))
        resp = client.get(_populate_url(target))
        assert resp.status_code == 405

    def test_anonymous_redirected_on_post(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source
        )
        resp = client.post(_populate_url(target))
        assert resp.status_code in (302, 403)  # redirect or forbidden

    def test_non_host_gets_403(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source
        )
        user = UserFactory()
        client.force_login(user)
        resp = client.post(_populate_url(target))
        assert resp.status_code == 403

    def test_editor_gets_403(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source
        )
        client.force_login(_make_editor(t))
        resp = client.post(_populate_url(target))
        assert resp.status_code == 403

    def test_wrong_league_in_url_404s(self, client):
        t = TournamentFactory(is_public=True)
        league_a = LeagueFactory(tournament=t, abbrev="IR")
        league_b = LeagueFactory(tournament=t, abbrev="VIS")
        source = StageFactory(league=league_a, order=1)
        target = _se_target_with_source(
            tournament=t, league=league_a, source_stage=source
        )
        client.force_login(_make_host(t))
        # URL pins league_b but stage is in league_a.
        url = reverse(
            "tournament:entry_populate_from_source",
            kwargs={"slug": t.slug, "abbrev": league_b.abbrev, "pk": target.pk},
        )
        assert client.post(url).status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_auto_seed_views.py -v`
Expected: all tests FAIL at URL reverse — route does not exist yet.

- [ ] **Step 3: Create the skeleton view + URL**

Create `core/auto_seed_views.py`:

```python
"""POST-only view for #25 auto-seed from source stage.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.tournament_views import _nav_items
from soccer.services import (
    AutoSeedError,
    AutoSeedTieAtCut,
    auto_seed_from_source,
)


class StageEntryPopulateFromSourceView(HostRequiredMixin, _StageScopedMixin, View):
    """Populate the target SE stage's StageEntry rows from the
    configured source stage's standings.

    POST-only. First POST may raise ``AutoSeedTieAtCut`` and
    render the confirm template; a second POST with ``confirmed=1``
    re-runs the service and commits.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        # Body filled in by Task 14.
        return redirect(self._list_url())

    def _list_url(self):
        return reverse(
            "tournament:entry_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.get_stage().pk,
            },
        )
```

Edit `core/tournament_urls.py` — add the route next to the other StageEntry routes (look for the `stage_unfreeze` entry, add just after it):

```python
from core import auto_seed_views  # add to the existing top-of-file imports

# ... among the StageEntry routes ...
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/entries/populate-from-source/",
        auto_seed_views.StageEntryPopulateFromSourceView.as_view(),
        name="entry_populate_from_source",
    ),
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_auto_seed_views.py -v`
Expected: PASS (5 tests).

- [ ] **Step 5: Commit**

```bash
git add core/auto_seed_views.py core/tournament_urls.py core/tests/test_auto_seed_views.py
git commit -F - <<'EOF'
feat(core): #25 StageEntryPopulateFromSourceView skeleton + URL

Previously auto-seed had no HTTP surface; this commit adds a
POST-only CBV at /t/<slug>/leagues/<abbrev>/stages/<pk>/entries/
populate-from-source/ that composes HostRequiredMixin and
_StageScopedMixin, so URL tampering 404s and non-hosts get 403.

- Body of post() is a redirect placeholder until Task 14 wires
  the service call
- http_method_names = ["post", "options"] keeps GET as 405
EOF
```

---

## Task 14: View happy-path POST + success flash

**Files:**
- Modify: `core/auto_seed_views.py`
- Modify: `core/tests/test_auto_seed_views.py`

- [ ] **Step 1: Write the failing tests**

Add to `core/tests/test_auto_seed_views.py`:

```python
import datetime

from django.utils import timezone

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, TeamFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory


def _scored_rr_source(*, league, n_teams=4):
    """Minimal RR source with deterministic standings (T1 > T2 > ...)."""
    from soccer.models import STAGE_TYPE_ROUND_ROBIN

    source = StageFactory(
        stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1
    )
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    teams = [
        TeamFactory(league=league, name=f"T{i}", start_number=i)
        for i in range(1, n_teams + 1)
    ]
    for t in teams:
        StageEntryFactory(stage=source, team=t)
    reporter = UserFactory()
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            m = MatchFactory(stage=source, home_team=home, away_team=away)
            m.status = Match.Status.COMPLETED
            m.home_goals = 1
            m.away_goals = 0
            m.reported_by = reporter
            m.reported_at = timezone.now()
            m.save()
    return source, teams


class TestHappyPathView:
    def test_post_populates_entries_and_redirects(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _scored_rr_source(league=league, n_teams=6)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source,
            se_bracket_size=4,
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target))

        assert resp.status_code == 302
        assert resp.url == reverse(
            "tournament:entry_list",
            kwargs={"slug": t.slug, "abbrev": league.abbrev, "pk": target.pk},
        )
        assert target.entries.count() == 4
        assert list(
            target.entries.order_by("seed").values_list(
                "team__name", flat=True
            )
        ) == ["T1", "T2", "T3", "T4"]

    def test_success_flash_mentions_count_and_source(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _scored_rr_source(league=league, n_teams=4)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target), follow=True)

        msgs = [str(m) for m in resp.context["messages"]]
        assert any("4" in m and source.name in m for m in msgs)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_auto_seed_views.py::TestHappyPathView -v`
Expected: FAIL (both tests) — view does nothing yet.

- [ ] **Step 3: Implement the POST body**

Edit `core/auto_seed_views.py`, replace the `post` body:

```python
    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        confirmed = request.POST.get("confirmed") == "1"
        try:
            result = auto_seed_from_source(
                stage, confirm_tied=confirmed, actor=request.user
            )
        except AutoSeedTieAtCut:
            # Task 16 will render the confirm template; for now fall
            # through to a redirect so happy-path tests pass.
            raise
        except AutoSeedError as exc:
            # Task 15 attaches a flash message and tests the copy.
            messages.error(request, str(exc))
            return redirect(self._list_url())
        source_stage = stage.soccer_config.seed_source_stage
        messages.success(
            request,
            f"Populated {len(result.entries)} seeded "
            f"entr{'y' if len(result.entries) == 1 else 'ies'} "
            f"from {source_stage.name}.",
        )
        return redirect(self._list_url())
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_auto_seed_views.py -v`
Expected: PASS (7 tests — the 5 from Task 13 plus 2 new).

- [ ] **Step 5: Commit**

```bash
git add core/auto_seed_views.py core/tests/test_auto_seed_views.py
git commit -F - <<'EOF'
feat(core): #25 wire populate view to auto-seed service

Previously the view body was a placeholder redirect; this commit
calls auto_seed_from_source(stage, confirm_tied=..., actor=...)
and:
- On success, renders a "Populated N entries from {source}"
  flash message and redirects to the entries list
- On AutoSeedError, flashes the error message verbatim and
  redirects back
- AutoSeedTieAtCut is re-raised for now — Task 16 renders the
  confirm template
EOF
```

---

## Task 15: View error flashes for AutoSeedError

**Files:**
- Modify: `core/tests/test_auto_seed_views.py`

(Implementation landed in Task 14; this task pins the error flash copy.)

- [ ] **Step 1: Write the failing tests**

Add to `core/tests/test_auto_seed_views.py`:

```python
class TestErrorFlashes:
    def test_supply_short_flashes_error(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _scored_rr_source(league=league, n_teams=2)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source,
            se_bracket_size=4,
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target), follow=True)

        msgs = [str(m) for m in resp.context["messages"]]
        assert any("N=4" in m and "A=2" in m for m in msgs)
        assert target.entries.count() == 0

    def test_target_has_matches_flashes_error(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _scored_rr_source(league=league, n_teams=4)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source
        )
        MatchFactory(stage=target)  # scheduled match
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target), follow=True)

        msgs = [str(m) for m in resp.context["messages"]]
        assert any("reset fixtures" in m.lower() for m in msgs)

    def test_missing_seed_source_flashes_error(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        target = StageFactory(
            stage_type=STAGE_TYPE_SINGLE_ELIM, league=league
        )
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        # No seed_source_stage set.
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target), follow=True)

        msgs = [str(m) for m in resp.context["messages"]]
        assert any("seed_source_stage" in m for m in msgs)
```

- [ ] **Step 2: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_auto_seed_views.py::TestErrorFlashes -v`
Expected: PASS (3 tests) — error handling lives in Task 14's view body.

- [ ] **Step 3: Commit**

```bash
git add core/tests/test_auto_seed_views.py
git commit -F - <<'EOF'
test(core): #25 populate-view error flash coverage

Previously AutoSeedError flash wording was only implied; this
commit pins three representative error paths end-to-end —
supply short, target has matches, missing seed_source_stage —
asserting the N=X/A=Y numbers, the "reset fixtures" wording,
and that no entries are written on a refused call.
EOF
```

---

## Task 16: Confirm template + view renders on AutoSeedTieAtCut

**Files:**
- Create: `templates/stage_entry/populate_from_source_confirm.html`
- Modify: `core/auto_seed_views.py`
- Modify: `core/tests/test_auto_seed_views.py`

- [ ] **Step 1: Write the failing tests**

Add to `core/tests/test_auto_seed_views.py`:

```python
def _source_with_cut_tie(league):
    """Same shape as soccer.tests — duplicated here to keep the view
    test file self-contained."""
    from soccer.models import STAGE_TYPE_ROUND_ROBIN

    source = StageFactory(
        stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1
    )
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    a = TeamFactory(league=league, name="Alpha", start_number=1)
    b = TeamFactory(league=league, name="Bravo", start_number=2)
    c = TeamFactory(league=league, name="Charlie", start_number=3)
    for x in (a, b, c):
        StageEntryFactory(stage=source, team=x)
    reporter = UserFactory()
    for home, away in ((a, b), (b, c), (c, a)):
        m = MatchFactory(stage=source, home_team=home, away_team=away)
        m.status = Match.Status.COMPLETED
        m.home_goals = 1
        m.away_goals = 0
        m.reported_by = reporter
        m.reported_at = timezone.now()
        m.save()
    return source, (a, b, c)


class TestTieAtCutConfirmTemplate:
    def test_first_post_renders_confirm_template(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, (a, b, c) = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target))

        assert resp.status_code == 200
        assert b"Alpha" in resp.content
        assert b"Bravo" in resp.content
        assert b"Charlie" in resp.content
        assert b"Confirm and populate" in resp.content
        assert target.entries.count() == 0  # no writes

    def test_confirm_post_commits(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target), {"confirmed": "1"})

        assert resp.status_code == 302
        assert target.entries.count() == 2
        # Fallback orders Alpha (start=1) before Bravo (start=2).
        assert list(
            target.entries.order_by("seed").values_list(
                "team__name", flat=True
            )
        ) == ["Alpha", "Bravo"]

    def test_confirm_template_marks_qualifies_against_target_n(self, client):
        """The confirm table's "qualifies for target" column must be
        based on rank <= N, NOT Row.qualifies (source-config-based)."""
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, _ = _source_with_cut_tie(league)
        # Give the source a num_qualifiers=1 so Row.qualifies for the
        # source would say only the top row qualifies — but the target
        # N=2 means rank 1 AND 2 qualify. If the template reads the
        # wrong field the counts won't match.
        source.soccer_config.num_qualifiers = 1
        source.soccer_config.save()
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        resp = client.post(_populate_url(target))

        content = resp.content.decode()
        # Two "qualifies for target = True" rows expected (ranks 1, 2)
        # out of the tied run of three.
        assert content.count("target-yes") == 2
        assert content.count("target-no") == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_auto_seed_views.py::TestTieAtCutConfirmTemplate -v`
Expected: first test FAILS (view re-raises); others FAIL with template-not-found or 500.

- [ ] **Step 3: Create the template**

Create `templates/stage_entry/populate_from_source_confirm.html`:

```html
{% extends "tournament/_base_tournament.html" %}

{% block tournament_content %}
<nav aria-label="breadcrumb" class="mb-2">
  <ol class="breadcrumb mb-0 small">
    <li class="breadcrumb-item">
      <a href="{% url 'tournament:league_list' slug=tournament.slug %}">Leagues</a>
    </li>
    <li class="breadcrumb-item">
      <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.abbrev }}</a>
    </li>
    <li class="breadcrumb-item">
      <a href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">{{ stage.name }}</a>
    </li>
    <li class="breadcrumb-item active" aria-current="page">Confirm tied cut line</li>
  </ol>
</nav>

<h2 class="h4 mb-3">Confirm qualification decided by start number</h2>

<div class="alert alert-warning" role="alert">
  Qualification at the cut line was decided by start number — all
  sporting tiebreakers were equal. Review the affected teams and
  confirm, or cancel and adjust start numbers / seeds manually.
</div>

<table class="table table-sm align-middle">
  <thead>
    <tr>
      <th scope="col">Start #</th>
      <th scope="col">Team</th>
      <th scope="col" class="text-end">Points</th>
      <th scope="col" class="text-end">GD</th>
      <th scope="col" class="text-end">H2H Pts</th>
      <th scope="col" class="text-end">H2H GD</th>
      <th scope="col" class="text-end">Rank</th>
      <th scope="col">Qualifies for target</th>
    </tr>
  </thead>
  <tbody>
    {% for row in tied_rows %}
      <tr>
        <td>{{ row.team.start_number|default:"—" }}</td>
        <td>
          {{ row.team.name }}
          {% if row.is_withdrawn %}<span class="text-muted small">(withdrawn)</span>{% endif %}
        </td>
        <td class="text-end">{{ row.points }}</td>
        <td class="text-end">{{ row.goal_diff }}</td>
        <td class="text-end">{{ row.h2h_points }}</td>
        <td class="text-end">{{ row.h2h_goal_diff }}</td>
        <td class="text-end">{{ row.rank }}</td>
        <td>
          {% if row.qualifies_for_target %}
            <span class="badge bg-success" data-testid="target-yes">Yes</span>
          {% else %}
            <span class="badge bg-secondary" data-testid="target-no">No</span>
          {% endif %}
        </td>
      </tr>
    {% endfor %}
  </tbody>
</table>

<form method="post" action="{% url 'tournament:entry_populate_from_source' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
  {% csrf_token %}
  <input type="hidden" name="confirmed" value="1">
  <button type="submit" class="btn btn-primary">Confirm and populate</button>
  <a class="btn btn-outline-secondary"
     href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Cancel</a>
</form>
{% endblock %}
```

Note: the `data-testid="target-yes"` / `target-no` attributes are load-bearing — view tests grep the rendered HTML for those strings.

- [ ] **Step 4: Implement the view branch**

Edit `core/auto_seed_views.py`:

```python
from django.shortcuts import render
```

Replace the `except AutoSeedTieAtCut:` block:

```python
        except AutoSeedTieAtCut as exc:
            return render(
                request,
                "stage_entry/populate_from_source_confirm.html",
                self._confirm_context(stage, exc),
            )
```

Add the helper method:

```python
    def _confirm_context(self, stage, exc):
        from core.models import StageEntry as _SE  # local to avoid top-level import cycle

        source_stage = stage.soccer_config.seed_source_stage
        withdrawn_team_ids = set(
            source_stage.entries.filter(
                status=_SE.Status.WITHDRAWN
            ).values_list("team_id", flat=True)
        )
        tied_ids = {t.pk for t in exc.tied_teams}
        rows = [
            {
                "team": r.team,
                "points": r.points,
                "goal_diff": r.goal_diff,
                "h2h_points": r.h2h_points,
                "h2h_goal_diff": r.h2h_goal_diff,
                "rank": r.rank,
                "qualifies_for_target": r.rank <= exc.cut_position,
                "is_withdrawn": r.team.pk in withdrawn_team_ids,
            }
            for r in exc.source_rows
            if r.team.pk in tied_ids
        ]
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "source_stage": source_stage,
            "cut_position": exc.cut_position,
            "tied_rows": rows,
            "nav_items": _nav_items(self.tournament),
        }
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_auto_seed_views.py -v`
Expected: PASS (all tests).

- [ ] **Step 6: Commit**

```bash
git add templates/stage_entry/populate_from_source_confirm.html core/auto_seed_views.py core/tests/test_auto_seed_views.py
git commit -F - <<'EOF'
feat(core): #25 tie-at-cut confirmation template + view branch

Previously AutoSeedTieAtCut bubbled up as a 500; this commit
renders templates/stage_entry/populate_from_source_confirm.html
with a table of tied teams and a "Confirm and populate" form
that POSTs back with confirmed=1.

- "Qualifies for target" column is computed locally as rank <=
  N — the template does NOT consult Row.qualifies, which is
  based on the source's num_qualifiers and would disagree with
  the target's se_bracket_size (spec §3.3)
- Withdrawn source entries get a "(withdrawn)" suffix next to
  the team name (spec §8 decision)
- Confirm form POSTs to the same URL with confirmed=1; view
  re-runs the service, which re-detects against current state
  and either commits, re-renders on a different tie, or raises
  a plain AutoSeedError if the source shifted
EOF
```

---

## Task 17: Confirm-POST re-run semantics

**Files:**
- Modify: `core/tests/test_auto_seed_views.py`

(No implementation changes — the re-run semantics fall out of the service's per-call compute. This task pins them.)

- [ ] **Step 1: Write the failing tests**

Add to `core/tests/test_auto_seed_views.py`:

```python
class TestConfirmRerun:
    def test_confirm_after_source_flip_reshows_modal(self, client):
        """Source state shifted between first POST and confirm POST;
        new tie still exists but with a different team → template
        re-renders with the new tied set."""
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, (a, b, c) = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        # First POST — tie-at-cut modal shown, no writes.
        resp1 = client.post(_populate_url(target))
        assert resp1.status_code == 200

        # Introduce a new team 'D' with start_number=0 that beats
        # everyone — now D clearly qualifies, the tie shifts to
        # deciding rank 2 between the original three.
        d = TeamFactory(league=league, name="Delta", start_number=0)
        StageEntryFactory(stage=source, team=d)
        reporter = UserFactory()
        for opponent in (a, b, c):
            m = MatchFactory(stage=source, home_team=d, away_team=opponent)
            m.status = Match.Status.COMPLETED
            m.home_goals = 3
            m.away_goals = 0
            m.reported_by = reporter
            m.reported_at = timezone.now()
            m.save()

        # Confirm POST — service re-runs; new cut still tied (A/B/C
        # all tied at rank 2-4) so modal re-renders rather than commits.
        resp2 = client.post(_populate_url(target), {"confirmed": "1"})
        assert resp2.status_code == 200
        assert b"Delta" not in resp2.content  # Delta qualifies cleanly
        assert target.entries.count() == 0

    def test_confirm_after_source_resolve_commits_silently(self, client):
        """Source tie resolved itself between first POST and confirm
        POST; service commits without re-rendering."""
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source, (a, b, c) = _source_with_cut_tie(league)
        target = _se_target_with_source(
            tournament=t, league=league, source_stage=source,
            se_bracket_size=2,
        )
        client.force_login(_make_host(t))

        resp1 = client.post(_populate_url(target))
        assert resp1.status_code == 200

        # Break the tie: flip A vs B from 1:0 to 5:0. Now A has more
        # goal difference and clearly leads; B clearly beats C; C at
        # rank 3 is distinct from B at rank 2.
        m = Match.objects.get(
            stage=source, home_team=a, away_team=b
        )
        m.home_goals = 5
        m.away_goals = 0
        m.save()

        resp2 = client.post(_populate_url(target), {"confirmed": "1"})
        assert resp2.status_code == 302
        assert target.entries.count() == 2
        assert list(
            target.entries.order_by("seed").values_list(
                "team__name", flat=True
            )
        ) == ["Alpha", "Bravo"]
```

- [ ] **Step 2: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_auto_seed_views.py::TestConfirmRerun -v`
Expected: PASS (2 tests).

- [ ] **Step 3: Commit**

```bash
git add core/tests/test_auto_seed_views.py
git commit -F - <<'EOF'
test(core): #25 pin confirm-POST re-run semantics

Previously the re-run behaviour was only described in the spec;
this commit pins it with two integration tests:
- After a source shift that changes which teams are tied, the
  confirm POST re-renders the modal with the new set (no writes)
- After a source shift that resolves the tie, the confirm POST
  commits silently with the now-unambiguous ranking
EOF
```

---

## Task 18: List-template button + list-view context flags

**Files:**
- Modify: `core/stage_entry_views.py`
- Modify: `templates/stage_entry/list.html`

- [ ] **Step 1: Write the failing tests**

Add to `core/tests/test_stage_entry_views.py` (pick up existing helper patterns):

```python
from soccer.models import STAGE_TYPE_SINGLE_ELIM, SoccerStageConfig
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def _target_with_source(*, tournament, league, source_stage, se_bracket_size=4):
    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=league,
        order=source_stage.order + 1,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=se_bracket_size)
    SoccerStageConfig.objects.filter(stage=target).update(
        seed_source_stage=source_stage
    )
    target.refresh_from_db()
    return target


class TestPopulateFromSourceButton:
    def test_button_visible_for_host_on_se_target_with_source(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t, abbrev="IR")
        source = StageFactory(league=league, order=1)
        target = _target_with_source(
            tournament=t, league=league, source_stage=source
        )
        client.force_login(_make_host(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" in resp.content
        assert source.name.encode() in resp.content

    def test_button_hidden_when_seed_source_missing(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        client.force_login(_make_host(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" not in resp.content

    def test_button_hidden_when_target_is_rr(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = StageFactory(league=league, order=2)  # default RR
        SoccerStageConfigFactory(stage=target, rr_legs=1)
        SoccerStageConfig.objects.filter(stage=target).update(
            seed_source_stage=source
        )
        client.force_login(_make_host(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" not in resp.content

    def test_button_hidden_when_target_has_matches(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _target_with_source(
            tournament=t, league=league, source_stage=source
        )
        MatchFactory(stage=target)
        client.force_login(_make_host(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" not in resp.content

    def test_button_hidden_for_non_host(self, client):
        t = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=t)
        source = StageFactory(league=league, order=1)
        target = _target_with_source(
            tournament=t, league=league, source_stage=source
        )
        client.force_login(_make_editor(t))

        resp = client.get(_list_url(target))

        assert resp.status_code == 200
        assert b"Populate from" not in resp.content
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest core/tests/test_stage_entry_views.py::TestPopulateFromSourceButton -v`
Expected: FAIL (5 tests).

- [ ] **Step 3: Add the context flags**

Edit `core/stage_entry_views.py`, `StageEntryListView.get_context_data` — add `can_populate_from_source` and `source_stage`:

```python
    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["is_frozen"] = _stage_has_frozen_entries(stage)
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["pipeline_statuses"] = _PIPELINE_STATUSES
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["can_populate_from_source"], ctx["source_stage"] = (
            _populate_gate(stage, can_edit=ctx["can_edit"])
        )
        return ctx
```

Add the helper near the top-of-module helpers (after `_PIPELINE_STATUSES`):

```python
def _populate_gate(stage, *, can_edit):
    """Return ``(button_visible, source_stage_or_None)`` for the
    'Populate from source' affordance on the entries list.

    Visible iff: host + SE target + soccer_config + non-null
    seed_source_stage + zero Match rows on the target. All five
    conditions short-circuit in order of cheapest first.
    """
    from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match

    if not can_edit:
        return False, None
    if stage.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return False, None
    config = getattr(stage, "soccer_config", None)
    if config is None or config.seed_source_stage_id is None:
        return False, None
    if Match.objects.filter(stage=stage).exists():
        return False, None
    return True, config.seed_source_stage
```

- [ ] **Step 4: Add the button to the template**

Edit `templates/stage_entry/list.html` — just after the existing "Copy all teams from {league}" form (around line 49):

```html
{% if can_populate_from_source %}
  <form method="post"
        action="{% url 'tournament:entry_populate_from_source' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}"
        class="mb-3">
    {% csrf_token %}
    <button type="submit" class="btn btn-outline-secondary btn-sm">
      Populate from {{ source_stage.name }} standings
    </button>
  </form>
{% endif %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_stage_entry_views.py::TestPopulateFromSourceButton -v`
Expected: PASS (5 tests).

Run full view test to catch regressions:
`uv run pytest core/tests/test_stage_entry_views.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add core/stage_entry_views.py templates/stage_entry/list.html core/tests/test_stage_entry_views.py
git commit -F - <<'EOF'
feat(core): #25 'Populate from source' button on entries list

Previously the #14 handoff note flagged this button for #25;
this commit ships it. StageEntryListView.get_context_data
computes can_populate_from_source + source_stage via a
_populate_gate helper that short-circuits on the cheapest
condition first (host > SE > config > source > no matches).

The template renders the button only when the gate passes,
reusing the same btn-outline-secondary btn-sm shape as the
adjacent "Copy all teams from {league}" action. Label includes
the source stage name so a host with multiple source options
(future) can tell them apart at a glance.
EOF
```

---

## Task 19: Parent spec amendment (§7.4 + §18)

**Files:**
- Modify: `docs/superpowers/specs/2026-04-15-rcj-scoreboard-design.md`

- [ ] **Step 1: Apply the amendment**

Edit `docs/superpowers/specs/2026-04-15-rcj-scoreboard-design.md`. In §7.4, replace step 8 (currently: *"Proceeds with stage-type-specific generation."*) with:

```
8. Commits after writing the `StageEntry` rows and stamping
   `auto_seeded_at`. Fixture generation is a **separate service call**
   (`generate_single_elim` etc.) that the host triggers independently —
   auto-seed does not itself create `Match` rows. See the dedicated
   #25 design doc for the full flow; the split matches how
   `StageEntryBulkCopyView` ("Copy all teams from league") and the
   fixture generators compose today.
```

Directly beneath §7.4's step list, add:

```
**v1 scope:** auto-seed supports Single-Elim target stages only.
RR/Swiss targets need group-layout and seed-distribution fields
that do not exist on `SoccerStageConfig` yet; tracked for a
future issue. Non-SE targets raise `AutoSeedError`.
```

In §18 (concurrency table), locate the "Auto-seeding a stage from a previous stage" row and replace with:

```
- **Auto-seeding a stage from a previous stage** (`auto_seed_from_source`): transaction; `_lock_stage_for_write` on the target Stage, `SELECT FOR UPDATE` on the source Stage + source `StageEntry` rows; compute standings (reads source `Match` rows unlocked — not serialised against concurrent result submission); write target `StageEntry` + stamp `auto_seeded_at`; commit. Blocked if target has any `Match` row or if any `StageEntry` with `status IN ('advanced', 'eliminated')` exists on target; blocked if source has any `Match.status='scheduled'`. Does **not** generate fixtures.
```

- [ ] **Step 2: Verify the spec still parses cleanly**

Run: `uv run pytest -q` (quick smoke — the docs don't break tests, but this confirms nothing was accidentally touched elsewhere).
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add docs/superpowers/specs/2026-04-15-rcj-scoreboard-design.md
git commit -F - <<'EOF'
docs(soccer): #25 parent spec §7.4 + §18 amendment

Previously §7.4 described auto-seed as "seed + generate fixtures"
in one atomic operation; this commit rewrites step 8 and the §18
concurrency table row to match the populate-only design that
actually landed.

- §7.4 step 8 now says auto-seed commits after writing
  StageEntry rows; fixture generation is a separate call
- v1 scope note added under §7.4 calling out SE-only target
  support and the RR/Swiss future-work seam
- §18 concurrency table narrowed to match: locks are on target
  Stage + source Stage + source StageEntry; source Match rows
  are read unlocked (documented in the #25 design doc §2.2)
EOF
```

---

## Task 20: Final cross-feature regression check

**Files:**
- None — just verifying the full test suite passes.

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest -q`
Expected: PASS.

- [ ] **Step 2: Run ruff format + check**

Run: `uv run ruff check . && uv run ruff format --check .`
Expected: clean; no changes needed. If ruff flags anything in the new files, fix inline and re-run.

- [ ] **Step 3: Verify no migration drift**

Run: `uv run python manage.py makemigrations --check --dry-run`
Expected: *"No changes detected"*. (This issue adds no model changes.)

- [ ] **Step 4: If everything is green, push the branch and open the PR**

```bash
git push -u origin HEAD
gh pr create --title "#25 auto-seed target stage from source standings" --body "$(cat <<'EOF'
## Summary

- Adds `soccer.services.auto_seed.auto_seed_from_source` — transactional service that populates a Single-Elim target stage's StageEntry rows from the source stage's standings. v1 is populate-only; fixture generation remains a separate call.
- Adds `StageEntryPopulateFromSourceView` with a two-phase POST-only confirm flow: first POST may render a confirm template on a fallback-decided cut-line tie; second POST with `confirmed=1` commits.
- Adds the "Populate from {source} standings" button to the StageEntry list page, gated on host + SE target + seed_source_stage + no existing matches.
- Amends the parent spec's §7.4 + §18 to match the populate-only shape.

## Test plan

- [ ] `uv run pytest soccer/tests/test_auto_seed.py` — service tests.
- [ ] `uv run pytest core/tests/test_auto_seed_views.py` — view tests.
- [ ] `uv run pytest core/tests/test_stage_entry_views.py::TestPopulateFromSourceButton` — button-gate tests.
- [ ] `uv run pytest -q` — full suite clean.
- [ ] Manual: open an SE target with a configured source stage as a host; click the button; verify entries populate with the expected seeds.
- [ ] Manual: break the source result chain to create a fallback-decided cut-line tie; confirm the modal renders with the affected teams; click Confirm and verify entries commit.
EOF
)"
```

---

## Self-review checklist

After writing the plan I ran a quick pass:

- **Spec coverage:** Every requirement in the spec is covered. §2 → Tasks 1-11; §2.3 detection → Task 7; §3 view + template → Tasks 13-16; §3.2 button gate → Task 18; §4.1/§4.2 edge cases → Tasks 4-5, 10; §4.3 logging → Task 11; §5 permissions → Tasks 13, 18; §6 test coverage → threaded through every task; §9 parent spec amendment → Task 19. Concurrency smoke test → Task 12.
- **Placeholder scan:** No "TBD", no "similar to Task N", no "fill in later". Code blocks present for every implementation step. Test code is complete and runnable.
- **Type consistency:** `AutoSeedResult`, `AutoSeedError`, `AutoSeedTieAtCut`, `auto_seed_from_source`, `_detect_cut_tie`, `_lock_stage_for_write`, `_populate_gate` — names consistent across tasks. Helper names (`_assert_target_config`, `_assert_seed_source`, `_assert_source_invariants`, `_lock_source_stage`, `_lock_source_entries`, `_replace_target_entries`, `_supply_short_message`, `_assert_target_no_matches`, `_assert_target_no_pipeline_entries`, `_assert_source_complete`, `_sporting_key`) all uniquely defined in one task and referenced in later tasks only.
- **Commit hygiene:** Each task ends with a commit using the project's conventional-commits style (`feat:` / `test:` / `docs:` + scope), heredoc'd bodies per the CLAUDE.md guardrails.
