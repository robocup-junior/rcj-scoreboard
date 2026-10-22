# Round Robin fixture generator

_Spec for GitHub issue [#20](../../../issues/20). First of three fixture
generators (#22 Swiss, #23 Single Elim are separate specs)._

_Parent spec: [§7.1 Round Robin](2026-04-15-rcj-scoreboard-design.md)._

## 1. Goal

Implement a pure-Python Berger-tables round-robin generator that turns a
configured `Stage` into a set of `Match` rows, correctly handling
multi-group layouts, odd team counts (phantom-bye padding), double
round-robin (`rr_legs=2`), and the degenerate group sizes 1 and 2.

On first run, `StageEntry.frozen_at` is set for every active entry in
the stage so later roster edits require an explicit unfreeze (tracked
separately; out of scope here).

## 2. Non-goals

- Swiss generator (#22), Single Elim (#23).
- Auto-placement / scheduling (#26).
- Auto-seed from a source stage (#25).
- Re-run / regenerate / unfreeze flows.
- Admin UI or host-facing banner for group-size-1 (a later UI issue).
- Bulk performance. Round-robin tournaments are small (tens of matches
  per stage); the generator stays on the validating `.save()` path.

## 3. Module layout

```
soccer/fixtures/
├── __init__.py         # re-exports generate_round_robin, FixtureGenerationError
├── errors.py           # FixtureGenerationError (shared with future Swiss/SE)
├── common.py           # actor_context, freeze_active_entries, group_sort_key
│                       # — shared with future Swiss (#22) and SE (#23)
└── round_robin.py      # Berger algorithm + public entry point
```

`__init__.py` is deliberately thin — two re-exports — so that
`from soccer.fixtures import generate_round_robin` is the canonical
call site, and Swiss (#22) and SE (#23) slot in as sibling modules
without churning imports.

## 4. Public API

```python
# soccer/fixtures/round_robin.py

def generate_round_robin(
    stage: Stage,
    *,
    actor: User | None = None,
) -> list[Match]:
    """Generate all round-robin matches for ``stage``.

    Reads active StageEntry rows grouped by ``StageEntry.group``,
    produces ``Match`` rows via Berger tables, and sets
    ``StageEntry.frozen_at`` on all active entries.

    Returns the freshly created Match instances in ``sequence`` order.
    An empty list is returned for stages where every group has size 1
    (no matches possible, no error).

    The ``actor`` argument is plumbed through for audit-log context;
    the auditlog receivers pick it up from
    ``auditlog.context.set_actor``.
    """
```

`actor` is threaded through `auditlog.context.set_actor(actor)` when
non-null so the created `Match` rows are attributed in the audit log
the same way admin-form saves are. When `actor=None` the generator
runs outside any actor context (programmatic / test path).

### Errors

```python
# soccer/fixtures/errors.py

class FixtureGenerationError(ValidationError):
    """Raised when fixture generation cannot proceed."""
```

Subclass of `django.core.exceptions.ValidationError` for consistency
with existing `clean()`-driven errors in the codebase (admin forms,
DRF serializers, `_validate` on `Match`).

Failure modes (all surface as `FixtureGenerationError`):

| Condition | Message |
|-----------|---------|
| `stage.stage_type != ROUND_ROBIN` | `"Stage <name> is not a round-robin stage (stage_type=<x>)."` |
| Missing `SoccerStageConfig` | `"Stage <name> has no SoccerStageConfig."` |
| `rr_legs` unset on config | `"SoccerStageConfig for stage <name> has no rr_legs value."` |
| Stage already has any `Match` | `"Stage <name> already has <N> match(es); refusing to re-generate."` |
| Any group has 0 active entries | `"Stage <name> group <g> has no active StageEntry."` |

The "already has matches" guard is the only reason `generate_round_robin`
refuses a well-configured stage. Re-run semantics live in a later issue.

## 5. Input ordering

Active entries are fetched with a deterministic order so the Berger
output is reproducible:

```python
stage.entries.filter(status=StageEntry.Status.ACTIVE).order_by(
    Case(When(seed__isnull=True, then=1), default=0),
    "seed",
    "id",
)
```

`(seed IS NULL, seed, id)` respects manual seeding when set, falls
back to insertion order for unseeded entries, and breaks ties by
`id`. Matches `StageEntry.Meta.ordering` semantics without relying on
it (explicit ordering at the query site is safer against future
changes).

Entries are then partitioned by `group` (using `None` as a distinct
key — a stage with no groups is one implicit group of key `None`).

## 6. Berger algorithm

### Even `n`

Classic rotation. Seat 0 is fixed; seats 1…n-1 rotate one position
clockwise each round.

```
n = 4, seats = [A, B, C, D]
Round 0: A-D, B-C
Round 1 (rotate seats 1..): seats = [A, C, D, B] → A-B, C-D
Round 2: seats = [A, D, B, C] → A-C, D-B
```

Total: `n-1` rounds × `n/2` matches per round.

Implementation detail: keep a list `rotating = seats[1:]` and rotate
with `rotating = [rotating[-1]] + rotating[:-1]` per round. The full
seat layout each round is `[seats[0], *rotating]`.

### Odd `n` (phantom bye)

Pad `seats` with a single `PHANTOM` sentinel to make `n` even, placing
it in the fixed seat 0 and moving the top seed to the end of the
rotating seats (a swap, so round 0 pairs exactly as with the phantom
appended). Run the same rotation, so the bye rotates through every
team. Whenever a pairing contains `PHANTOM`,
skip it — the opposing real team sits that round out. **No `Match`
row is created.** This is *not* `is_bye=True` (reserved for Swiss).

Net effect: `n` rounds × `(n-1)/2` real matches per round for odd `n`.

### Home / away alternation

Use the standard Berger rule so each team plays roughly half its
matches at home:

- Inner pairs (`i > 0`) orient by **pair-index parity (`i % 2`)** —
  NOT the textbook `(round_index + i) % 2`, which regresses to a
  5-home/0-away skew at n=6 because `round_index` and `i` are
  correlated through the rotation cycle. The fixed-seat pair
  (`i == 0`) alternates by round parity so seat 0 doesn't accumulate
  every home slot.

The exact flip rule will be pinned by a unit test counting home
appearances per team (`abs(home_count - away_count) ≤ 1` for every
team in a single round-robin).

**Odd `n`.** Each team plays `n - 1` matches (even), and with the
phantom in seat 0 the fixed-seat pair is always the bye, so only the
`i % 2` rule applies: within each leg every team strictly alternates
home/away across its matches (the bye round included), giving exactly
`|H - A| = 0`. Tests pin this for `n ∈ {3, 5, 7, 9, 11}` (issue #46;
the phantom used to sit at the end of the rotation, which allowed
`|H - A| = 2`). With `rr_legs=2` the mirror leg swaps an even-length
alternating run, so every team repeats a side once at the leg
boundary; that single repeat is expected.

### `rr_legs=2` (mirror)

Generate the `n-1` rounds once as the "first leg," then append
`n-1` mirror rounds in the same order with home/away swapped. Each
mirror match gets its own `sequence` and therefore its own `code`
(the `Match._generate_code()` output is unique per sequence).

## 7. Sequence assignment (round-first, multi-group)

A single stage-wide counter. For round index `r ∈ [0, R_max)` where
`R_max = max over groups of ((n_g - 1 if n_g even else n_g) * rr_legs)`,
iterate groups in ascending numeric order (`None` sorts first), and
within each group emit that group's round-`r` matches (if the group
has reached round `r`) in seat-pair order.

Result: a stage with two groups — group 1 (n=4, 3 rounds) and group 2
(n=6, 5 rounds), `rr_legs=1` — produces:

```
seq=1..2   group 1 round 0 (2 matches)
seq=3..5   group 2 round 0 (3 matches)
seq=6..7   group 1 round 1
seq=8..10  group 2 round 1
seq=11..12 group 1 round 2
seq=13..15 group 2 round 2
seq=16..18 group 2 round 3  (group 1 exhausted)
seq=19..21 group 2 round 4
```

This interleaving is what #26 auto-placement will consume: scheduling
wants all groups' round `k` before any group's round `k+1`.

## 8. Match row shape

For each real pairing:

```python
Match(
    stage=stage,
    group=entry_home.group,       # may be None
    sequence=<global counter>,
    home_team=entry_home.team,
    away_team=entry_away.team,
    status=Match.Status.SCHEDULED,
    is_bye=False,
)
```

Then `.save()` — not `bulk_create`. Rationale:

- `Match._generate_code()` runs in `save()`; `bulk_create` bypasses
  it and leaves `code=""`.
- `Match._validate()` runs in `save()`; bypassing it risks shipping
  broken rows that only fail later at standings compute.
- Round-robin stages are small (e.g. 16 teams × `rr_legs=2` = 240
  matches worst case for RCJ). The per-row cost is negligible.

Wrapped in a single `transaction.atomic()` block so a mid-generation
validation error rolls back all already-created matches.

## 9. Freezing active entries

After all matches are created, in the same transaction:

```python
stage.entries.filter(
    status=StageEntry.Status.ACTIVE,
    frozen_at__isnull=True,
).update(frozen_at=timezone.now())
```

Filtering on `frozen_at__isnull=True` means re-running `generate_round_robin`
against a stage that *already* has a `frozen_at` on some entries (an
impossible state today but a plausible future one under #25 auto-seed)
won't stomp older timestamps. Withdrawn / advanced / eliminated
entries are left alone — `frozen_at` tracks when *fixture-bearing*
participation was locked in.

## 10. Group-size-1 warning

When a group has exactly one active entry, the generator emits:

```python
logger.warning(
    "Stage %s group %s has only 1 active entry; no matches generated.",
    stage, group,
)
```

and produces no matches for that group. This matches spec §7.1 ("logged
as a warning … host UI shows a yellow-banner warning"). The UI banner
is a separate issue; the log line is the contract this issue delivers.

## 11. Testing

All tests land in `soccer/tests/test_round_robin_fixtures.py`.

Coverage:

1. **Even n (n=4)** — 3 rounds, 2 matches/round, every pair appears
   exactly once, home/away balance within ±1 per team.
2. **Odd n (n=5, phantom)** — 5 rounds, 2 matches/round (10 total),
   each team sits exactly one round, no `is_bye=True` rows.
3. **n=1** — zero matches, warning logged, stage still frozen.
4. **n=2, rr_legs=1** — one match.
5. **n=2, rr_legs=2** — two matches, home/away swapped, distinct codes.
6. **rr_legs=2 mirror (n=4)** — 12 matches total; every first-leg
   match has a corresponding mirror with swapped home/away.
7. **Multi-group sequence interleaving** — stage with groups {1: n=4,
   2: n=6}, `rr_legs=1`, assert the interleaving table from §7.
8. **frozen_at** — active entries get timestamped; withdrawn/advanced
   entries stay at their prior `frozen_at` value.
9. **Refuses existing matches** — pre-create one `Match`, expect
   `FixtureGenerationError`.
10. **Refuses empty group** — stage with one group that has 0 active
    entries (only withdrawn), expect error.
11. **Refuses non-RR stage / missing config / unset rr_legs.**
12. **Entry ordering respects seed** — entries with seeds 1, 2, 3 vs
    ids in reverse insertion order produce the seed-1-vs-seed-4-style
    pairings in round 0.
13. **Atomicity** — inject a mocked `Match.save` that raises on the
    Kth save; assert zero `Match` rows exist and no `frozen_at` was
    set.

Where practical, tests assert on **structural invariants** ("every
pair plays exactly once"; "each team's home count is within ±1 of
its away count") rather than fixed sequence→pairing tables. The
rotation rule is deterministic but the exact seat→team mapping isn't
what the spec promises.

## 12. Dependencies & ordering

Depends on (all closed):

- #7 `StageEntry` (SSOT reading).
- #14 StageEntry management (provides active entries in tests).
- #15 `SoccerStageConfig` (reads `rr_legs`).
- #16 `Match` + `is_bye` + code generator.

Blocks:

- #25 auto-seed from previous stage (reuses `generate_round_robin`
  after seeding the target stage's `StageEntry` rows).

## 13. Self-review checklist

- **Placeholder scan:** none — every section has concrete behaviour.
- **Internal consistency:** §6 (Berger) feeds §7 (sequencing) feeds
  §8 (row shape); error modes in §4 cover every guard named in §9 and
  §10.
- **Scope check:** single implementation plan, no decomposition
  needed. UI banner, re-run, auto-seed, and scheduling are all
  explicitly punted to named downstream issues.
- **Ambiguity:** "home/away balance" is pinned to the specific Berger
  rule and to a test (§11 item 1) that asserts `|home - away| ≤ 1`.
  "Round-first sequencing" is pinned by the worked example in §7.
