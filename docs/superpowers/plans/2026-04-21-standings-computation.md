# Standings Computation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement `soccer.standings.compute(stage, group=None)` — a pure function returning a totally-ordered list of ranked `Row` objects with the full tiebreaker chain (Points → GD → H2H Points → H2H GD → deterministic fallback) and bye handling.

**Architecture:** One module (`soccer/standings.py`) exposing a `Row` dataclass and a `compute` function. Tiebreaker engine is a recursive partitioner: sort by (Points, GD), group consecutive equals, resolve each tied group via H2H on the subset's own matches, then apply deterministic fallback for anything still tied. H2H excluded from byes by keying the match index on `frozenset({home_id, away_id})` — bye rows (`away_team_id=None`) never create a pair entry.

**Tech Stack:** Python 3.14, Django 6 ORM (read-only), pytest + pytest-django, factory-boy. No new dependencies.

**Spec reference:** `docs/superpowers/specs/2026-04-20-standings-computation-design.md`

---

## File Structure

- **Create:** `soccer/standings.py` — `Row` dataclass, `compute()`, module-private tiebreak helpers.
- **Create:** `soccer/tests/test_standings.py` — full test matrix from spec §9.
- **No modifications** to existing modules. The function is pure and self-contained; callers come in later issues (#30 HTML view, #34 API endpoint).

**Conventions already established in this repo:**
- `pytest.mark.django_db` on every test that hits the ORM.
- Factories live at `soccer.tests.factories` and `core.tests.factories`. `StageFactory` defaults to `stage_type="round_robin"` and `league_app="soccer"`. `TournamentFactory` defaults to `points_win=3, points_draw=1, points_loss=0`.
- Run tests with `uv run pytest <path>`. The repo defines `addopts = "--reuse-db"` so the DB is reused between runs.

---

## Task 1: Module skeleton with `Row` dataclass

**Files:**
- Create: `soccer/standings.py`
- Test: `soccer/tests/test_standings.py`

- [ ] **Step 1: Write a failing test for the `Row` dataclass shape**

Create `soccer/tests/test_standings.py`:

```python
"""Tests for soccer.standings.compute (#21)."""

import pytest

from soccer.standings import Row


def test_row_defaults():
    """Row() is constructible with only a team; all numeric fields
    default to 0 and flag fields default to False/0."""
    sentinel_team = object()
    r = Row(team=sentinel_team)
    assert r.team is sentinel_team
    assert r.played == 0
    assert r.won == 0
    assert r.drawn == 0
    assert r.lost == 0
    assert r.goals_for == 0
    assert r.goals_against == 0
    assert r.goal_diff == 0
    assert r.points == 0
    assert r.h2h_points == 0
    assert r.h2h_goal_diff == 0
    assert r.rank == 0
    assert r.qualifies is False
    assert r.resolved_by_fallback is False


def test_row_has_slots():
    """Row uses slots=True to catch attribute typos at dev time."""
    r = Row(team=object())
    with pytest.raises(AttributeError):
        r.nonexistent_attr = 42
```

- [ ] **Step 2: Run tests, verify they fail with ImportError**

Run: `uv run pytest soccer/tests/test_standings.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'soccer.standings'`.

- [ ] **Step 3: Implement the `Row` dataclass**

Create `soccer/standings.py`:

```python
"""Standings computation (#21).

Pure Python; reads StageEntry (SSOT) and scored Match rows and returns
a totally-ordered list of Row objects per spec §8.

No views. No caching. HTML (#30) and API (#34) callers live elsewhere.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.models import Stage, Team


@dataclass(slots=True)
class Row:
    """One team's row in the standings table.

    Numeric fields are folded in the main pass; ``h2h_points`` /
    ``h2h_goal_diff`` are populated only when the row was involved in
    a (Points, GD) tie. ``rank``, ``qualifies``, and
    ``resolved_by_fallback`` are set after sorting.
    """

    team: "Team"
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    goals_for: int = 0
    goals_against: int = 0
    goal_diff: int = 0
    points: int = 0
    h2h_points: int = 0
    h2h_goal_diff: int = 0
    rank: int = 0
    qualifies: bool = False
    resolved_by_fallback: bool = False
```

- [ ] **Step 4: Run tests, verify they pass**

Run: `uv run pytest soccer/tests/test_standings.py -v`
Expected: 2 PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/standings.py soccer/tests/test_standings.py
git commit -F - <<'EOF'
feat(soccer): introduce standings.Row dataclass (#21)

Standings computation will return a ranked list of Row objects per
spec §8.1. Row is a mutable @dataclass(slots=True) so the spec's
sort-then-annotate pattern maps one-to-one; slots prevents attribute
typos from silently succeeding.

- Add soccer/standings.py with the Row dataclass only; compute() lands
  in the next commit
- Add soccer/tests/test_standings.py pinning the Row default shape
  and slots behaviour
EOF
```

---

## Task 2: `compute` skeleton — empty stage returns empty list

**Files:**
- Modify: `soccer/standings.py`
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Write failing tests for the empty-stage path**

Append to `soccer/tests/test_standings.py`:

```python
from core.models import StageEntry
from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
from soccer.standings import compute


@pytest.mark.django_db
def test_compute_empty_stage_returns_empty_list():
    """A stage with zero entries returns an empty list."""
    stage = StageFactory()
    assert compute(stage) == []


@pytest.mark.django_db
def test_compute_single_entry_zero_matches():
    """A stage with one entry and no matches returns a single row,
    rank=1, played=0."""
    stage = StageFactory()
    team = TeamFactory(league=stage.league)
    StageEntryFactory(stage=stage, team=team)
    rows = compute(stage)
    assert len(rows) == 1
    assert rows[0].team == team
    assert rows[0].rank == 1
    assert rows[0].played == 0
    assert rows[0].points == 0
    assert rows[0].qualifies is False  # no soccer_config → no qualifiers
```

- [ ] **Step 2: Run tests, verify they fail**

Run: `uv run pytest soccer/tests/test_standings.py::test_compute_empty_stage_returns_empty_list soccer/tests/test_standings.py::test_compute_single_entry_zero_matches -v`
Expected: FAIL with `ImportError: cannot import name 'compute'`.

- [ ] **Step 3: Implement a minimal `compute` that handles entries but no matches**

Append to `soccer/standings.py`:

```python
from core.models import StageEntry
from soccer.models import Match, SoccerStageConfig


_STAT_STATUSES = frozenset(
    {
        Match.Status.COMPLETED,
        Match.Status.FORFEITED,
        Match.Status.WITHDRAWN_FORFEIT,
    }
)


def compute(stage: "Stage", group: int | None = None) -> list[Row]:
    """Compute standings for ``stage`` (optionally filtered to ``group``).

    Returns rows ordered by rank ascending. Always yields a total order;
    ties on all sporting criteria are broken by the deterministic
    fallback (``start_number`` ASC, ``seed`` ASC, ``id`` ASC), and
    those rows (except the top of each tied subgroup) are marked
    ``resolved_by_fallback=True``.

    ``group=None`` means "no group filter". For multi-group round-robin
    stages the caller iterates groups and calls this once per group.
    """
    entries_qs = stage.entries.filter(
        status__in={StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN}
    ).select_related("team")
    if group is not None:
        entries_qs = entries_qs.filter(group=group)

    rows: dict[int, Row] = {e.team_id: Row(team=e.team) for e in entries_qs}

    matches_qs = stage.matches.filter(status__in=_STAT_STATUSES).select_related(
        "home_team", "away_team"
    )
    if group is not None:
        matches_qs = matches_qs.filter(group=group)
    matches = list(matches_qs)

    _fold_match_stats(rows, matches)

    all_rows = list(rows.values())
    matches_by_pair = _index_h2h(matches)
    ranked = _rank_partition(all_rows, matches_by_pair)

    num_q = _num_qualifiers(stage)
    for i, row in enumerate(ranked, start=1):
        row.rank = i
        row.qualifies = num_q is not None and i <= num_q
    return ranked


def _fold_match_stats(rows: dict[int, Row], matches: list[Match]) -> None:
    """Mutate rows in place with match-level stats (played, W/D/L,
    goals, points). Byes contribute to the home side only."""
    for m in matches:
        if m.is_bye:
            row = rows.get(m.home_team_id)
            if row is None:
                continue
            row.played += 1
            row.won += 1
            row.goals_for += m.home_goals
            row.points += m.home_points
            continue

        home = rows.get(m.home_team_id)
        away = rows.get(m.away_team_id)
        for row, own_g, opp_g, own_p in (
            (home, m.home_goals, m.away_goals, m.home_points),
            (away, m.away_goals, m.home_goals, m.away_points),
        ):
            if row is None:
                continue
            row.played += 1
            row.goals_for += own_g
            row.goals_against += opp_g
            row.points += own_p
            if own_g > opp_g:
                row.won += 1
            elif own_g < opp_g:
                row.lost += 1
            else:
                row.drawn += 1
    for row in rows.values():
        row.goal_diff = row.goals_for - row.goals_against


def _index_h2h(matches: list[Match]) -> dict[frozenset, list[Match]]:
    """Index non-bye matches by ``frozenset({home_id, away_id})``.

    Byes never create a pair entry (their ``away_team_id`` is None), so
    H2H computations naturally exclude them per spec §8.3.
    """
    idx: dict[frozenset, list[Match]] = {}
    for m in matches:
        if m.is_bye or m.home_team_id is None or m.away_team_id is None:
            continue
        key = frozenset({m.home_team_id, m.away_team_id})
        idx.setdefault(key, []).append(m)
    return idx


def _rank_partition(subset: list[Row], matches_by_pair) -> list[Row]:
    """Sort ``subset`` per the full tiebreaker chain. Recursive only
    insofar as each (Points, GD)-tied group drops into H2H; there is
    no unbounded recursion — after H2H we fall straight to the
    deterministic fallback."""
    if len(subset) <= 1:
        return list(subset)

    by_pg = sorted(subset, key=lambda r: (-r.points, -r.goal_diff))
    result: list[Row] = []
    for g in _group_consecutive(by_pg, key=lambda r: (r.points, r.goal_diff)):
        if len(g) == 1:
            result.extend(g)
            continue
        result.extend(_resolve_h2h(g, matches_by_pair))
    return result


def _resolve_h2h(tied: list[Row], matches_by_pair) -> list[Row]:
    """Compute H2H points + GD among the tied subset, sort, then apply
    deterministic fallback to any still-tied subgroup.

    Clears ``h2h_points`` / ``h2h_goal_diff`` before recomputing so a
    row involved in multiple tie brackets (only possible if rows mutate
    between calls — we don't) would not accumulate stale values.
    """
    for r in tied:
        r.h2h_points = 0
        r.h2h_goal_diff = 0
    for r in tied:
        for opp in tied:
            if opp.team.id == r.team.id:
                continue
            key = frozenset({r.team.id, opp.team.id})
            for m in matches_by_pair.get(key, ()):
                if m.home_team_id == r.team.id:
                    own_g, opp_g, own_p = m.home_goals, m.away_goals, m.home_points
                else:
                    own_g, opp_g, own_p = m.away_goals, m.home_goals, m.away_points
                r.h2h_points += own_p
                r.h2h_goal_diff += own_g - opp_g

    by_h = sorted(tied, key=lambda r: (-r.h2h_points, -r.h2h_goal_diff))
    result: list[Row] = []
    for sg in _group_consecutive(
        by_h, key=lambda r: (r.h2h_points, r.h2h_goal_diff)
    ):
        if len(sg) == 1:
            result.extend(sg)
            continue
        ordered = sorted(sg, key=_fallback_key)
        # Parent spec §8.1: mark rows that were pushed DOWN by the
        # fallback. Top row of each tied subgroup is not marked.
        for row in ordered[1:]:
            row.resolved_by_fallback = True
        result.extend(ordered)
    return result


def _fallback_key(r: Row):
    """Deterministic-fallback sort key: start_number ASC, seed ASC,
    id ASC. NULL values sort last via ``float('inf')``; a plain
    ``None`` in the tuple would raise under Python's typed comparison."""
    t = r.team
    sn = t.start_number if t.start_number is not None else float("inf")
    sd = t.seed if t.seed is not None else float("inf")
    return (sn, sd, t.id)


def _group_consecutive(rows, key):
    """Yield consecutive runs of ``rows`` that share ``key(row)``.

    Equivalent to ``itertools.groupby`` materialised as lists; spelt
    out to make the tiebreaker flow readable end-to-end.
    """
    group: list[Row] = []
    current_key = object()  # sentinel distinct from any real key
    for row in rows:
        k = key(row)
        if k != current_key:
            if group:
                yield group
            group = [row]
            current_key = k
        else:
            group.append(row)
    if group:
        yield group


def _num_qualifiers(stage) -> int | None:
    """Return ``num_qualifiers`` from the stage's SoccerStageConfig, or
    None if no config exists. A missing config is not an error here —
    ``compute`` is called on freshly-built stages in tests and by
    callers that simply don't care about qualification status."""
    try:
        return stage.soccer_config.num_qualifiers
    except SoccerStageConfig.DoesNotExist:
        return None
```

- [ ] **Step 4: Run tests, verify the two new tests pass**

Run: `uv run pytest soccer/tests/test_standings.py -v`
Expected: 4 PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/standings.py soccer/tests/test_standings.py
git commit -F - <<'EOF'
feat(soccer): land standings.compute skeleton + empty-stage tests (#21)

Implements the pure compute() entry point end-to-end: read StageEntry
(active/withdrawn), read scored Match rows (completed, forfeited,
withdrawn_forfeit), fold into Row objects, sort by Points→GD→H2H→
fallback, assign rank and qualifies. Further test coverage across
every tiebreaker rung lands in follow-up commits.

- Add compute() and the module-private tiebreak engine (_rank_partition,
  _resolve_h2h, _fallback_key, _group_consecutive)
- H2H index keyed on frozenset({home_id, away_id}) so bye rows (with
  away_team_id=None) are structurally excluded per spec §8.3
- _num_qualifiers swallows the DoesNotExist only — a stage without a
  SoccerStageConfig is a legitimate call site (tests, bare stages)
- Pin empty-stage and single-entry-no-matches behaviour in tests
EOF
```

---

## Task 3: Test — points-only ranking

**Files:**
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Add a shared fixture helper and the test**

Append to `soccer/tests/test_standings.py`:

```python
import datetime

from django.utils import timezone

from soccer.models import Match
from soccer.tests.factories import MatchFactory


def _complete(match, home_goals, away_goals, *, reporter=None):
    """Transition a scheduled match to completed with the given score.

    MatchFactory produces a scheduled row; completed matches require
    reported_by + reported_at + goals (enforced in Match._validate).
    Auto-points kicks in because both home_points / away_points are
    null — this matches the normal result-entry path.
    """
    if reporter is None:
        from core.tests.factories import UserFactory

        reporter = UserFactory()
    match.status = Match.Status.COMPLETED
    match.home_goals = home_goals
    match.away_goals = away_goals
    match.reported_by = reporter
    match.reported_at = timezone.now()
    match.save()
    match.refresh_from_db()
    return match


@pytest.mark.django_db
def test_points_only_ranking():
    """Two teams, team A wins the only match; A ranks 1, B ranks 2."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    StageEntryFactory(stage=stage, team=a)
    StageEntryFactory(stage=stage, team=b)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 3, 1)

    rows = compute(stage)
    assert [r.team for r in rows] == [a, b]
    assert rows[0].rank == 1
    assert rows[0].won == 1 and rows[0].drawn == 0 and rows[0].lost == 0
    assert rows[0].points == stage.league.tournament.points_win
    assert rows[0].goals_for == 3 and rows[0].goals_against == 1
    assert rows[0].goal_diff == 2
    assert rows[1].rank == 2
    assert rows[1].points == stage.league.tournament.points_loss
    assert rows[1].goal_diff == -2
    for r in rows:
        assert r.resolved_by_fallback is False
```

- [ ] **Step 2: Run test, verify it passes**

Run: `uv run pytest soccer/tests/test_standings.py::test_points_only_ranking -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_standings.py
git commit -F - <<'EOF'
test(soccer): pin points-only standings ranking (#21)

First of the tiebreaker-rung tests: two teams, one match, the winner
outranks the loser on plain competition points. Also pins the _complete
helper that the remaining tiebreaker tests will share.

- Add _complete(match, home_goals, away_goals) helper: drives a
  MatchFactory scheduled row through the completed-status transition
  (reported_by + reported_at + goals), auto-points via the existing
  Match._auto_points path
- Assert the full Row shape (played/W/D/L/goals/GD/points/rank) plus
  resolved_by_fallback=False on a clean ranking
EOF
```

---

## Task 4: Test — points tied, GD breaks

**Files:**
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Add the test**

Append:

```python
@pytest.mark.django_db
def test_gd_tiebreak_when_points_equal():
    """Three teams each 1W-1L; GD breaks: A (+4) > B (0) > C (-4)."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)

    # A beats B 5:1 (+4), B beats C 3:1 (+2), C beats A 2:0 (+2) →
    # all 3 have 1W/1L, points equal.
    # Goal diffs: A = (5-1) + (0-2) = +2
    #             B = (1-5) + (3-1) = -2
    #             C = (1-3) + (2-0) = 0
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 5, 1)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 3, 1)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=a), 2, 0)

    rows = compute(stage)
    # Ranked by GD: A(+2), C(0), B(-2).
    assert [r.team for r in rows] == [a, c, b]
    assert [r.goal_diff for r in rows] == [2, 0, -2]
    for r in rows:
        assert r.resolved_by_fallback is False
```

- [ ] **Step 2: Run, verify it passes**

Run: `uv run pytest soccer/tests/test_standings.py::test_gd_tiebreak_when_points_equal -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_standings.py
git commit -F - <<'EOF'
test(soccer): pin GD tiebreak when points tied (#21)

Three-team cycle with distinct goal differences: A (+2), C (0), B (-2).
All three sit on 1W-1L with identical points, so the ranking is
decided at the GD rung of the tiebreaker chain. No fallback involved.
EOF
```

---

## Task 5: Test — H2H points breaks a (Points, GD) tie

**Files:**
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Add the test**

Append:

```python
@pytest.mark.django_db
def test_h2h_points_breaks_tie():
    """Four teams. A and B finish with equal points and equal GD; A
    beat B head-to-head 1:0, so the H2H-points rung ranks A above B
    without touching the deterministic fallback.

    The H2H-points rung can't fire in a 3-team, 3-match round-robin —
    any such tie on (points, GD) necessarily also ties on H2H points
    (the tied subset IS the whole stage, and every team's H2H record
    matches their overall record by definition). The smallest stage
    where it fires in isolation is 4 teams with distinct results
    against a non-tied bystander.
    """
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    d = TeamFactory(league=stage.league, name="D")
    for t in (a, b, c, d):
        StageEntryFactory(stage=stage, team=t)

    # Construction:
    # A beats B 1:0, A beats C 3:0, D beats A 2:0
    #   → A: 2W-1L, GF=4, GA=2, GD=+2, points = 2*pw + pl.
    # B beats C 2:0, B beats D 1:0 (plus lost to A above)
    #   → B: 2W-1L, GF=3, GA=1, GD=+2, points = 2*pw + pl.
    # C beats D 2:1
    #   → C: 1W-2L, GD=-4, points = pw + 2*pl.
    # D: 1W-2L, GD=0, points = pw + 2*pl.
    # A and B tied on (points, GD). H2H: A beat B 1:0 → A's H2H points
    # is pw, B's is pl. A > B by the H2H-points rung.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=c), 3, 0)
    _complete(MatchFactory(stage=stage, home_team=d, away_team=a), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=d), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=d), 2, 1)

    rows = compute(stage)
    top_two = rows[:2]
    assert [r.team for r in top_two] == [a, b]
    assert top_two[0].points == top_two[1].points
    assert top_two[0].goal_diff == top_two[1].goal_diff
    assert top_two[0].h2h_points > top_two[1].h2h_points
    assert top_two[0].resolved_by_fallback is False
    assert top_two[1].resolved_by_fallback is False
```

- [ ] **Step 2: Run, verify it passes**

Run: `uv run pytest soccer/tests/test_standings.py::test_h2h_points_breaks_tie -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_standings.py
git commit -F - <<'EOF'
test(soccer): pin H2H-points rung resolving a (points, GD) tie (#21)

Four-team round-robin where teams A and B finish on identical (points,
goal difference). A beat B 1:0 head-to-head, so the H2H-points rung
resolves the tie without falling through to the deterministic fallback.

- Pin the exact ordering of the top two rows, including h2h_points
  strictly greater for the head
- Assert resolved_by_fallback=False on both to distinguish this rung
  from the 3-cycle case covered in a later test
EOF
```

---

## Task 6: Test — H2H goal difference breaks a further tie

**Files:**
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Add the test**

Append:

```python
@pytest.mark.django_db
def test_h2h_goal_diff_breaks_tie_when_h2h_points_equal():
    """Three teams tied on (points, GD); within the tied subset, H2H
    points draws two of them level but H2H goal difference splits them.

    Construction: four teams, where A, B, C all end on the same
    (points, GD). In H2H among {A, B, C}: A beats B 2:0, B beats C 2:0,
    C beats A 1:0. H2H points: A=1pw, B=1pw, C=1pw — tied. H2H GD:
    A=+1, B=0, C=-1 → A > B > C. No fallback.
    """
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    d = TeamFactory(league=stage.league, name="D")
    for t in (a, b, c, d):
        StageEntryFactory(stage=stage, team=t)

    # Intra-tied-subset cycle with asymmetric GDs.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=a), 1, 0)
    # Each of A, B, C beats D by 1:0 so their overall stats tie at
    # 2W-1L, GF = (subset cycle + 1 vs D), GA = 1, points = 2pw + pl.
    # After cycle: A GF=2, GA=1; B GF=2, GA=2; C GF=1, GA=2.
    # Add wins vs D: each gets +1 GF (so A=3, B=3, C=2) and +0 GA.
    # Not tied on GF+GA yet. Tune D-match scores to equalize GD:
    # Target GD for all three = +2 (for example). Current GDs after
    # subset: A=+1, B=0, C=-1. Need D matches to add +1, +2, +3
    # respectively.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=d), 1, 0)  # +1 → total +2
    _complete(MatchFactory(stage=stage, home_team=b, away_team=d), 2, 0)  # +2 → total +2
    _complete(MatchFactory(stage=stage, home_team=c, away_team=d), 3, 0)  # +3 → total +2

    rows = compute(stage)
    top_three = rows[:3]
    assert [r.team for r in top_three] == [a, b, c]
    # All three share (points, GD); H2H points equal; H2H GD splits them.
    assert len({r.points for r in top_three}) == 1
    assert len({r.goal_diff for r in top_three}) == 1
    assert len({r.h2h_points for r in top_three}) == 1
    assert [r.h2h_goal_diff for r in top_three] == [1, 0, -1]
    for r in top_three:
        assert r.resolved_by_fallback is False
```

- [ ] **Step 2: Run, verify it passes**

Run: `uv run pytest soccer/tests/test_standings.py::test_h2h_goal_diff_breaks_tie_when_h2h_points_equal -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_standings.py
git commit -F - <<'EOF'
test(soccer): pin H2H-GD rung resolving a further tie (#21)

Construct a four-team round-robin where A, B, C all finish on identical
(points, GD) AND have equal H2H points inside the tied subset (a
3-team cycle within the subset: A>B>C>A, each a 1-match cycle). The
cycle GDs are asymmetric (+1, 0, -1), so the H2H-GD rung resolves the
ordering without touching the deterministic fallback.
EOF
```

---

## Task 7: Test — 3-team cycle falls through to deterministic fallback

**Files:**
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Add the test**

Append:

```python
@pytest.mark.django_db
def test_three_cycle_resolves_via_fallback():
    """Classic 3-team cycle (A>B>C>A, 1:0 each) with identical
    start_number/seed fallbacks. All three finish on (1W-1L, GD=0,
    equal points, equal H2H points, equal H2H GD). Fallback orders by
    start_number ASC; rows 2 and 3 are marked resolved_by_fallback.
    Row 1 (the fallback "winner") is NOT marked, per spec §8.1."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A", start_number=1)
    b = TeamFactory(league=stage.league, name="B", start_number=2)
    c = TeamFactory(league=stage.league, name="C", start_number=3)
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)

    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=a), 1, 0)

    rows = compute(stage)
    assert [r.team for r in rows] == [a, b, c]
    # All three share every sporting criterion.
    assert len({r.points for r in rows}) == 1
    assert len({r.goal_diff for r in rows}) == 1
    assert len({r.h2h_points for r in rows}) == 1
    assert len({r.h2h_goal_diff for r in rows}) == 1
    # Fallback marking: top row unflagged, rows 2 and 3 flagged.
    assert rows[0].resolved_by_fallback is False
    assert rows[1].resolved_by_fallback is True
    assert rows[2].resolved_by_fallback is True


@pytest.mark.django_db
def test_fallback_respects_null_start_number_and_seed():
    """When start_number is NULL, the row sorts AFTER teams with any
    numeric start_number. Same for seed. Id is the ultimate tiebreak."""
    stage = StageFactory()
    # Three teams, all sporting stats will tie. Start numbers:
    # A: 5, B: None, C: None. Seeds: A: None, B: 1, C: None.
    # Expected fallback order: A (start=5) < B (start=None, seed=1) <
    # C (start=None, seed=None → ordered by id).
    a = TeamFactory(league=stage.league, name="A", start_number=5, seed=None)
    b = TeamFactory(league=stage.league, name="B", start_number=None, seed=1)
    c = TeamFactory(league=stage.league, name="C", start_number=None, seed=None)
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 1, 0)
    _complete(MatchFactory(stage=stage, home_team=c, away_team=a), 1, 0)

    rows = compute(stage)
    assert [r.team for r in rows] == [a, b, c]
    assert rows[0].resolved_by_fallback is False
    assert rows[1].resolved_by_fallback is True
    assert rows[2].resolved_by_fallback is True
```

- [ ] **Step 2: Run, verify both pass**

Run: `uv run pytest soccer/tests/test_standings.py::test_three_cycle_resolves_via_fallback soccer/tests/test_standings.py::test_fallback_respects_null_start_number_and_seed -v`
Expected: 2 PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_standings.py
git commit -F - <<'EOF'
test(soccer): pin deterministic fallback for 3-team cycle + NULL handling (#21)

Two tests covering the final rung of the tiebreaker chain:

- Classic 1:0 3-team cycle with distinct start_numbers: fallback orders
  by start_number ASC, rows 2 and 3 are marked resolved_by_fallback,
  row 1 is NOT (matches spec §8.1's i > 0 predicate).
- NULL start_number and NULL seed: NULLs sort after numeric values via
  the float('inf') sentinel in _fallback_key; final ordering degrades
  to (start_number, seed, id) ASC.
EOF
```

---

## Task 8: Test — byes contribute to standings and are excluded from H2H

**Files:**
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Add the tests**

Append:

```python
@pytest.mark.django_db
def test_bye_contribution():
    """A bye row contributes +1 played, +1 won, +10 GF, +points_win
    points, and 0 GA."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")  # bystander
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)

    # Create a bye row directly — MatchFactory doesn't default to byes.
    # The Match model canonicalises everything (10:0, points_win:0,
    # status=completed) in _apply_auto_fills.
    Match.objects.create(
        stage=stage,
        sequence=9000,
        home_team=a,
        away_team=None,
        is_bye=True,
    )

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    assert row_a.played == 1
    assert row_a.won == 1
    assert row_a.drawn == 0
    assert row_a.lost == 0
    assert row_a.goals_for == 10
    assert row_a.goals_against == 0
    assert row_a.goal_diff == 10
    assert row_a.points == stage.league.tournament.points_win


@pytest.mark.django_db
def test_bye_excluded_from_h2h():
    """When two tied teams are separated only by a bye, the bye does
    NOT count as H2H (different opponents); they fall to the fallback.

    Setup: A and B each play one real match that leaves them (points,
    GD)-tied. A also has a bye; B does not. The bye is NOT shared
    history between A and B, so H2H between A and B is empty →
    H2H points/GD are 0 for both → fallback breaks the tie.
    """
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A", start_number=1)
    b = TeamFactory(league=stage.league, name="B", start_number=2)
    c = TeamFactory(league=stage.league, name="C", start_number=3)  # opponent
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)

    # A draws C 0:0; B draws C 0:0. A and B both sit on 0W-1D-0L, GF=0,
    # GA=0, GD=0, points=points_draw. Tied.
    _complete(MatchFactory(stage=stage, home_team=a, away_team=c), 0, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 0, 0)
    # A gets a bye: +1W, +10 GF, +points_win. Now A is no longer tied
    # with B — A has more points and more GD. To keep the H2H-exclusion
    # point, drop the bye and instead set up a symmetric construction
    # where both teams have one bye each. Then both have +10 GF, +pw
    # points, and their ONLY non-bye match was the draw — H2H between
    # them is still empty.
    # Swap in a bye for B too:
    # (above lines stand; no bye for A/B yet. Add byes for both.)
    # High sequence numbers avoid colliding with MatchFactory's global
    # factory.Sequence counter across the test module.
    Match.objects.create(
        stage=stage, sequence=9000, home_team=a, away_team=None, is_bye=True
    )
    Match.objects.create(
        stage=stage, sequence=9001, home_team=b, away_team=None, is_bye=True
    )

    rows = compute(stage)
    # A and B are tied on (points, GD) — and have no H2H fixture →
    # fallback orders by start_number ASC (A=1, B=2).
    a_row = next(r for r in rows if r.team == a)
    b_row = next(r for r in rows if r.team == b)
    assert a_row.rank < b_row.rank
    assert a_row.points == b_row.points
    assert a_row.goal_diff == b_row.goal_diff
    # H2H scores zero on both — bye excluded, no direct match between
    # A and B.
    assert a_row.h2h_points == 0
    assert b_row.h2h_points == 0
    # Fallback marking: A wins the fallback (not flagged); B loses it.
    assert a_row.resolved_by_fallback is False
    assert b_row.resolved_by_fallback is True
```

- [ ] **Step 2: Run, verify both pass**

Run: `uv run pytest soccer/tests/test_standings.py::test_bye_contribution soccer/tests/test_standings.py::test_bye_excluded_from_h2h -v`
Expected: 2 PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_standings.py
git commit -F - <<'EOF'
test(soccer): pin bye contribution and H2H exclusion (#21)

Byes contribute the canonical (+1 played, +1 won, +10 GF, +0 GA,
+points_win points) shape to the home team's row per spec §8.3, and
they never enter H2H math because the pair index keys on frozenset({
home_id, away_id}) and bye rows have away_team_id=None.

- test_bye_contribution exercises the Row math directly against a
  Match(is_bye=True) row.
- test_bye_excluded_from_h2h pairs two byes with a shared draw-vs-C
  fixture; A and B tie on (points, GD), have no real H2H, so the
  standings fall through to the deterministic fallback.
EOF
```

---

## Task 9: Test — withdrawn teams remain in standings with real stats

**Files:**
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Add the test**

Append:

```python
@pytest.mark.django_db
def test_withdrawn_team_stays_in_standings_with_real_stats():
    """A team whose StageEntry.status='withdrawn' still appears in
    standings. Their pre-withdrawal results and any post-withdrawal
    forfeits contribute normally.

    Withdrawal conversion itself (scheduled → withdrawn_forfeit) is
    out of scope for this module — we set up the end state directly
    and verify compute() folds both kinds of results.
    """
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)
    # B withdraws after playing (and losing) one real match.
    b_entry = StageEntry.objects.get(stage=stage, team=b)
    b_entry.status = StageEntry.Status.WITHDRAWN
    b_entry.save()

    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 3, 0)
    # A later scheduled match converts to a withdrawn_forfeit 0:0 with
    # (points_win, 0) against B, awarded to A. Build it directly to
    # avoid depending on the withdrawal pipeline here.
    from core.tests.factories import UserFactory

    reporter = UserFactory()
    t = stage.league.tournament
    Match.objects.create(
        stage=stage,
        sequence=9000,
        home_team=a,
        away_team=b,
        home_goals=0,
        away_goals=0,
        home_points=t.points_win,
        away_points=0,
        status=Match.Status.WITHDRAWN_FORFEIT,
        reported_by=reporter,
        reported_at=timezone.now(),
    )

    rows = compute(stage)
    teams = {r.team: r for r in rows}
    assert set(teams) == {a, b}
    # A: 3:0 win + withdrawn_forfeit win. Goals: 3:0 + 0:0 = 3 GF, 0 GA.
    assert teams[a].played == 2
    assert teams[a].won == 2
    assert teams[a].goals_for == 3 and teams[a].goals_against == 0
    assert teams[a].points == 2 * t.points_win
    # B: the 0:3 loss + the withdrawn_forfeit 0:points_win loss.
    assert teams[b].played == 2
    assert teams[b].lost == 2
    assert teams[b].goals_for == 0 and teams[b].goals_against == 3
    assert teams[b].points == 0
```

- [ ] **Step 2: Run, verify it passes**

Run: `uv run pytest soccer/tests/test_standings.py::test_withdrawn_team_stays_in_standings_with_real_stats -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_standings.py
git commit -F - <<'EOF'
test(soccer): pin withdrawn-team handling in standings (#21)

A team whose StageEntry.status='withdrawn' still appears in the
standings table. compute() treats them as a regular entry and folds
both their pre-withdrawal results and any post-withdrawal forfeits
via the normal match-fold path — no special casing per spec §7.
EOF
```

---

## Task 10: Test — multi-group filter, forfeits, and cancelled excluded

**Files:**
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Add the tests**

Append:

```python
@pytest.mark.django_db
def test_group_filter_isolates_groups():
    """compute(stage, group=1) ignores group 2 matches and entries."""
    stage = StageFactory()
    # Group 1: A (winner), B (loser). Group 2: C, D.
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    d = TeamFactory(league=stage.league, name="D")
    StageEntryFactory(stage=stage, team=a, group=1)
    StageEntryFactory(stage=stage, team=b, group=1)
    StageEntryFactory(stage=stage, team=c, group=2)
    StageEntryFactory(stage=stage, team=d, group=2)

    _complete(MatchFactory(stage=stage, group=1, home_team=a, away_team=b), 2, 0)
    _complete(MatchFactory(stage=stage, group=2, home_team=c, away_team=d), 5, 0)

    rows_g1 = compute(stage, group=1)
    assert {r.team for r in rows_g1} == {a, b}
    assert rows_g1[0].team == a

    rows_g2 = compute(stage, group=2)
    assert {r.team for r in rows_g2} == {c, d}
    assert rows_g2[0].team == c
    # Crosscheck: group 2's big win doesn't leak into group 1's GD.
    assert next(r for r in rows_g1 if r.team == a).goals_for == 2


@pytest.mark.django_db
def test_forfeit_contributes_to_standings():
    """A forfeited match carries points_win:0 and counts as a real
    win/loss in standings."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)

    from core.tests.factories import UserFactory

    reporter = UserFactory()
    t = stage.league.tournament
    m = MatchFactory(stage=stage, home_team=a, away_team=b)
    m.status = Match.Status.FORFEITED
    m.home_goals = 0
    m.away_goals = 0
    m.home_points = t.points_win
    m.away_points = 0
    m.reported_by = reporter
    m.reported_at = timezone.now()
    m.save()

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    assert row_a.played == 1 and row_a.won == 1
    assert row_a.points == t.points_win
    assert row_b.played == 1 and row_b.lost == 1
    assert row_b.points == 0


@pytest.mark.django_db
def test_cancelled_match_excluded():
    """Cancelled matches carry no score and must not touch standings."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)

    m = MatchFactory(stage=stage, home_team=a, away_team=b)
    m.status = Match.Status.CANCELLED
    m.save()

    rows = compute(stage)
    for r in rows:
        assert r.played == 0
        assert r.points == 0
```

- [ ] **Step 2: Run, verify all three pass**

Run: `uv run pytest soccer/tests/test_standings.py::test_group_filter_isolates_groups soccer/tests/test_standings.py::test_forfeit_contributes_to_standings soccer/tests/test_standings.py::test_cancelled_match_excluded -v`
Expected: 3 PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_standings.py
git commit -F - <<'EOF'
test(soccer): pin group filter, forfeit contribution, cancelled exclusion (#21)

- Group filter: compute(stage, group=1) returns only group 1 entries
  and never folds group 2 matches into any row's stats.
- Forfeit contribution: forfeited matches carry points_win:0 and count
  as a real win/loss (spec §9-adjacent: any status with a final score
  contributes).
- Cancelled exclusion: cancelled matches carry no score and the
  constants _STAT_STATUSES filter keeps them out of the fold path.
EOF
```

---

## Task 11: Test — `num_qualifiers` drives `qualifies` flag; explicit points override respected

**Files:**
- Modify: `soccer/tests/test_standings.py`

- [ ] **Step 1: Add the tests**

Append:

```python
@pytest.mark.django_db
def test_qualifies_flag_from_soccer_config():
    """qualifies=True for ranks <= soccer_config.num_qualifiers; False
    otherwise. With no config, no row qualifies."""
    from soccer.tests.factories import SoccerStageConfigFactory

    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    c = TeamFactory(league=stage.league, name="C")
    for t in (a, b, c):
        StageEntryFactory(stage=stage, team=t)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=b), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=a, away_team=c), 2, 0)
    _complete(MatchFactory(stage=stage, home_team=b, away_team=c), 2, 0)

    # No soccer_config yet → no qualifiers.
    rows = compute(stage)
    assert [r.qualifies for r in rows] == [False, False, False]

    # With num_qualifiers=2, top two qualify.
    SoccerStageConfigFactory(stage=stage, num_qualifiers=2)
    rows = compute(stage)
    assert [r.qualifies for r in rows] == [True, True, False]


@pytest.mark.django_db
def test_explicit_points_override_respected():
    """Host-supplied explicit (home_points, away_points) win out over
    auto-points from goal comparison. Spec §8.1 apply_match comment."""
    stage = StageFactory()
    a = TeamFactory(league=stage.league, name="A")
    b = TeamFactory(league=stage.league, name="B")
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)

    from core.tests.factories import UserFactory

    reporter = UserFactory()
    t = stage.league.tournament
    # Normally 3:0 → auto points would be (points_win, points_loss).
    # Override to a technical (points_win, 0) — e.g., host awards a
    # clean 3:0 loss.
    m = MatchFactory(stage=stage, home_team=a, away_team=b)
    m.status = Match.Status.COMPLETED
    m.home_goals = 3
    m.away_goals = 0
    m.home_points = t.points_win
    m.away_points = 0
    m.reported_by = reporter
    m.reported_at = timezone.now()
    m.save()

    rows = compute(stage)
    row_a = next(r for r in rows if r.team == a)
    row_b = next(r for r in rows if r.team == b)
    assert row_a.points == t.points_win
    assert row_b.points == 0
    # With default points_loss=0, the auto path would also yield 0 for
    # B. Flip Tournament.points_loss to a non-zero value to make the
    # override observable.
    t.points_loss = 1
    t.save()
    rows = compute(stage)
    row_b = next(r for r in rows if r.team == b)
    # Override persists: B is still on 0 points, not the new
    # points_loss=1 value, because the match carried explicit
    # home_points/away_points at save time and compute() reads those.
    assert row_b.points == 0
```

- [ ] **Step 2: Run, verify both pass**

Run: `uv run pytest soccer/tests/test_standings.py::test_qualifies_flag_from_soccer_config soccer/tests/test_standings.py::test_explicit_points_override_respected -v`
Expected: 2 PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_standings.py
git commit -F - <<'EOF'
test(soccer): pin qualifies flag + explicit points override (#21)

- qualifies: driven by SoccerStageConfig.num_qualifiers; when no
  config exists or num_qualifiers is None, no row qualifies.
- Explicit points override: when a match carries non-null
  home_points/away_points (host-set technical result), compute() folds
  THOSE values, not the auto-computed ones implied by goal comparison.
EOF
```

---

## Task 12: Self-review pass — run the full suite

**Files:** none (verification only)

- [ ] **Step 1: Run the full standings test file**

Run: `uv run pytest soccer/tests/test_standings.py -v`
Expected: every test PASS.

- [ ] **Step 2: Run lint on the new module**

Run: `uv run ruff check soccer/standings.py soccer/tests/test_standings.py`
Expected: no errors.

Run: `uv run ruff format --check soccer/standings.py soccer/tests/test_standings.py`
Expected: no formatting issues. If anything needs formatting, run the formatter:

Run: `uv run ruff format soccer/standings.py soccer/tests/test_standings.py`

- [ ] **Step 3: Run the full test suite to confirm no regressions**

Run: `uv run pytest`
Expected: all green.

- [ ] **Step 4: If any fixes were needed above, commit them**

```bash
git add -p
git commit -F - <<'EOF'
chore(soccer): ruff lint/format for standings (#21)

Post-implementation cleanup pass: apply ruff check + ruff format to
soccer/standings.py and soccer/tests/test_standings.py so the new
files match the repo's style baseline.
EOF
```

(If there are no changes after ruff, skip the commit.)

---

## Self-Review Against Spec

**Spec coverage:**
- §8.1 algorithm → Task 2 implements end-to-end.
- §8.2 tiebreaker chain → Tasks 3 (points), 4 (GD), 5 (H2H points), 6 (H2H GD), 7 (fallback). All rungs covered.
- §8.3 bye handling → Task 8.
- Withdrawn teams → Task 9.
- Forfeit/withdrawn-forfeit inclusion, cancelled exclusion → Task 10.
- Multi-group filter → Task 10.
- `num_qualifiers` → Task 11.
- Explicit `home_points` / `away_points` override → Task 11.
- `resolved_by_fallback` top-row-unmarked semantics (spec §8.1 `i > 0` clause) → Task 7.

**Placeholder scan:** No "TBD", no "similar to", no "appropriate error handling". Every test body is fully spelled out.

**Type consistency:** `Row` fields referenced in tests (`points`, `goal_diff`, `h2h_points`, `resolved_by_fallback`, `qualifies`, `rank`) match the dataclass definition in Task 1. `compute(stage, group=None)` signature is consistent across all tests.
