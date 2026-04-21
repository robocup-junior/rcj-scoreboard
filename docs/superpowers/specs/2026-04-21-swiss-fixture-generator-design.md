# Swiss fixture generator (issue #22)

**Issue:** [#22 — Swiss fixture generator](https://github.com/robocup-junior/rcj-scoreboard/issues/22)
**Spec reference:** [§7.2 of the main design doc](2026-04-15-rcj-scoreboard-design.md)

## Goals

- Generate Swiss fixtures one round at a time, driven by current standings.
- Hard invariant: no two teams ever play each other twice across the stage.
  If a round cannot be paired without rematches, surface a clear host-facing
  error — never fall back silently.
- Bye (odd N) awarded before pairing, at most once per team, lowest-ranked
  eligible entry.
- Clean integration with existing primitives: `core.Stage`,
  `soccer.Match`, `soccer.SoccerStageConfig`, `soccer.standings.compute`.

## Non-goals

- Automatic scheduling (venue / time-slot placement) — that is #26.
- Generating all rounds at once. The spec mandates per-round generation so
  pairings reflect up-to-date standings.
- Manual pair override UI. Out of scope per issue #22 ("Out of scope").
- Strict home/away balancing across the whole Swiss run. Pair-index parity
  (matching the RR generator's convention) is the v1 rule; tighter balancing
  is a follow-up if it becomes a practical problem.

## Data model

### New: `core.StageRound`

A first-class row representing "round K of stage S". Lives in `core` because
the concept is league-agnostic (any bracketed/structured stage has rounds);
nothing on the model is soccer-specific.

```python
class StageRound(models.Model):
    stage       = FK(Stage, on_delete=CASCADE, related_name='stage_rounds')
    index       = PositiveIntegerField()       # 1-based within the stage
    created_at  = DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['stage', 'index']
        constraints = [
            UniqueConstraint(fields=['stage', 'index'],
                             name='core_stageround_stage_index_uniq'),
            CheckConstraint(condition=Q(index__gte=1),
                            name='core_stageround_index_positive'),
        ]
```

Auditlog-registered. Hosts see "round K cut at T" in the audit log.

Only Swiss populates `StageRound` in v1. Round-robin and single-elim leave
their matches with `stage_round=NULL`. That is deliberate: RR/SE rounds are
implicit today and there is no consumer that needs the rows yet. Backfilling
them is a future grooming task; the schema supports it without change.

### Extension: `soccer.Match.stage_round`

```python
stage_round = FK('core.StageRound', null=True, blank=True,
                 on_delete=RESTRICT,         # see note
                 related_name='matches')
```

`RESTRICT` (not `PROTECT`, not `CASCADE`, not `SET_NULL`): a direct
`StageRound.delete()` while matches reference it must fail — rounds are
durable audit objects. But a common-ancestor delete (`Stage.delete()`,
and hence `League.delete()` / `Tournament.delete()`) must still succeed:
Django's collector evaluates `RESTRICT` by checking whether the SAME
delete run removes every referring row, and since `Match.stage` and
`StageRound.stage` both `CASCADE` from Stage, the RESTRICT edge is
satisfied. `PROTECT` would block the common-ancestor delete outright
and effectively strand any Swiss round once it had fixtures — the bug
fixed in codex review round 1 (commit `3d9da3e`).

### Match validation

New branch in `Match._record_invariant_errors` (keep it next to the other
per-stage-type invariants):

- Swiss stage ⇒ `stage_round` **required**.
- Non-Swiss stage ⇒ `stage_round` must be **null**.
- If both `stage_round` and `stage` are set: `stage_round.stage_id == self.stage_id`.

Python-only (no DB CheckConstraint) — the rules cross `stage.stage_type`,
which is on a joined table. Matches the existing validation posture of
`SoccerStageConfig.clean()` and the rest of `Match._validation_errors`.

Bulk paths (`QuerySet.update`, raw SQL) can bypass as they already do for
every other `Match` invariant. Documented operator-owned escape hatch.

## Algorithm

`soccer/fixtures/swiss.py`, public entry point:

```python
def generate_swiss_round(stage, *, actor=None) -> StageRound:
    """Generate the next Swiss round for ``stage``. Returns the new StageRound.

    Raises FixtureGenerationError on any guard failure or when the round
    cannot be paired without rematches (hard no-rematch invariant)."""
```

### Flow

All reads and writes run inside a single `transaction.atomic()` started by
`Stage.select_for_update().get(pk=stage.pk)` — serialises concurrent
generators, mirrors `generate_round_robin`.

1. **Lock stage.** `Stage.objects.select_for_update().select_related('league').get(pk=stage.pk)`. `soccer_config` is intentionally omitted from `select_related` under the lock: it is a reverse `OneToOne` that may legally be absent (the guard below checks for that), and on PostgreSQL `SELECT FOR UPDATE` across the nullable outer join that Django emits for absent reverse OneToOnes raises `NotSupportedError`. Fetch `soccer_config` via the reverse accessor after the lock (one extra query, portable locking).
2. **Guards** (each raises `FixtureGenerationError`):
   - `stage.stage_type == 'swiss'`.
   - `stage.soccer_config.swiss_rounds` is set.
   - `next_index = (max existing StageRound.index for this stage, or 0) + 1`;
     require `next_index ≤ swiss_rounds`.
   - Previous round (if any) has **no `SCHEDULED` matches**. Acceptable
     prior-round statuses: `completed`, `forfeited`, `withdrawn_forfeit`,
     `cancelled`.
   - `N = stage.entries.filter(status=ACTIVE).count() ≥ 2`.
3. **Compute standings.** `soccer.standings.compute(stage)` returns a total
   order (falls back to `start_number → seed → id`, so round 1 — when all
   stats are zero — is still deterministic).
4. **Filter to active entries.** Withdrawn entries keep their past matches
   but are excluded from future pairing. The ordered list `active_ranked`
   preserves `standings.compute`'s rank. Fail-closed consistency guard:
   if the ranked team-id set ≠ the active StageEntry team-id set (or
   contains duplicates), raise `FixtureGenerationError` rather than
   silently skip a team.
5. **Bye selection (odd N only).**
   - Walk `active_ranked` from lowest-ranked upward; pick the first team
     with no prior `Match(is_bye=True, home_team=T, stage=stage)` row.
   - If every active team already has a bye → `FixtureGenerationError(
     "Round K: all remaining active teams have already received a bye;
     host must intervene (drop a team, or finish the Swiss stage early).")`.
6. **Compute played-pairs set.**
   ```python
   played = {
       frozenset({m.home_team_id, m.away_team_id})
       for m in stage.matches.filter(
           stage_round__isnull=False,
           home_team__isnull=False,
           away_team__isnull=False,
       ).exclude(status=CANCELLED)
   }
   ```
   The `stage_round__isnull=False` filter is defence in depth:
   `Match._record_stage_round_invariants` rejects Swiss-stage rows
   without a `stage_round` on every `save()`, but bulk paths
   (`QuerySet.update`, raw SQL) can bypass; contaminated rows must
   not poison the pair set.
   Cancelled matches do not count (host intent: this fixture is nullified);
   scheduled / completed / forfeited / withdrawn_forfeit do count.
   `is_bye=True` rows have `away_team=NULL` so they are naturally excluded
   from the pair set.
7. **Pair remaining via DFS** (see below). On dead end:
   `FixtureGenerationError("Swiss round K cannot be paired without
   rematches. Options: finish the stage early, add teams, or reduce
   swiss_rounds.")`.
8. **Persist**, in this order:
   - `round = StageRound.objects.create(stage=stage, index=next_index)`.
   - `next_seq = (max Match.sequence in stage) + 1`. Matches persist via
     `Match.save()` (not `bulk_create`) so `_apply_auto_fills`,
     `_normalize_code`, `_validation_errors` fire — particularly
     important for bye rows (10:0 / points_win auto-fill) and for the
     new stage_round invariant.
   - If a bye was selected: create `Match(stage_round=round,
     stage=stage, is_bye=True, home_team=bye_team, away_team=None,
     sequence=next_seq, status=SCHEDULED)`. `Match.save()` flips status to
     COMPLETED and fills 10:0 / points_win. `next_seq` advances.
   - For each `(A, B)` from the pairing, in rank order: create
     `Match(stage_round=round, stage=stage, home_team=A, away_team=B,
     sequence=next_seq, status=SCHEDULED, group=None)` with home/away
     orientation decided by pair index parity (see below).
   - `freeze_active_entries(stage)` — idempotent (`frozen_at IS NULL`
     guard in the helper); keeps the RR convention.
9. Return the `StageRound` row.

### DFS pairing

```python
def _dfs_pair(teams_by_rank, played_pairs):
    if not teams_by_rank:
        return []
    top, *rest = teams_by_rank
    for i, candidate in enumerate(rest):
        if frozenset({top.pk, candidate.pk}) in played_pairs:
            continue
        tail = rest[:i] + rest[i+1:]
        sub = _dfs_pair(tail, played_pairs)
        if sub is not None:
            return [(top, candidate), *sub]
    return None
```

The DFS call count is bounded by `_DFS_PAIR_CALL_LIMIT = 100_000`
(orders-of-magnitude headroom for realistic tournaments, N ≤ 128).
Exceeding the budget raises `_DfsBudgetExceeded`, which the caller
translates into a host-facing `FixtureGenerationError("pairing search
exceeded its iteration budget…")`. Production safety net against
pathological hand-mutated played-pairs states that would otherwise
drive the backtracker into exponential blowup.

`teams_by_rank` is the `active_ranked` list minus the bye recipient, in the
total-order rank from `standings.compute`. The algorithm explores candidates
nearest-rank-first and returns the first complete solution — which, because
the search order is fully determined by standings + the played-pairs set,
is a deterministic function of (stage state, standings).

Complexity is worst-case exponential in N but in practice bounded: Swiss
rounds have N/2 pairs and a sparse played-set, so the first branch usually
succeeds. For v1 we accept the theoretical exponent and document the
bound; real tournaments are N ≤ 64 and R ≤ 12, well inside practical limits.

### Home/away orientation

Within one generated round, the pair at DFS-return index `i` places `(A, B)`
home/away if `i % 2 == 0`, else `(B, A)`. This matches the RR generator's
pair-index parity rule and alternates orientation between consecutive pairs
in the round. **No cross-round home/away balancing is enforced in v1**: a
team that stays at rank 0 over many rounds will always play home in pair 0,
and the skew can accumulate. Accepted v1 limitation; a follow-up issue can
add a per-team home/away counter into the decision if practical skew shows
up (spec §7.2 parks strict balancing).

## Errors

All failures raise `FixtureGenerationError` (subclass of
`ValidationError`, shared with RR) and roll back the transaction — no
partial `StageRound` or `Match` rows survive a failed call.

**Message shape (not exact strings).** Callers must catch
`FixtureGenerationError` (or its parent `ValidationError`), not match
on full-message equality. Two families:

- **Pre-round guards** (stage-type / missing config / swiss_rounds /
  at-max / N<2): prefixed with `"Stage {name!r}: ..."`.
- **In-round errors** (bye-exhausted / DFS budget / no rematch-free
  pairing / previous-round-incomplete): prefixed with
  `"Swiss round {K} for stage {name!r}: ..."` (or the analogous
  variant for the previous-round-incomplete case, which names both
  the incoming round K and the unfinished round K-1).

For the exact text see the ``FixtureGenerationError`` raises in
``soccer/fixtures/swiss.py`` — the source is authoritative. Existing
tests pin stable substrings (``"already received a bye"``,
``"cannot be paired without rematches"``, ``"configured maximum"``,
``"unplayed match"``, ``"at least 2"``, ``"not a Swiss"``, ``"no
SoccerStageConfig"``, ``"no swiss_rounds"``, ``"iteration budget"``)
rather than full messages, so wording tweaks don't cascade.

## Public surface

`soccer/fixtures/__init__.py`:

```python
from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.round_robin import generate_round_robin
from soccer.fixtures.swiss import generate_swiss_round

__all__ = [
    "FixtureGenerationError",
    "generate_round_robin",
    "generate_swiss_round",
]
```

`StageRound` itself lives in `core.models` and is imported from there by any
consumer that needs the type (views, admin, tests). The fixtures package does
not re-export it — cross-app re-exports obscure the real dependency direction.

## Migrations

Two migrations, one per app, in the standard cross-app order:

1. `core/migrations/00NN_stageround.py` — creates `StageRound` table + unique
   constraint + positive-index check constraint. Auditlog registration is
   declared at the bottom of `core/models.py` next to the existing
   `auditlog.register(Tournament)` / `League` / `Stage` / `Team` / `StageEntry`
   calls (matches the project's established pattern).
2. `soccer/migrations/00NN_match_stage_round.py` — adds `Match.stage_round`
   FK column (nullable, RESTRICT). Dependency on the `core` migration above.

No data migration. Existing Match rows (all RR today) keep `stage_round=NULL`.

## Testing

New file `soccer/tests/test_swiss_fixtures.py`. Mirrors
`test_round_robin_fixtures.py` in structure.

### Guard tests

- Refuses non-Swiss stage.
- Refuses missing `SoccerStageConfig`.
- Refuses `swiss_rounds=None` after a raw `.update()` stomped the config
  (defensive layer, same as RR's equivalent test).
- Refuses when previous round has a `SCHEDULED` match.
- Refuses when `StageRound.index` would exceed `swiss_rounds`.
- Refuses when `N < 2`.

### Round 1 tests

- Even N (4, 6): exactly `N/2` matches, no bye.
- Odd N (3, 5): exactly `(N-1)/2` regular matches + 1 bye row; bye goes to
  the lowest-ranked entry per fallback order (highest start_number / seed).
- Determinism: running the same setup twice yields the same (home, away)
  pairs in the same sequence.

### Round K > 1 tests

- Bye rotates to the lowest-ranked entry **without** a prior bye.
- Pairings never repeat a prior match.
- With a synthetic standings state (set match results), verify the top
  remaining team pairs with #2 unless (top, #2) has played, then (top, #3),
  etc. — matching the DFS nearest-rank-first rule.

### Hard no-rematch property tests

For `N ∈ {2, 3, 4, 5, 6}`:

- Run a full-length Swiss (`swiss_rounds = max_rounds_for(N)`) by generating
  each round, autofilling random-but-seeded results, generating the next.
- Assert: no pair of teams appears in two matches (excluding `is_bye=True`).
- Assert: each team receives at most one bye.

### Failure-path tests

- Construct a state where round K must rematch. Call generator, assert
  `FixtureGenerationError` with the "cannot be paired without rematches"
  message. Assert **no `StageRound` and no Match rows were created**
  (transaction rollback).
- Bye-all-used: odd N where every active team has a recorded bye.
  Assert clear error, no partial state.

### Withdrawal mid-Swiss

- Withdraw a team between rounds 1 and 2 (parity flips from odd N=5 to
  even N=4). Assert round 2 pairs the remaining active teams, no bye
  row is generated, and the withdrawn team appears on neither side of
  any round-2 match. This exercises both the parity flip and the
  active-entry filter in a single scenario.

### StageRound model tests

- `UniqueConstraint(stage, index)` fires on duplicate insert.
- FK `on_delete=RESTRICT` blocks direct StageRound delete while matches reference
  it; cancelling / deleting the matches first allows the delete.
- Auditlog captures creation.

### Match validation tests

In `soccer/tests/test_match_models.py`:

- Swiss-stage Match with `stage_round=None` fails clean/save.
- Non-Swiss-stage Match with `stage_round=<round>` fails clean/save.
- Match with `stage_round.stage != self.stage` fails clean/save.

### Auditlog / actor attribution

Same pattern as RR: generate with a real user as `actor=`, assert a
`LogEntry` exists for the `StageRound` creation attributed to that user.

## Open points parked for follow-ups

- Strict home/away balancing across the Swiss run (not v1).
- Backfilling `stage_round` on RR/SE matches (not v1).
- Admin/view integration (round-by-round UI) — covered by #28/#30, out of
  scope here. This issue delivers the programmatic generator + model;
  tests pin behaviour at the service layer.
