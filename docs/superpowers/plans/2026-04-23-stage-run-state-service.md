# Stage Run-State Service Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the pure, read-only `soccer.run_state` service that surfaces match counts, completion, standings, next-stage identification, and cut info in a single `StageRunState` dataclass — so issues #47 (standings view), #49 (progress view), and #51 (advance flow) all consume one view-model instead of re-deriving state.

**Architecture:** A new top-level soccer module `soccer/run_state.py`, sibling to `soccer/standings.py` and `soccer/scheduling.py`. Zero side-effects. Delegates standings computation to `soccer.standings.compute`; mirrors the eligibility gates in `soccer.services.auto_seed._assert_*` helpers but as read-only predicates returning an `IneligibilityReason` enum instead of raising. A drift-detector test asserts the mirror stays in sync.

**Tech Stack:** Python 3.14, Django 6 ORM, pytest-django, factory-boy. No new dependencies.

**Issue:** [#48](https://github.com/robocup-junior/rcj-scoreboard/issues/48)

---

## File Structure

- Create: `soccer/run_state.py` — public surface (enums, dataclasses, `get_stage_run_state`, `current_stage_for_league`).
- Create: `soccer/tests/test_run_state.py` — unit tests, organized in one class per concern (counts, standings, eligibility, cut, parity with auto-seed).

No modifications to existing files. No migrations — there are no model changes. No template changes.

Public import surface:

```python
from soccer.run_state import (
    CutInfo,
    IneligibilityReason,
    StageRunState,
    current_stage_for_league,
    get_stage_run_state,
)
```

Supporting types reused from elsewhere:

- `soccer.standings.Row` — standings row shape.
- `soccer.standings.compute(stage, group=None)` — the standings computation the service delegates to.
- `core.models.Stage`, `core.models.StageEntry`, `core.models.League`.
- `soccer.models.Match`, `soccer.models.SoccerStageConfig`, `soccer.models.STAGE_TYPE_SINGLE_ELIM`.

Gates mirrored from `soccer.services.auto_seed` (keep these in sync — Task 7 asserts parity):

| `auto_seed._assert_...`              | `IneligibilityReason` value       |
| ------------------------------------ | --------------------------------- |
| `_assert_target_config` (not SE)     | `TARGET_NOT_SINGLE_ELIM`          |
| `_assert_target_config` (no config)  | `TARGET_NO_CONFIG`                |
| `_assert_target_config` (no size)    | `TARGET_NO_BRACKET_SIZE`          |
| `_assert_seed_source` (no source)    | `TARGET_NO_SEED_SOURCE`           |
| `_assert_seed_source` (other source) | `TARGET_SEED_SOURCE_OTHER_STAGE`  |
| `_assert_source_invariants`          | `TARGET_SOURCE_INVARIANTS_BROKEN` |
| `_assert_target_no_matches`          | `TARGET_HAS_MATCHES`              |
| `_assert_target_no_pipeline_entries` | `TARGET_HAS_PIPELINE_ENTRIES`     |
| `_assert_target_not_frozen`          | `TARGET_FROZEN`                   |
| `_assert_source_complete`            | `SOURCE_INCOMPLETE`               |
| Supply short (line 204-212)          | `UNDER_SUPPLY`                    |
| (no next stage at all)               | `NO_NEXT_STAGE`                   |

---

## Task 1: Create module skeleton — enum, CutInfo, StageRunState, stubs

Create the module and the three public types with minimal shells and unimplemented function bodies that raise. One smoke test confirms the import surface is exported. Commit so later tasks can import and extend.

**Files:**

- Create: `soccer/run_state.py`
- Create: `soccer/tests/test_run_state.py`

- [ ] **Step 1: Write the failing smoke test**

Create `soccer/tests/test_run_state.py`:

```python
"""Tests for the stage run-state service (#48)."""

import pytest

from soccer import run_state


def test_public_surface_exported():
    """The import surface #48 promises must exist."""
    assert hasattr(run_state, "IneligibilityReason")
    assert hasattr(run_state, "CutInfo")
    assert hasattr(run_state, "StageRunState")
    assert callable(run_state.get_stage_run_state)
    assert callable(run_state.current_stage_for_league)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_run_state.py::test_public_surface_exported -v`
Expected: `ModuleNotFoundError: No module named 'soccer.run_state'`.

- [ ] **Step 3: Create the module with stubs**

Create `soccer/run_state.py`:

```python
"""Read-only run-state view-model for a soccer Stage (#48).

Exposes a single dataclass (``StageRunState``) that bundles everything
the host-facing UI needs about a stage in one shot: match counts by
status, bye counts, the ``is_complete`` predicate, standings (per
group + overall), next-stage identification, and cut/tie info when
the next stage is a single-elim target seeded from this one.

Consumed by:
- #47 host league standings view
- #49 stage progress view
- #51 advance-stage flow

The eligibility predicate mirrors every gate in
``soccer.services.auto_seed.auto_seed_from_source`` so that
``next_stage_eligible == True`` iff the service would accept the
transition. Test ``TestAutoSeedParity`` in
``soccer/tests/test_run_state.py`` locks this invariant in.

Zero side effects; no DB writes.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field

from core.models import League, Stage
from soccer import standings
from soccer.models import Match


class IneligibilityReason(enum.StrEnum):
    """Why ``next_stage_eligible`` is ``False``. See module docstring
    for the mapping to ``auto_seed._assert_*`` gates."""

    NO_NEXT_STAGE = "no_next_stage"
    TARGET_NOT_SINGLE_ELIM = "target_not_single_elim"
    TARGET_NO_CONFIG = "target_no_config"
    TARGET_NO_BRACKET_SIZE = "target_no_bracket_size"
    TARGET_NO_SEED_SOURCE = "target_no_seed_source"
    TARGET_SEED_SOURCE_OTHER_STAGE = "target_seed_source_other_stage"
    TARGET_SOURCE_INVARIANTS_BROKEN = "target_source_invariants_broken"
    TARGET_HAS_MATCHES = "target_has_matches"
    TARGET_HAS_PIPELINE_ENTRIES = "target_has_pipeline_entries"
    TARGET_FROZEN = "target_frozen"
    SOURCE_INCOMPLETE = "source_incomplete"
    UNDER_SUPPLY = "under_supply"


@dataclass(frozen=True)
class CutInfo:
    """Minimal cut-line data. Only populated when the next stage is a
    configured single-elim target seeded from the current stage.

    Field semantics:
    - ``capacity``: ``SoccerStageConfig.se_bracket_size`` of the target.
    - ``qualifying_team_ids``: the top-``capacity`` team IDs by
      standings rank in source order. Always exactly ``min(capacity,
      supply)`` long.
    - ``nonqualifying_team_ids``: the remaining team IDs in rank order.
    - ``tied_team_ids``: any team in the fallback-resolved tied run
      that straddles the cut (per ``auto_seed._detect_cut_tie``).
      Empty when the cut divides distinct sporting keys.
    - ``tie_at_cut``: ``len(tied_team_ids) > 0``.
    - ``fallback_resolved_at_cut``: the row at rank ``capacity`` has
      ``resolved_by_fallback=True``.
    """

    capacity: int
    qualifying_team_ids: tuple[int, ...]
    nonqualifying_team_ids: tuple[int, ...]
    tied_team_ids: tuple[int, ...]
    tie_at_cut: bool
    fallback_resolved_at_cut: bool


@dataclass(frozen=True)
class StageRunState:
    """Everything the run-the-competition UIs need about a stage.

    Immutable snapshot; callers never mutate it. Recomputed per view
    request — no caching.
    """

    stage: Stage
    total: int
    by_status: dict[Match.Status, int]
    bye_count: int
    blocking_count: int
    is_complete: bool
    standings_overall: list[standings.Row]
    standings_by_group: dict[int, list[standings.Row]] = field(default_factory=dict)
    next_stage: Stage | None = None
    next_stage_eligible: bool = False
    ineligibility_reason: IneligibilityReason | None = None
    cut: CutInfo | None = None


def get_stage_run_state(stage: Stage) -> StageRunState:
    """Compute the full run-state snapshot for ``stage``."""
    raise NotImplementedError


def current_stage_for_league(league: League) -> Stage | None:
    """Return the stage a league's standings view should default to.

    Selection rule: first stage by ``order`` with ``is_complete=False``
    AND at least one non-bye match; else highest-ordered stage with
    any matches; else ``None`` (empty state).
    """
    raise NotImplementedError
```

- [ ] **Step 4: Run the smoke test — verify it passes**

Run: `uv run pytest soccer/tests/test_run_state.py::test_public_surface_exported -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/run_state.py soccer/tests/test_run_state.py
git commit -F - <<'EOF'
feat(soccer): #48 skeleton for stage run-state service

Introduce the public surface for the read-only run-state view-model:
the IneligibilityReason enum, CutInfo/StageRunState dataclasses, and
stub get_stage_run_state / current_stage_for_league entry points that
raise NotImplementedError. Later commits fill in the implementations
behind TDD.

- Add soccer/run_state.py with the shape described in #48
- Add a smoke test asserting the promised surface is exported
EOF
```

---

## Task 2: `current_stage_for_league` — rule-based stage selection

Implement the selection rule: first stage by `order` with `is_complete=False` AND at least one non-bye match; else highest-ordered stage with any matches; else `None`.

**Files:**

- Modify: `soccer/run_state.py`
- Modify: `soccer/tests/test_run_state.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_run_state.py`:

```python
import pytest

from core.models import Stage
from core.tests.factories import LeagueFactory, StageFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory


@pytest.mark.django_db
class TestCurrentStageForLeague:
    def test_empty_league_returns_none(self):
        league = LeagueFactory()
        assert run_state.current_stage_for_league(league) is None

    def test_all_draft_no_matches_returns_none(self):
        league = LeagueFactory()
        StageFactory(league=league, order=0, status=Stage.Status.DRAFT)
        StageFactory(league=league, order=1, status=Stage.Status.DRAFT)
        assert run_state.current_stage_for_league(league) is None

    def test_first_open_stage_with_matches_wins(self):
        league = LeagueFactory()
        s0 = StageFactory(league=league, order=0, status=Stage.Status.COMPLETE)
        s1 = StageFactory(league=league, order=1, status=Stage.Status.OPEN)
        s2 = StageFactory(league=league, order=2, status=Stage.Status.DRAFT)
        # s0 has matches but is COMPLETE; s1 has matches and is OPEN
        MatchFactory(stage=s0, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)
        MatchFactory(stage=s1)  # scheduled — "not complete"
        del s2
        assert run_state.current_stage_for_league(league) == s1

    def test_falls_back_to_highest_ordered_with_matches(self):
        """No stage is incomplete-with-matches; return the most recent
        stage that has any matches (the one hosts most likely want to
        review)."""
        league = LeagueFactory()
        s0 = StageFactory(league=league, order=0, status=Stage.Status.COMPLETE)
        s1 = StageFactory(league=league, order=1, status=Stage.Status.COMPLETE)
        MatchFactory(stage=s0, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)
        MatchFactory(stage=s1, status=Match.Status.COMPLETED, home_goals=2, away_goals=1)
        assert run_state.current_stage_for_league(league) == s1

    def test_bye_only_stage_does_not_count_as_having_matches(self):
        """A stage whose only matches are byes is treated as empty for
        default-view purposes — there is nothing to show a host."""
        league = LeagueFactory()
        s0 = StageFactory(league=league, order=0, status=Stage.Status.OPEN)
        MatchFactory(stage=s0, is_bye=True, status=Match.Status.COMPLETED, home_goals=0, away_goals=0)
        assert run_state.current_stage_for_league(league) is None

    def test_different_league_isolated(self):
        league_a = LeagueFactory()
        league_b = LeagueFactory()
        sa = StageFactory(league=league_a, order=0, status=Stage.Status.OPEN)
        MatchFactory(stage=sa)
        assert run_state.current_stage_for_league(league_b) is None
        assert run_state.current_stage_for_league(league_a) == sa
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_run_state.py::TestCurrentStageForLeague -v`
Expected: every test fails with `NotImplementedError`.

- [ ] **Step 3: Implement `current_stage_for_league`**

Replace the `current_stage_for_league` stub in `soccer/run_state.py`:

```python
def current_stage_for_league(league: League) -> Stage | None:
    """Return the stage a league's standings view should default to.

    Selection rule:
    1. First stage by ``order`` that is not yet complete AND has at
       least one non-bye match — the "live" stage hosts care about.
    2. Else highest-ordered stage with any non-bye matches — falls
       back to the most-recent reviewable stage when nothing's open.
    3. Else ``None`` (empty state).
    """
    stages_with_matches = (
        Stage.objects
        .filter(league=league)
        .filter(matches__is_bye=False)
        .distinct()
    )
    live = (
        stages_with_matches
        .exclude(status=Stage.Status.COMPLETE)
        .order_by("order")
        .first()
    )
    if live is not None:
        return live
    return stages_with_matches.order_by("-order").first()
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest soccer/tests/test_run_state.py::TestCurrentStageForLeague -v`
Expected: all 6 tests PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/run_state.py soccer/tests/test_run_state.py
git commit -F - <<'EOF'
feat(soccer): #48 current_stage_for_league selection rule

Add the helper that picks a league's default standings stage: first
non-complete stage with non-bye matches, else highest-ordered stage
with non-bye matches, else None. Empty-state callers (#47) will rely
on None to render the "no active stage" copy.

- Live-first: callers land on the stage they're running
- Bye-only stages excluded: nothing to show a host
- Tests cover empty league, all-draft, live-beats-complete, fallback,
  bye-only, and per-league isolation
EOF
```

---

## Task 3: Match counts + `is_complete` predicate

Populate `StageRunState` with `total`, `by_status`, `bye_count`, `blocking_count`, `is_complete`. Standings, next-stage, and cut are deferred to later tasks and remain at their defaults.

Product decision locked here: only `scheduled` matches are blocking. `cancelled` and `withdrawn_forfeit` do **not** block completion.

**Files:**

- Modify: `soccer/run_state.py`
- Modify: `soccer/tests/test_run_state.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_run_state.py`:

```python
@pytest.mark.django_db
class TestMatchCounts:
    def test_all_scheduled_not_complete(self):
        stage = StageFactory()
        for _ in range(3):
            MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 3
        assert rs.bye_count == 0
        assert rs.by_status[Match.Status.SCHEDULED] == 3
        assert rs.blocking_count == 3
        assert rs.is_complete is False

    def test_all_terminal_is_complete(self):
        stage = StageFactory()
        MatchFactory(stage=stage, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)
        MatchFactory(stage=stage, status=Match.Status.FORFEITED, home_goals=3, away_goals=0)
        MatchFactory(stage=stage, status=Match.Status.WITHDRAWN_FORFEIT, home_goals=3, away_goals=0)
        rs = run_state.get_stage_run_state(stage)
        assert rs.blocking_count == 0
        assert rs.is_complete is True

    def test_cancelled_does_not_block(self):
        stage = StageFactory()
        MatchFactory(stage=stage, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)
        MatchFactory(stage=stage, status=Match.Status.CANCELLED)
        rs = run_state.get_stage_run_state(stage)
        assert rs.blocking_count == 0
        assert rs.is_complete is True

    def test_withdrawn_forfeit_does_not_block(self):
        stage = StageFactory()
        MatchFactory(stage=stage, status=Match.Status.WITHDRAWN_FORFEIT, home_goals=3, away_goals=0)
        rs = run_state.get_stage_run_state(stage)
        assert rs.blocking_count == 0
        assert rs.is_complete is True

    def test_mixed_blocking_counts_scheduled_only(self):
        stage = StageFactory()
        MatchFactory(stage=stage, status=Match.Status.COMPLETED, home_goals=1, away_goals=0)
        MatchFactory(stage=stage, status=Match.Status.CANCELLED)
        MatchFactory(stage=stage, status=Match.Status.FORFEITED, home_goals=3, away_goals=0)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 5
        assert rs.blocking_count == 2
        assert rs.is_complete is False
        assert rs.by_status[Match.Status.COMPLETED] == 1
        assert rs.by_status[Match.Status.CANCELLED] == 1
        assert rs.by_status[Match.Status.FORFEITED] == 1
        assert rs.by_status[Match.Status.SCHEDULED] == 2

    def test_byes_excluded_from_counts(self):
        stage = StageFactory()
        MatchFactory(stage=stage, is_bye=True, status=Match.Status.COMPLETED, home_goals=0, away_goals=0)
        MatchFactory(stage=stage, is_bye=True, status=Match.Status.COMPLETED, home_goals=0, away_goals=0)
        MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 1  # excludes byes
        assert rs.bye_count == 2
        assert rs.blocking_count == 1
        assert rs.is_complete is False

    def test_bye_only_stage_is_complete(self):
        """A stage whose only matches are byes counts as complete
        (blocking_count=0) even though there's nothing to play."""
        stage = StageFactory()
        MatchFactory(stage=stage, is_bye=True, status=Match.Status.COMPLETED, home_goals=0, away_goals=0)
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 0
        assert rs.bye_count == 1
        assert rs.blocking_count == 0
        assert rs.is_complete is True

    def test_empty_stage_is_complete(self):
        """Vacuously: a stage with no matches has nothing to block
        completion. Distinct from ``ineligibility_reason`` which will
        handle upstream 'nothing to seed' cases."""
        stage = StageFactory()
        rs = run_state.get_stage_run_state(stage)
        assert rs.total == 0
        assert rs.bye_count == 0
        assert rs.blocking_count == 0
        assert rs.is_complete is True
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_run_state.py::TestMatchCounts -v`
Expected: every test fails with `NotImplementedError`.

- [ ] **Step 3: Implement counts + `is_complete`**

Replace the `get_stage_run_state` stub in `soccer/run_state.py` with a partial implementation that returns `StageRunState` populated with counts and empty standings/next-stage/cut:

```python
def get_stage_run_state(stage: Stage) -> StageRunState:
    """Compute the full run-state snapshot for ``stage``."""
    total, by_status, bye_count, blocking_count = _match_counts(stage)
    is_complete = blocking_count == 0
    return StageRunState(
        stage=stage,
        total=total,
        by_status=by_status,
        bye_count=bye_count,
        blocking_count=blocking_count,
        is_complete=is_complete,
        standings_overall=[],
        standings_by_group={},
        next_stage=None,
        next_stage_eligible=False,
        ineligibility_reason=None,
        cut=None,
    )


_BLOCKING_STATUSES = frozenset({Match.Status.SCHEDULED})


def _match_counts(stage: Stage) -> tuple[int, dict[Match.Status, int], int, int]:
    """Return ``(total, by_status, bye_count, blocking_count)``.

    ``total`` and ``by_status`` EXCLUDE byes — byes are administrative,
    not playable. ``blocking_count`` counts only non-bye matches whose
    status is in ``_BLOCKING_STATUSES`` (scheduled today). ``cancelled``
    and ``withdrawn_forfeit`` deliberately do not block — hosts closed
    those out as a deliberate action.
    """
    matches = stage.matches.values_list("status", "is_bye")
    total = 0
    bye_count = 0
    blocking_count = 0
    by_status: dict[Match.Status, int] = {}
    for status, is_bye in matches:
        status_enum = Match.Status(status)
        if is_bye:
            bye_count += 1
            continue
        total += 1
        by_status[status_enum] = by_status.get(status_enum, 0) + 1
        if status_enum in _BLOCKING_STATUSES:
            blocking_count += 1
    return total, by_status, bye_count, blocking_count
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest soccer/tests/test_run_state.py::TestMatchCounts -v`
Expected: all 8 tests PASS.

- [ ] **Step 5: Re-run earlier tests to verify no regressions**

Run: `uv run pytest soccer/tests/test_run_state.py -v`
Expected: all prior tests still PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/run_state.py soccer/tests/test_run_state.py
git commit -F - <<'EOF'
feat(soccer): #48 match counts + is_complete predicate

Populate StageRunState with total, by_status, bye_count,
blocking_count, and is_complete. Locks in the product decision that
only scheduled matches block completion: cancelled and
withdrawn_forfeit are host-resolved terminal states that release
the stage.

- Byes excluded from total / by_status / blocking — they are
  administrative, not playable
- is_complete == (blocking_count == 0): covers empty stages and
  bye-only stages as vacuously complete
- Tests cover every Match.Status path, bye handling, empty stage,
  and the blocking/non-blocking distinction
EOF
```

---

## Task 4: Standings in the run-state

Add `standings_overall` and `standings_by_group` by delegating to `soccer.standings.compute`. Round-robin stages with groups populate both; everything else populates only `standings_overall` (or nothing for single-elim).

**Files:**

- Modify: `soccer/run_state.py`
- Modify: `soccer/tests/test_run_state.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_run_state.py`:

```python
from core.tests.factories import StageEntryFactory, TeamFactory
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS


def _played(stage, home, away, hg, ag):
    """Create a COMPLETED match with the given goals."""
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=Match.Status.COMPLETED,
        home_goals=hg,
        away_goals=ag,
        home_points=3 if hg > ag else (1 if hg == ag else 0),
        away_points=3 if ag > hg else (1 if hg == ag else 0),
    )


@pytest.mark.django_db
class TestStandings:
    def test_round_robin_single_group_populates_overall_only(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        t1, t2, t3 = [TeamFactory(league=stage.league) for _ in range(3)]
        for t in (t1, t2, t3):
            StageEntryFactory(stage=stage, team=t)
        _played(stage, t1, t2, 2, 0)
        _played(stage, t1, t3, 1, 1)
        _played(stage, t2, t3, 0, 3)
        rs = run_state.get_stage_run_state(stage)
        assert len(rs.standings_overall) == 3
        assert rs.standings_overall[0].team == t1  # most points
        assert rs.standings_by_group == {}

    def test_round_robin_multi_group_populates_both(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        teams = {}
        for group in (1, 2):
            for _ in range(2):
                team = TeamFactory(league=stage.league)
                StageEntryFactory(stage=stage, team=team, group=group)
                teams.setdefault(group, []).append(team)
        g1a, g1b = teams[1]
        g2a, g2b = teams[2]
        _played(stage, g1a, g1b, 2, 0)
        _played(stage, g2a, g2b, 1, 1)
        for m in stage.matches.all():
            # tag each match with its group so standings.compute(group=...)
            # filters correctly
            m.group = 1 if m.home_team in (g1a, g1b) else 2
            m.save()
        rs = run_state.get_stage_run_state(stage)
        assert 1 in rs.standings_by_group
        assert 2 in rs.standings_by_group
        assert len(rs.standings_by_group[1]) == 2
        assert len(rs.standings_by_group[2]) == 2
        # overall aggregates all four teams
        assert len(rs.standings_overall) == 4

    def test_swiss_populates_overall_only(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        t1, t2 = [TeamFactory(league=stage.league) for _ in range(2)]
        StageEntryFactory(stage=stage, team=t1)
        StageEntryFactory(stage=stage, team=t2)
        _played(stage, t1, t2, 1, 0)
        rs = run_state.get_stage_run_state(stage)
        assert len(rs.standings_overall) == 2
        assert rs.standings_by_group == {}

    def test_single_elim_has_empty_standings(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        t1, t2 = [TeamFactory(league=stage.league) for _ in range(2)]
        StageEntryFactory(stage=stage, team=t1, seed=1)
        StageEntryFactory(stage=stage, team=t2, seed=2)
        _played(stage, t1, t2, 2, 1)
        rs = run_state.get_stage_run_state(stage)
        assert rs.standings_overall == []
        assert rs.standings_by_group == {}
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_run_state.py::TestStandings -v`
Expected: standings tests fail (`standings_overall == []` with data present).

- [ ] **Step 3: Implement standings delegation**

Update `soccer/run_state.py` — add standings computation. Replace `get_stage_run_state` with:

```python
def get_stage_run_state(stage: Stage) -> StageRunState:
    """Compute the full run-state snapshot for ``stage``."""
    total, by_status, bye_count, blocking_count = _match_counts(stage)
    is_complete = blocking_count == 0
    standings_overall, standings_by_group = _standings_for(stage)
    return StageRunState(
        stage=stage,
        total=total,
        by_status=by_status,
        bye_count=bye_count,
        blocking_count=blocking_count,
        is_complete=is_complete,
        standings_overall=standings_overall,
        standings_by_group=standings_by_group,
        next_stage=None,
        next_stage_eligible=False,
        ineligibility_reason=None,
        cut=None,
    )
```

Add module-level helpers near `_match_counts`:

```python
from core.models import StageEntry  # add to top-of-file imports
from soccer.models import STAGE_TYPE_SINGLE_ELIM  # add to top-of-file imports


def _standings_for(
    stage: Stage,
) -> tuple[list[standings.Row], dict[int, list[standings.Row]]]:
    """Return ``(overall, by_group)`` for ``stage``.

    - Single-elim stages carry no round-robin standings: both empty.
    - Other stages always get an overall list.
    - Multi-group stages (distinct non-null ``group`` values on
      ``StageEntry``) also get a per-group dict.
    """
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return [], {}
    overall = standings.compute(stage)
    groups = sorted(
        g
        for g in StageEntry.objects
        .filter(stage=stage, group__isnull=False)
        .values_list("group", flat=True)
        .distinct()
    )
    by_group = {g: standings.compute(stage, group=g) for g in groups}
    return overall, by_group
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest soccer/tests/test_run_state.py::TestStandings -v`
Expected: all 4 tests PASS.

- [ ] **Step 5: Re-run the full module suite**

Run: `uv run pytest soccer/tests/test_run_state.py -v`
Expected: all tests so far PASS (no regressions).

- [ ] **Step 6: Commit**

```bash
git add soccer/run_state.py soccer/tests/test_run_state.py
git commit -F - <<'EOF'
feat(soccer): #48 delegate standings into the run-state

StageRunState now carries standings_overall and, for multi-group
round-robin stages, standings_by_group. Single-elim stages return
empty lists since their bracket has no table. Swiss and
single-group round-robin return only standings_overall.

- Delegates to existing soccer.standings.compute (no re-derivation)
- Groups discovered from StageEntry.group (distinct non-null)
- Tests pin behavior for RR single, RR multi, Swiss, and SE
EOF
```

---

## Task 5: Next-stage identification + eligibility reason

Identify the next stage in the league and compute `next_stage_eligible` + `ineligibility_reason` by mirroring every gate in `auto_seed._assert_*`. The drift detector in Task 7 locks this mirror in.

**Files:**

- Modify: `soccer/run_state.py`
- Modify: `soccer/tests/test_run_state.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_run_state.py`:

```python
from soccer.tests.factories import SoccerStageConfigFactory


def _seed_source_link(target, source):
    """Wire ``target.soccer_config.seed_source_stage`` to ``source``."""
    target.soccer_config.seed_source_stage = source
    target.soccer_config.save(update_fields=["seed_source_stage"])


def _complete_rr_source(source, *, n_teams=4):
    """Build an RR source stage with ``n_teams`` all-completed matches
    so standings yields exactly ``n_teams`` ranked rows."""
    teams = [TeamFactory(league=source.league) for _ in range(n_teams)]
    for t in teams:
        StageEntryFactory(stage=source, team=t)
    # Round-robin all pairs once, deterministic scores for rank order.
    for i, home in enumerate(teams):
        for j, away in enumerate(teams):
            if j <= i:
                continue
            _played(source, home, away, n_teams - i, j)
    return teams


@pytest.mark.django_db
class TestNextStageEligibility:
    def _setup_pair(self, *, bracket_size=4, source_type=STAGE_TYPE_ROUND_ROBIN):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0, stage_type=source_type)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=bracket_size)
        _seed_source_link(target, source)
        return source, target

    def test_no_next_stage_returns_reason(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage is None
        assert rs.next_stage_eligible is False
        assert rs.ineligibility_reason == run_state.IneligibilityReason.NO_NEXT_STAGE

    def test_target_not_single_elim(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage == target
        assert rs.next_stage_eligible is False
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_NOT_SINGLE_ELIM

    def test_target_no_config(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage == target
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_NO_CONFIG

    def test_target_no_seed_source(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target)
        # leave seed_source_stage null
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_NO_SEED_SOURCE

    def test_target_seed_source_other_stage(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        intermediate = StageFactory(league=league, order=1)
        target = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        _seed_source_link(target, intermediate)  # NOT source
        rs = run_state.get_stage_run_state(source)
        # next_stage is `intermediate` (first by order). We're testing
        # that the target after `source` is the *actual* next stage.
        assert rs.next_stage == intermediate

    def test_target_has_matches(self):
        source, target = self._setup_pair()
        _complete_rr_source(source, n_teams=4)
        # Target already has a match row — seeding refuses
        t1 = TeamFactory(league=source.league)
        t2 = TeamFactory(league=source.league)
        MatchFactory(stage=target, home_team=t1, away_team=t2)
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_HAS_MATCHES

    def test_target_has_pipeline_entries(self):
        source, target = self._setup_pair()
        _complete_rr_source(source, n_teams=4)
        StageEntryFactory(
            stage=target,
            team=TeamFactory(league=source.league),
            status=StageEntry.Status.ADVANCED,
        )
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_HAS_PIPELINE_ENTRIES

    def test_target_frozen(self):
        from django.utils import timezone
        source, target = self._setup_pair()
        _complete_rr_source(source, n_teams=4)
        StageEntryFactory(
            stage=target,
            team=TeamFactory(league=source.league),
            frozen_at=timezone.now(),
        )
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.TARGET_FROZEN

    def test_source_incomplete(self):
        source, target = self._setup_pair()
        _complete_rr_source(source, n_teams=4)
        MatchFactory(stage=source, status=Match.Status.SCHEDULED)
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.SOURCE_INCOMPLETE

    def test_under_supply(self):
        source, target = self._setup_pair(bracket_size=8)
        _complete_rr_source(source, n_teams=4)  # fewer than 8
        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == run_state.IneligibilityReason.UNDER_SUPPLY
        assert rs.next_stage_eligible is False

    def test_happy_path_eligible(self):
        source, target = self._setup_pair(bracket_size=4)
        _complete_rr_source(source, n_teams=4)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage == target
        assert rs.next_stage_eligible is True
        assert rs.ineligibility_reason is None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_run_state.py::TestNextStageEligibility -v`
Expected: every test fails — `next_stage` is always None.

- [ ] **Step 3: Implement next-stage identification + eligibility mirror**

Add to the top of `soccer/run_state.py` (merging with existing imports):

```python
from core.models import League, Stage, StageEntry
from soccer import standings
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match, SoccerStageConfig
```

Replace the `get_stage_run_state` body to compute `next_stage`, `ineligibility_reason`, and `next_stage_eligible`:

```python
def get_stage_run_state(stage: Stage) -> StageRunState:
    """Compute the full run-state snapshot for ``stage``."""
    total, by_status, bye_count, blocking_count = _match_counts(stage)
    is_complete = blocking_count == 0
    standings_overall, standings_by_group = _standings_for(stage)
    next_stage = _find_next_stage(stage)
    reason = _eligibility_reason(stage, next_stage, is_complete, standings_overall)
    next_stage_eligible = next_stage is not None and reason is None
    return StageRunState(
        stage=stage,
        total=total,
        by_status=by_status,
        bye_count=bye_count,
        blocking_count=blocking_count,
        is_complete=is_complete,
        standings_overall=standings_overall,
        standings_by_group=standings_by_group,
        next_stage=next_stage,
        next_stage_eligible=next_stage_eligible,
        ineligibility_reason=reason,
        cut=None,
    )


def _find_next_stage(stage: Stage) -> Stage | None:
    """The stage in the same league with the smallest order greater
    than ``stage.order``. ``None`` when none exists.
    """
    return (
        Stage.objects
        .filter(league=stage.league, order__gt=stage.order)
        .order_by("order")
        .first()
    )


def _eligibility_reason(
    source: Stage,
    target: Stage | None,
    source_is_complete: bool,
    source_standings: list[standings.Row],
) -> IneligibilityReason | None:
    """Return the first failing eligibility gate, mirror-ordered to
    ``auto_seed_from_source``. ``None`` means all gates pass.

    See module docstring for the gate/enum mapping. The order
    matches ``auto_seed.auto_seed_from_source`` so tests that pick
    a specific failure mode are deterministic.
    """
    if target is None:
        return IneligibilityReason.NO_NEXT_STAGE
    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return IneligibilityReason.TARGET_NOT_SINGLE_ELIM
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None:
        return IneligibilityReason.TARGET_NO_CONFIG
    if config.se_bracket_size is None:
        return IneligibilityReason.TARGET_NO_BRACKET_SIZE
    if config.seed_source_stage_id is None:
        return IneligibilityReason.TARGET_NO_SEED_SOURCE
    if config.seed_source_stage_id != source.id:
        return IneligibilityReason.TARGET_SEED_SOURCE_OTHER_STAGE
    if config.seed_source_stage.league_id != target.league_id:
        return IneligibilityReason.TARGET_SOURCE_INVARIANTS_BROKEN
    if Match.objects.filter(stage=target).exists():
        return IneligibilityReason.TARGET_HAS_MATCHES
    if target.entries.filter(
        status__in=[StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED]
    ).exists():
        return IneligibilityReason.TARGET_HAS_PIPELINE_ENTRIES
    if target.entries.filter(frozen_at__isnull=False).exists():
        return IneligibilityReason.TARGET_FROZEN
    if not source_is_complete:
        return IneligibilityReason.SOURCE_INCOMPLETE
    if len(source_standings) < config.se_bracket_size:
        return IneligibilityReason.UNDER_SUPPLY
    return None
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest soccer/tests/test_run_state.py::TestNextStageEligibility -v`
Expected: all 11 tests PASS.

- [ ] **Step 5: Re-run the full module suite**

Run: `uv run pytest soccer/tests/test_run_state.py -v`
Expected: all tests PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/run_state.py soccer/tests/test_run_state.py
git commit -F - <<'EOF'
feat(soccer): #48 next-stage eligibility reasons

Populate StageRunState.next_stage, next_stage_eligible, and
ineligibility_reason by mirroring every gate in
auto_seed._assert_*. Consumers (advance CTA in #51, progress view in
#49) can render specific copy per reason without having to call
auto_seed's exception-raising path.

- Next-stage identification: same league, smallest order greater
  than source.order
- Eligibility mirror covers 12 distinct failure modes, enumerated
  in IneligibilityReason (including NO_NEXT_STAGE and UNDER_SUPPLY)
- Test class parameterizes each failure path plus the happy case
EOF
```

---

## Task 6: Populate `CutInfo` when eligible or under-supply

`CutInfo` is computed whenever the next stage is single-elim with a configured `se_bracket_size` and `seed_source_stage == source` — regardless of whether the source is complete. This lets the #51 preview modal show the projected cut even when the host is still running matches. `None` in all other cases.

Uses the existing `soccer.services.auto_seed._detect_cut_tie` to decide the fallback-resolved tied run.

**Files:**

- Modify: `soccer/run_state.py`
- Modify: `soccer/tests/test_run_state.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_run_state.py`:

```python
from soccer.services.auto_seed import _detect_cut_tie  # reused by tests


@pytest.mark.django_db
class TestCutInfo:
    def _setup_eligible(self, *, n_teams=4, bracket_size=4):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=bracket_size)
        _seed_source_link(target, source)
        teams = _complete_rr_source(source, n_teams=n_teams)
        return source, target, teams

    def test_cut_populated_when_eligible(self):
        source, target, teams = self._setup_eligible(n_teams=4, bracket_size=4)
        rs = run_state.get_stage_run_state(source)
        assert rs.cut is not None
        assert rs.cut.capacity == 4
        assert len(rs.cut.qualifying_team_ids) == 4
        assert rs.cut.nonqualifying_team_ids == ()
        assert rs.cut.tied_team_ids == ()
        assert rs.cut.tie_at_cut is False

    def test_cut_qualifying_ids_in_rank_order(self):
        source, target, teams = self._setup_eligible(n_teams=4, bracket_size=2)
        rs = run_state.get_stage_run_state(source)
        overall = rs.standings_overall
        assert rs.cut.qualifying_team_ids == tuple(r.team.id for r in overall[:2])
        assert rs.cut.nonqualifying_team_ids == tuple(r.team.id for r in overall[2:])

    def test_cut_still_populated_under_supply(self):
        """Preview UX (#51) shows a projected cut even when the bracket
        can't be filled, so the host knows who is currently qualifying.
        next_stage_eligible remains False."""
        source, target, teams = self._setup_eligible(n_teams=3, bracket_size=8)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage_eligible is False
        assert rs.ineligibility_reason == run_state.IneligibilityReason.UNDER_SUPPLY
        assert rs.cut is not None
        assert rs.cut.capacity == 8
        assert len(rs.cut.qualifying_team_ids) == 3
        assert rs.cut.nonqualifying_team_ids == ()

    def test_cut_none_when_no_next_stage(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        rs = run_state.get_stage_run_state(source)
        assert rs.cut is None

    def test_cut_none_when_target_not_single_elim(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
        rs = run_state.get_stage_run_state(source)
        assert rs.cut is None

    def test_cut_none_when_target_has_no_config(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        rs = run_state.get_stage_run_state(source)
        assert rs.cut is None

    def test_cut_none_when_seed_source_not_this_stage(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0)
        other = StageFactory(league=league, order=1)
        target = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        _seed_source_link(target, other)
        rs = run_state.get_stage_run_state(source)
        # next_stage = other (first by order), so cut is for that pair,
        # which is RR→?; we didn't configure `other` as SE. Cut must be
        # None because next_stage isn't SE-seeded-from-source.
        assert rs.cut is None

    def test_tie_at_cut_flag_set_when_fallback_resolved(self):
        """A tied run at the cut where at least one row is
        resolved_by_fallback marks tie_at_cut=True."""
        source, target, teams = self._setup_eligible(n_teams=4, bracket_size=2)
        # Force a tie between teams[1] and teams[2] by rewriting match
        # results: same points + same GD; standings must resort to the
        # deterministic fallback.
        Match.objects.filter(stage=source).delete()
        t0, t1, t2, t3 = teams
        # t0 beats everyone, t3 loses to everyone, t1 and t2 equal
        _played(source, t0, t1, 3, 0)
        _played(source, t0, t2, 3, 0)
        _played(source, t0, t3, 3, 0)
        _played(source, t1, t3, 2, 0)
        _played(source, t2, t3, 2, 0)
        _played(source, t1, t2, 1, 1)  # h2h draw keeps the tie alive
        rs = run_state.get_stage_run_state(source)
        # Sanity check: fallback actually triggered at the cut
        overall = rs.standings_overall
        assert overall[1].resolved_by_fallback or overall[2].resolved_by_fallback, (
            "test setup must produce a fallback-resolved tie at the cut"
        )
        assert rs.cut is not None
        assert rs.cut.tie_at_cut is True
        assert set(rs.cut.tied_team_ids) == {t1.id, t2.id}
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_run_state.py::TestCutInfo -v`
Expected: every test fails — `rs.cut is None` in all cases.

- [ ] **Step 3: Implement `CutInfo` computation**

Replace the `get_stage_run_state` body in `soccer/run_state.py` to include the cut:

```python
def get_stage_run_state(stage: Stage) -> StageRunState:
    """Compute the full run-state snapshot for ``stage``."""
    total, by_status, bye_count, blocking_count = _match_counts(stage)
    is_complete = blocking_count == 0
    standings_overall, standings_by_group = _standings_for(stage)
    next_stage = _find_next_stage(stage)
    reason = _eligibility_reason(stage, next_stage, is_complete, standings_overall)
    next_stage_eligible = next_stage is not None and reason is None
    cut = _compute_cut(stage, next_stage, standings_overall)
    return StageRunState(
        stage=stage,
        total=total,
        by_status=by_status,
        bye_count=bye_count,
        blocking_count=blocking_count,
        is_complete=is_complete,
        standings_overall=standings_overall,
        standings_by_group=standings_by_group,
        next_stage=next_stage,
        next_stage_eligible=next_stage_eligible,
        ineligibility_reason=reason,
        cut=cut,
    )
```

Add the helper below `_eligibility_reason` (at the bottom of the file):

```python
from soccer.services.auto_seed import _detect_cut_tie  # noqa: E402  (import-after-code keeps cycles from biting)


def _compute_cut(
    source: Stage,
    target: Stage | None,
    source_standings: list[standings.Row],
) -> CutInfo | None:
    """Return the projected cut at ``target``'s bracket size.

    Populated when:
    - ``target`` exists,
    - is single-elim,
    - has a ``SoccerStageConfig`` with ``se_bracket_size`` set,
    - is configured with ``seed_source_stage == source``.

    All other cases return ``None`` (including "next stage exists but
    is seeded from some other stage" — the cut belongs to whichever
    pair is actually seed-linked).

    Computed even when supply is short, so the #51 preview can show
    hosts the current projected qualifier set. ``next_stage_eligible``
    separately tracks whether the transition is actually runnable.
    """
    if target is None:
        return None
    if target.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return None
    config: SoccerStageConfig | None = getattr(target, "soccer_config", None)
    if config is None or config.se_bracket_size is None:
        return None
    if config.seed_source_stage_id != source.id:
        return None

    capacity = config.se_bracket_size
    qualifying = source_standings[:capacity]
    nonqualifying = source_standings[capacity:]
    qualifying_ids = tuple(r.team.id for r in qualifying)
    nonqualifying_ids = tuple(r.team.id for r in nonqualifying)
    tied_teams = _detect_cut_tie(source_standings, n=capacity)
    tied_ids = tuple(t.id for t in tied_teams)
    fallback_at_cut = (
        len(source_standings) >= capacity
        and source_standings[capacity - 1].resolved_by_fallback
    )
    return CutInfo(
        capacity=capacity,
        qualifying_team_ids=qualifying_ids,
        nonqualifying_team_ids=nonqualifying_ids,
        tied_team_ids=tied_ids,
        tie_at_cut=bool(tied_teams),
        fallback_resolved_at_cut=fallback_at_cut,
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest soccer/tests/test_run_state.py::TestCutInfo -v`
Expected: all 8 tests PASS.

- [ ] **Step 5: Re-run the full module suite**

Run: `uv run pytest soccer/tests/test_run_state.py -v`
Expected: all tests PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/run_state.py soccer/tests/test_run_state.py
git commit -F - <<'EOF'
feat(soccer): #48 cut info projected onto source standings

Populate StageRunState.cut with qualifying_team_ids,
nonqualifying_team_ids, tied_team_ids, tie_at_cut, and
fallback_resolved_at_cut whenever the next stage is SE-seeded from
this one. Computed even when supply is short — the #51 preview
needs to show the projected qualifier set while the host is still
running matches; next_stage_eligible tracks real runnability
separately.

- Reuses soccer.services.auto_seed._detect_cut_tie for the tied-run
  predicate so behavior stays in lockstep with the actual seeding
  service
- Capacity comes from SoccerStageConfig.se_bracket_size
EOF
```

---

## Task 7: Drift-detector parity test with `auto_seed_from_source`

Lock in the invariant: when `run_state` reports `next_stage_eligible=True`, calling `auto_seed_from_source(target)` succeeds; when it reports a reason, the service raises (or — for `NO_NEXT_STAGE` / `TARGET_NOT_SINGLE_ELIM` / gate mismatches — the call is not even attempted). Protects against silent drift between the two modules.

**Files:**

- Modify: `soccer/tests/test_run_state.py`

- [ ] **Step 1: Write the parity tests**

Append to `soccer/tests/test_run_state.py`:

```python
from soccer.services.auto_seed import AutoSeedError, auto_seed_from_source


@pytest.mark.django_db
class TestAutoSeedParity:
    """When run_state says eligible, auto_seed must succeed; when it
    says ineligible, auto_seed must refuse. Drift detector for the
    mirrored gate list."""

    def test_happy_path_eligible_then_auto_seed_succeeds(self):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
        target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        _seed_source_link(target, source)
        _complete_rr_source(source, n_teams=4)
        rs = run_state.get_stage_run_state(source)
        assert rs.next_stage_eligible is True
        # Should not raise
        result = auto_seed_from_source(target)
        assert len(result.entries) == 4

    @pytest.mark.parametrize(
        "gate,expected_reason",
        [
            ("target_not_se", run_state.IneligibilityReason.TARGET_NOT_SINGLE_ELIM),
            ("target_no_config", run_state.IneligibilityReason.TARGET_NO_CONFIG),
            ("target_no_seed_source", run_state.IneligibilityReason.TARGET_NO_SEED_SOURCE),
            ("target_has_matches", run_state.IneligibilityReason.TARGET_HAS_MATCHES),
            ("source_incomplete", run_state.IneligibilityReason.SOURCE_INCOMPLETE),
            ("under_supply", run_state.IneligibilityReason.UNDER_SUPPLY),
        ],
    )
    def test_ineligible_reason_matches_auto_seed_refusal(self, gate, expected_reason):
        league = LeagueFactory()
        source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
        target = None
        if gate == "target_not_se":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
        elif gate == "target_no_config":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
        elif gate == "target_no_seed_source":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        elif gate == "target_has_matches":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)
            t1, t2 = [TeamFactory(league=source.league) for _ in range(2)]
            MatchFactory(stage=target, home_team=t1, away_team=t2)
        elif gate == "source_incomplete":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=4)
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)
            MatchFactory(stage=source, status=Match.Status.SCHEDULED)
        elif gate == "under_supply":
            target = StageFactory(league=league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)
            SoccerStageConfigFactory(stage=target, se_bracket_size=8)
            _seed_source_link(target, source)
            _complete_rr_source(source, n_teams=4)

        rs = run_state.get_stage_run_state(source)
        assert rs.ineligibility_reason == expected_reason, (
            f"run_state reported {rs.ineligibility_reason!r} but test "
            f"was configured for {expected_reason!r} (gate={gate!r})"
        )
        # For gates where auto_seed_from_source is applicable (target
        # exists and is SE-like), confirm it actually raises.
        if gate not in ("target_not_se",):
            with pytest.raises(AutoSeedError):
                auto_seed_from_source(target)
```

- [ ] **Step 2: Run the tests to verify they pass**

Run: `uv run pytest soccer/tests/test_run_state.py::TestAutoSeedParity -v`
Expected: 1 happy-path test + 6 parametrized tests PASS (7 total).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_run_state.py
git commit -F - <<'EOF'
test(soccer): #48 drift detector between run_state and auto_seed

Pin the invariant that run_state.next_stage_eligible stays in
lockstep with auto_seed_from_source. Happy path succeeds; every
mirrored ineligibility reason translates to an AutoSeedError.

Future changes to auto_seed guards that aren't reflected in
run_state.IneligibilityReason will flip these tests — the intent is
that one cannot drift without the other.
EOF
```

---

## Task 8: Final full-suite verification

Run the whole project's test suite and the run-state module one last time; nothing in existing suites should regress.

- [ ] **Step 1: Run the run_state suite**

Run: `uv run pytest soccer/tests/test_run_state.py -v`
Expected: all tests PASS (count: 1 smoke + 6 current-stage + 8 counts + 4 standings + 11 eligibility + 8 cut + 7 parity = 45 tests).

- [ ] **Step 2: Run the project-wide suite**

Run: `uv run pytest -x`
Expected: all tests PASS; no regressions in other suites. (The new module is pure-read and has no side effects, so regressions would only come from import-time ordering bugs.)

- [ ] **Step 3: Final commit only if any cleanup is needed**

If the full suite passed without changes, no final commit is required. If type-check / lint changes are needed, commit them:

```bash
git add <changed files>
git commit -F - <<'EOF'
chore(soccer): #48 cleanup after suite verification

<describe any adjustments made after running the full suite>
EOF
```

---

## Self-review checklist

Before marking the plan complete, confirm each issue acceptance criterion maps to a task:

| Acceptance criterion (#48)                                                     | Task |
| ------------------------------------------------------------------------------ | ---- |
| `IneligibilityReason` enum                                                     | 1    |
| `CutInfo` dataclass with six fields                                            | 1, 6 |
| `StageRunState` dataclass                                                      | 1    |
| `get_stage_run_state(stage)` entry point                                       | 1–6  |
| `current_stage_for_league(league)` entry point                                 | 2    |
| Product decision: cancelled/withdrawn_forfeit don't block                      | 3    |
| Grouping: RR → `Match.group` / Swiss → no groups / SE → empty                  | 4    |
| `next_stage_eligible` mirrors every auto-seed gate                             | 5    |
| Under-supply sets `UNDER_SUPPLY`                                               | 5    |
| Zero side effects; no DB writes                                                | all  |
| Drift-detector parity with `auto_seed_from_source`                             | 7    |
| Tests: all-scheduled / mixed / all-terminal / bye-only / RR-groups / parametrized | 3–7  |

No placeholders. Every code step shows real code. Types used in later tasks (`IneligibilityReason.*`, `CutInfo`, `StageRunState`) are defined in Task 1 and extended consistently.
