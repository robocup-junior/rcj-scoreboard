# Standings computation

_Spec for GitHub issue [#21](../../../issues/21). Pure function that
downstream HTML (#30) and API (#34) views call. No views, no caching._

_Parent spec: [§8 Standings](2026-04-15-rcj-scoreboard-design.md)._

## 1. Goal

Implement `soccer.standings.compute(stage, group=None)` — a pure-Python
function that reads from `StageEntry` (SSOT) plus the stage's scored
`Match` rows and returns a ranked list of `Row` objects for one stage
(or one group within a stage).

The full tiebreaker chain — Points → GD → H2H Points → H2H GD → a
deterministic fallback — always yields a total order. The final
fallback flags the affected rows for the UI warning icon.

## 2. Non-goals

- Standings HTML view (tracked under #30).
- API standings endpoint (tracked under #34).
- Caching / materialized-view strategy (spec §8: on-demand in v1).
- Tie-at-cut confirm modal (lives in #25 auto-seed flow, not here).
- Multi-stage / cross-stage aggregation.

## 3. Module layout

```
soccer/standings.py  — Row dataclass + compute() + tiebreak helpers
soccer/tests/test_standings.py
```

One module, one public entry point. The tiebreak helpers (`_h2h_stats`,
`_fallback_key`, `_rank_partition`) are module-private functions; they
are small and only used by `compute`, so a separate helpers module is
over-abstracted for this scope.

## 4. Public API

```python
# soccer/standings.py

from dataclasses import dataclass
from core.models import Stage, Team

@dataclass(slots=True)
class Row:
    team: Team
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    goals_for: int = 0
    goals_against: int = 0
    goal_diff: int = 0
    points: int = 0
    # Head-to-head stats are populated when the row was involved in a
    # tied subset; exposed so the UI can render "tied on H2H" tooltips.
    h2h_points: int = 0
    h2h_goal_diff: int = 0
    # Populated after ranking.
    rank: int = 0
    qualifies: bool = False
    resolved_by_fallback: bool = False


def compute(stage: Stage, group: int | None = None) -> list[Row]:
    """Compute standings for a stage (optionally filtered to one group).

    Returns rows ordered by rank ascending (rank=1 first). Always
    returns a total order; ties on all sporting criteria are broken by
    the deterministic fallback (``start_number`` ASC, ``seed`` ASC,
    ``id`` ASC), and each such row is marked
    ``resolved_by_fallback=True``.

    ``group=None`` means "no group filter" — suitable for single-group
    stages (Swiss, Single-Elim). For multi-group round-robin stages
    callers iterate groups and call ``compute`` once per group.
    """
```

No custom exception type. Invalid input (stage without a soccer config,
unknown status values, etc.) is either a programmer error (surface via
Django's native exceptions) or a legitimate no-op (empty entries →
empty list).

## 5. Algorithm

### 5.1 Inputs

```python
entries = (
    stage.entries
    .filter(status__in={StageEntry.Status.ACTIVE, StageEntry.Status.WITHDRAWN})
    .select_related("team")
)
if group is not None:
    entries = entries.filter(group=group)
```

`advanced` / `eliminated` entries are set by the next stage's
auto-seeding pipeline (#25) and are not a signal to exclude a team
from its own stage's standings — they're already done. But they also
wouldn't appear on the *current* stage's StageEntry rows; they'd be
on the *next* stage. So in practice `{active, withdrawn}` covers every
entry that belongs to the current stage.

```python
STAT_STATUSES = {
    Match.Status.COMPLETED,
    Match.Status.FORFEITED,
    Match.Status.WITHDRAWN_FORFEIT,
}
matches = (
    stage.matches
    .filter(status__in=STAT_STATUSES)
    .select_related("home_team", "away_team")
)
if group is not None:
    matches = matches.filter(group=group)
```

Rationale: any status that carries a final score contributes to
standings. `cancelled` has no score (`_record_invariant_errors`
enforces no goals/points on cancelled) and is excluded. Forfeits and
withdrawn-forfeits carry `points_win:0`-shaped results and *are*
included in H2H too — the non-playing side's absence is reflected in
the score itself.

### 5.2 Fold match stats

```python
rows: dict[int, Row] = {e.team_id: Row(team=e.team) for e in entries}

for m in matches:
    if m.is_bye:
        row = rows.get(m.home_team_id)
        if row is None:
            continue  # bye referencing a team not in our entries set
        row.played += 1
        row.won += 1
        row.goals_for += m.home_goals       # canonically 10
        row.points += m.home_points         # canonically points_win
        continue

    home = rows.get(m.home_team_id)
    away = rows.get(m.away_team_id)
    for row, own_goals, opp_goals, own_points in (
        (home, m.home_goals, m.away_goals, m.home_points),
        (away, m.away_goals, m.home_goals, m.away_points),
    ):
        if row is None:
            continue
        row.played += 1
        row.goals_for += own_goals
        row.goals_against += opp_goals
        row.points += own_points
        if own_goals > opp_goals:
            row.won += 1
        elif own_goals < opp_goals:
            row.lost += 1
        else:
            row.drawn += 1

for row in rows.values():
    row.goal_diff = row.goals_for - row.goals_against
```

The `row is None` guard handles the edge case where a match references
a team that is not in the filtered entry set (e.g., a `group=1` call
on a stage where group 2's matches reference a team not in group 1 —
defence against unexpected data, not a happy path).

### 5.3 Rank

```python
def compute(stage, group=None) -> list[Row]:
    ...
    all_rows = list(rows.values())
    matches_by_pair = _index_h2h(matches)  # pair frozenset -> list[Match]
    ranked = _rank_partition(all_rows, matches_by_pair)
    num_q = _num_qualifiers(stage)
    for i, row in enumerate(ranked, start=1):
        row.rank = i
        row.qualifies = num_q is not None and i <= num_q
    return ranked
```

`_rank_partition` is the recursive tiebreaker engine:

```python
def _rank_partition(subset: list[Row], matches_by_pair) -> list[Row]:
    """Return ``subset`` sorted per the full tiebreaker chain."""
    if len(subset) <= 1:
        return list(subset)

    # Level 1: Points desc, then GD desc.
    by_pg = sorted(subset, key=lambda r: (-r.points, -r.goal_diff))
    groups = _group_consecutive(by_pg, key=lambda r: (r.points, r.goal_diff))
    result: list[Row] = []
    for g in groups:
        if len(g) == 1:
            result.extend(g)
            continue
        result.extend(_resolve_h2h(g, matches_by_pair))
    return result


def _resolve_h2h(tied: list[Row], matches_by_pair) -> list[Row]:
    """Resolve a (points, GD)-tied subset by H2H then fallback.

    Computes H2H stats against ONLY the tied subset (not the whole
    stage). Byes are excluded from H2H by construction — they never
    appear in ``matches_by_pair`` because the index keys only on pairs
    of real team ids.
    """
    tied_ids = {r.team.id for r in tied}
    for r in tied:
        r.h2h_points = 0
        r.h2h_goal_diff = 0
    for r in tied:
        for opp in tied:
            if opp.team.id == r.team.id:
                continue
            for m in matches_by_pair.get(
                frozenset({r.team.id, opp.team.id}), ()
            ):
                if m.home_team_id == r.team.id:
                    own_g, opp_g, own_p = m.home_goals, m.away_goals, m.home_points
                else:
                    own_g, opp_g, own_p = m.away_goals, m.home_goals, m.away_points
                r.h2h_points += own_p
                r.h2h_goal_diff += own_g - opp_g

    by_h = sorted(tied, key=lambda r: (-r.h2h_points, -r.h2h_goal_diff))
    subgroups = _group_consecutive(
        by_h, key=lambda r: (r.h2h_points, r.h2h_goal_diff)
    )
    result: list[Row] = []
    for sg in subgroups:
        if len(sg) == 1:
            result.extend(sg)
            continue
        # All sporting criteria have tied; apply deterministic fallback.
        ordered = sorted(sg, key=_fallback_key)
        # Parent spec §8.1 marks rows that were pushed DOWN by the
        # fallback — i.e., the top row of a tied subgroup is not
        # marked (it "won" the fallback); every row below it is.
        for row in ordered[1:]:
            row.resolved_by_fallback = True
        result.extend(ordered)
    return result


def _fallback_key(r: Row):
    # None sorts last via a large sentinel — (None, seed) would raise
    # TypeError under Python's typed comparison.
    t = r.team
    sn = t.start_number if t.start_number is not None else float("inf")
    sd = t.seed if t.seed is not None else float("inf")
    return (sn, sd, t.id)


def _group_consecutive(rows, key):
    """Yield consecutive runs of ``rows`` that share ``key(row)``."""
    # Standard groupby over a pre-sorted iterable.
```

Notes:

- **No unbounded recursion.** After H2H we fall through to the
  deterministic fallback. A tied subgroup is never fed back into level 1.
- **H2H is computed on the tied subset only** — matches between a
  tied team and a non-tied team are irrelevant at that level.
- **Byes excluded from H2H** naturally: the pair index
  `matches_by_pair` is keyed on `frozenset({home_id, away_id})`, and
  byes have `away_team_id = None`. They never create a pair entry.
- **Forfeits included in H2H.** They have real team ids on both sides,
  real points/goals. The non-playing team "losing 0 : points_win" is
  the legitimate sporting outcome.

### 5.4 `resolved_by_fallback` marking

A row is marked `resolved_by_fallback=True` iff it was pushed below
another row in a ≥2-team subgroup that was still tied after H2H and
had to be ordered by the fallback key. The TOP row of each such
subgroup is NOT marked — it "won" the fallback. This matches the
parent spec §8.1 check (`rank[i].sporting_stats == rank[i-1]
.sporting_stats`, anchored at `i > 0`). Result: in a 3-team cycle
where all three teams tie on every sporting criterion, rows 2 and 3
are marked; row 1 is not. This drives the ⚠ icon + tooltip in the
HTML view (spec §8.2).

The H2H pass clears/rewrites `h2h_points` and `h2h_goal_diff` for
every row involved in a (points, GD) tie — rows not involved in any
tie keep `0 / 0`.

### 5.5 `qualifies`

```python
def _num_qualifiers(stage):
    try:
        return stage.soccer_config.num_qualifiers
    except SoccerStageConfig.DoesNotExist:
        return None
```

`num_qualifiers` is optional on the config. When unset, no row
qualifies — the caller decides whether to render the column.

## 6. Bye handling

Byes are `Match` rows with `is_bye=True`. Per spec §8.3 and the
canonical shape enforced in `Match._record_bye_errors`:

- +1 `played`, +1 `won`.
- +10 `goals_for`, +0 `goals_against`, +10 `goal_diff`.
- +`tournament.points_win` `points`.
- **Excluded from H2H** (enforced structurally by the pair index).

## 7. Withdrawn teams

`StageEntry.status=withdrawn` teams remain in the standings with
whatever they actually accumulated:

- Matches they played before withdrawing keep their real scores and
  contribute normally.
- Matches scheduled after withdrawal are converted to forfeits by the
  withdrawal pipeline (#16); those forfeit rows contribute via the
  normal match-fold path.

No special-casing. The entry is counted because it is in the
`{active, withdrawn}` set; their accumulated stats reflect reality.

## 8. Multi-group semantics

`compute(stage, group=None)` on a multi-group RR stage would fold
matches and entries across all groups into one table. This is never
the right call for RR (groups are independent), but the function does
not raise — callers are expected to iterate groups. The design choice
is: keep `compute` dumb, no stage-type introspection, no group-
inference. The pattern downstream is:

```python
for g in sorted(set(stage.entries.values_list("group", flat=True))):
    rows = compute(stage, group=g)
    ...
```

For Swiss / Single-Elim stages every entry has `group=None`, so
`compute(stage)` (no group argument) does the right thing.

## 9. Tests

New file: `soccer/tests/test_standings.py`.

Factory reuse: use `soccer/tests/factories.py` where it already
supports Tournament, League, Stage, Team, StageEntry, and Match. If a
factory for a specific shape is missing (e.g. bye match), build it
inline in the test rather than inflate `factories.py` for this one
scope.

### Tiebreaker rungs

- **Points only.** Two teams, one wins both their matches → rank 1.
- **Points tied, GD breaks.** A and B each 1W-1L with same
  points; A has +3 GD, B has -3 GD.
- **Points + GD tied, H2H points break.** Three teams with identical
  W-D-L and GD; A beat B by `x:y`, B beat C by `y:x`, C beat A by
  `x:y` is a CYCLE — see next test. Simpler case: two teams tied, one
  beat the other head-to-head.
- **H2H points tied, H2H GD breaks.** Two-team H2H that drew: fall
  through to H2H GD? (Two-team H2H where teams drew would tie on
  H2H points too; H2H GD would also be zero. Fall through to
  fallback.) Use a 3-team tied subset where after level-1 tie two
  teams are H2H-points-tied but GD-different.
- **Fallback only (3-team cycle).** A>B, B>C, C>A, all 1:0, identical
  GD=0. Level 1 ties; level 2 H2H gives each +win-points and 0 GD;
  still tied. Fallback orders by `start_number` ASC. The top row is
  NOT marked `resolved_by_fallback`; the two rows beneath are. (Tests
  pin the exact top-row-clear, others-marked behaviour to catch
  regressions against the §8.1 pseudocode.)

### Bye contribution

- Team with one bye and one win: played=2, won=2, GF=20, GA=0 (or
  whatever the non-bye match had), points as expected.
- Bye-holder tied with another team on (points, GD) but loses H2H
  head-to-head because byes are excluded → other team ranks higher.

### Withdrawn teams

- Team plays one match (scores 3:0), then withdraws; remaining
  matches auto-convert to forfeits (set up by the test fixtures).
  Row present, stats reflect played=real+forfeits.

### Multi-group filter

- Stage with group=1 and group=2. `compute(stage, group=1)` returns
  only group 1 teams; group 2 matches don't leak.

### Edge cases

- Empty stage (no entries) → `[]`.
- Single-entry group → one row, `rank=1`, `played=0`, no matches.
- `num_qualifiers=None` → every row `qualifies=False`.
- `num_qualifiers=2` → top 2 rows `qualifies=True`, rest False.
- Explicit `home_points` / `away_points` override (host manually set
  3:0 for a technical win) — row totals reflect the override.
- Cancelled match between two teams → not counted; both rows show
  played=0 for that fixture.

## 10. Performance

Stages are small (tens of entries, low hundreds of matches in the
worst RCJ case). The implementation is O(entries × matches) for the
H2H pass in the absolute worst case (everything tied). No indexes,
no caching, no query optimization beyond `select_related` on team FKs
so Row construction doesn't N+1 on `team.start_number` / `team.seed`.

## 11. Audit log

No audit trail. `compute` is pure: it reads and returns; it does not
mutate `StageEntry`, `Match`, or anything else. Audit events come from
the callers that persist results.
