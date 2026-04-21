# Single Elimination fixture generator — design (issue #23)

Spec refs: main design §7.3 (Single Elimination), §10.5 (placeholder
resolution is the downstream feature — this spec only *produces* the
placeholder strings). Implements issue #23; unblocks #24 and #25.

## 1. Scope

Implement `soccer.fixtures.single_elim.generate_single_elim(stage, *,
actor=None)`, mirroring the `round_robin.py` / `swiss.py` shape:

- Build a standard seeded bracket of size `B = se_bracket_size` for
  `T` active StageEntry rows (`T ≤ B`).
- First-round pairings follow mirror seeding: `(seed i, seed B+1-i)`
  for `i = 1..B/2`.
- When `T < B`, the lowest `B−T` seats are *virtual*; first-round
  pairings that touch a virtual seat are **not** written as Match
  rows (unlike Swiss byes — spec §7.3 is explicit on this). The real
  team is pre-filled into the second-round slot it would have fed.
- Later rounds carry string placeholders on `home_placeholder` /
  `away_placeholder`; actual teams are materialised later by #24's
  resolver.
- Optional bronze match (`Tournament.has_third_place_match=True`)
  generated when both semi-finals are real match rows.

Out of scope (handled elsewhere):

- Resolving placeholder strings into teams (#24).
- Auto-seeding from a previous stage (#25).
- Non-SE placeholder syntax (none in v1).

## 2. Conventions

### 2.1 Round labels inside `Match.code`

Codes follow the convention "mixed named + sized" (brainstorming
decision A): named abbreviations for the finals phase, "remaining
slots" for earlier rounds.

| Bracket size `B` | Round labels (in seq order) |
|------------------|------------------------------|
| 2                | `F`                          |
| 4                | `SF1`, `SF2`, `F`, (`3RD`)   |
| 8                | `QF1..QF4`, `SF1`, `SF2`, `F`, (`3RD`) |
| 16               | `R16:1..R16:8`, `QF1..QF4`, `SF1`, `SF2`, `F`, (`3RD`) |
| 32               | `R32:1..R32:16`, `R16:1..R16:8`, `QF1..QF4`, `SF1`, `SF2`, `F`, (`3RD`) |

Full code format: `{league.abbrev}#{stage.order}:{label}` — e.g.
`LW#2:QF1`, `LW#2:SF2`, `LW#2:F`, `LW#2:3RD`, `LW#2:R16:3`. The
generator sets `match.code` explicitly before `save()`; the existing
`_normalize_code()` (soccer/models.py:702) skips auto-generation when
`code` is already set, so no model change is needed. `is_bye=False`
for every SE row (spec §7.3 distinguishes SE first-round byes from
Swiss byes — they are *missing matches*, not `is_bye=True` rows).

### 2.2 Placeholder string format

- Winner feed: `"Winner of {code}"` — e.g. `"Winner of LW#2:QF1"`.
- Bronze feed: `"Runner-up of {code}"` — e.g. `"Runner-up of LW#2:SF1"`.

Both strings use the full match code so the resolver (#24) can scope
its lookup by tournament + code match, with no need to parse round
labels back out.

### 2.3 Seeding order

Active entries are ordered by `(seed IS NULL, seed ASC, id ASC)` —
same as round-robin. Positions 1..T in that order become bracket
seeds 1..T. Manual seed ties fall back to `id`.

Withdrawn entries are excluded from generation (same as RR).
StageEntry status changes **after** generation are out of scope for
#23; spec §5.1 withdrawal policy is enforced at result-submission
time.

## 3. Algorithm

### 3.1 `_bracket_plan(t, bracket_size, has_bronze, code_prefix)` — pure function

Produces an ordered list of `MatchSpec` tuples. Inputs: team count
`t`, bracket size `B` (validated against
`SUPPORTED_SE_BRACKET_SIZES = {2, 4, 8, 16, 32, 64, 128, 256}`),
bronze flag, and a `code_prefix` string prepended to each label
inside placeholder strings. Inputs are validated at entry by
`_validate_bracket_plan_inputs` — unsupported sizes or out-of-range
`t` raise `ValueError` directly at this layer so non-`generate_single_elim`
callers (tests, previews) can't slip past the guard wall.

Pseudocode:

```
seats[1..B]   # bracket positions
pairings = []
for i in 1..B/2:
    pairings.append((high=i, low=B+1-i))   # R1 pairings

# Round-by-round walk.
bracket = BracketTree(pairings)   # upper half feeds SF1, lower SF2
for node in bracket.pre_order():
    if node.round == 1:
        if both seats virtual:
            # Impossible when T ≥ ceil(B/2); still guarded.
        elif one seat virtual:
            # Don't emit a MatchSpec; the upstream seat advances.
        else:
            emit MatchSpec(round=R1, teams=(seat_high, seat_low),
                           placeholders=("", ""))
    else:
        left_code  = code_of_feeder(node.left)  or None if feeder was a bye
        right_code = code_of_feeder(node.right) or None if feeder was a bye
        home = team_of(node.left.team_if_bye)
        away = team_of(node.right.team_if_bye)
        home_ph = "" if home else f"Winner of {left_code}"
        away_ph = "" if away else f"Winner of {right_code}"
        emit MatchSpec(round=node.round, teams=(home, away),
                       placeholders=(home_ph, away_ph))

if has_bronze and both SFs real:
    emit MatchSpec(round=":3RD",
                   teams=(None, None),
                   placeholders=("Runner-up of {SF1.code}",
                                 "Runner-up of {SF2.code}"))
```

**Sequence numbers.** Matches are assigned `sequence` 1..N in the
order they appear in `_bracket_plan`'s output (R1 earliest → final
→ bronze last). This keeps the existing invariant that `sequence`
reflects play order within a stage.

**Home/away orientation.** Upper seed (lower number) is home.
Standard convention; matches what hosts expect on the printed
bracket.

### 3.2 Virtual-seat propagation

When an R1 pairing `(i, B+1-i)` has `B+1-i > T` (the lower seed is
virtual), the real team (seed `i`) advances:

1. No R1 match row is written for that pairing.
2. The R2 match that would have received "Winner of R1_X" instead
   gets `home_team` / `away_team` = real team directly (one side
   of the R2 match; the other side comes from the paired R1 match).

Worked example — **T=6, B=8** (Convention A — recursive expansion).

Seat walk order (filled from the 6 real teams + 2 virtual): `[1, 8v, 4, 5, 2, 7v, 3, 6]`. Pairing consecutive seats yields four R1 slots in bracket pre-order:

```
R1 slots (bracket pre-order; upper half → SF1, lower → SF2):
  slot 0: 1 vs 8v    → seed 1 propagates; no match row
  slot 1: 4 vs 5     → real, coded LW#2:QF1
  slot 2: 2 vs 7v    → seed 2 propagates; no match row
  slot 3: 3 vs 6     → real, coded LW#2:QF2

R2 (SF):
  SF1 (upper half, from slots 0+1):
    home_team = team(seed 1)
    away_placeholder = "Winner of LW#2:QF1"
  SF2 (lower half, from slots 2+3):
    home_team = team(seed 2)
    away_placeholder = "Winner of LW#2:QF2"

R3 (F):
  home_placeholder = "Winner of LW#2:SF1"
  away_placeholder = "Winner of LW#2:SF2"

Bronze (if has_third_place_match and both SFs are real):
  home_placeholder = "Runner-up of LW#2:SF1"
  away_placeholder = "Runner-up of LW#2:SF2"
```

The "upper seed home" rule orients each R1 pair so the lower-numbered seed is home (e.g. slot 1 is `4 vs 5`, home=4). For SF slots that receive a bye-propagated team, the real team takes the slot's position in the pair (the `home` side in this example, since both byes propagate from the "home" side of their R1 slot).

**Caveat on round-label numbering with skipped matches.** When some
R1 pairings are skipped (virtual seats), the generator renumbers the
*remaining* real R1 matches sequentially (`QF1`, `QF2`, ...) in
**bracket pre-order** (upper half of the bracket first, i.e. the
matches that feed `SF1` before the matches that feed `SF2`; within a
half, lower-seat-index pairings before higher). This keeps codes
dense *and* guarantees that `SF1`'s placeholder always references
lower-numbered QFs than `SF2`'s. The trade-off is that
`LW#2:QF1`'s teams depend on which seats were virtual — expected,
and documented in the test fixtures.

### 3.3 Bronze match visibility rule

- `has_third_place_match=False` → never create.
- `has_third_place_match=True`:
  - `B < 4` → never create (no semis exist).
  - At least one SF is a bye-skipped match → skip bronze (one of
    its feeds would be undefined).
  - Both SFs real → create bronze with Runner-up placeholders.

The `has_third_place_match` flag is a tournament-level toggle; the
SE generator reads it from `stage.league.tournament`.

## 4. Guards and errors

All errors raise `FixtureGenerationError` (subclass of
`django.core.exceptions.ValidationError`, already defined in
`soccer/fixtures/errors.py`).

| Condition | Behaviour |
|-----------|-----------|
| `stage.stage_type != single_elim` | Error — wrong generator. |
| `stage.soccer_config.se_bracket_size is None` | Error — config bypassed clean(). |
| `T = 0` | Error — no participants. |
| `T = 1` | Error — bracket with one team is degenerate. |
| `T > B` | Error — too many teams for bracket; host must widen config. |
| Existing matches on stage | Error — refuse to regenerate (matches RR/Swiss pattern). |

`StageEntry.team` is non-nullable at the model level, so a missing-team guard in the generator would be unreachable and is not implemented. The pure planner also enforces `bracket_size ∈ SUPPORTED_SE_BRACKET_SIZES` and `2 ≤ t ≤ bracket_size` via `_validate_bracket_plan_inputs` as a defence-in-depth layer for non-`generate_single_elim` callers (preview, #25 auto-seed).

## 5. Transaction & locking

Same shape as `generate_round_robin` and `generate_swiss`:

```python
with transaction.atomic(), actor_context(actor):
    locked_stage = (Stage.objects
                    .select_for_update()
                    .select_related("league", "league__tournament")
                    .get(pk=stage.pk))
    ... guards ...
    entries = _active_entries_ordered(locked_stage)   # FOR UPDATE on entries
    specs   = _bracket_plan(t=len(entries), bracket_size=B,
                            has_bronze=has_bronze, code_prefix=...)
    matches = _create_matches(locked_stage, entries, specs,
                              code_prefix=...)
    freeze_active_entries(locked_stage)
return matches
```

`_active_entries_ordered()` calls `.select_for_update()` on the active
StageEntry rows (same pattern Swiss adopted after the round-1 concurrency
finding — prevents a concurrent roster edit from slipping between the
ranking read and the match writes). `select_related("team")` is also
included so `_create_matches` can dereference `entry.team` without a
per-match lazy fetch.

## 6. Module layout

```
soccer/fixtures/single_elim.py
    MatchSpec              NamedTuple: sequence, label, home_seed, away_seed,
                                       home_placeholder, away_placeholder
    _Slot                  NamedTuple: is_virtual, team_seed, feeder_label
                           (construct via _Slot.team / .feeder / .virtual)
    generate_single_elim(stage, *, actor=None) -> list[Match]
    _active_entries_ordered(stage) -> list[StageEntry]    # FOR UPDATE
    _bracket_plan(*, t, bracket_size, has_bronze, code_prefix="")
                                         -> list[MatchSpec]       # pure
    _validate_bracket_plan_inputs(*, t, bracket_size)             # ValueError
    _round_labels(round_size) -> list[str]                        # pure
    _winner_placeholder(slot, code_prefix) -> str                 # pure
    _seat_bracket_order(seats) / _bracket_seed_order(n)           # pure
    _create_matches(stage, entries, specs, *, code_prefix) -> list[Match]
    _assert_stage_type_is_se(stage)
    _assert_se_config(stage)
    _assert_no_existing_matches(stage)
    _assert_team_count_in_range(t, bracket_size)
```

Seeds in `MatchSpec` are 1-based indices into the ordered
`_active_entries_ordered(stage)` result — the caller maps seed → team
just before persisting. Keeping `MatchSpec` seed-only rather than
team-typed keeps `_bracket_plan` a pure, DB-free function.

No changes to `soccer/models.py`, `soccer/fixtures/common.py`, or
existing fixture modules. The `freeze_active_entries` helper is
reused.

## 7. Test plan

Unit tests (pure `_bracket_plan`, no DB):

- `B=2, T=2, bronze=F/T` → one match (`F`), no bronze for B=2.
- `B=4, T=4, bronze=T` → SF1, SF2, F, 3RD (4 rows).
- `B=4, T=3, bronze=T` → SF1 skipped (seat 4 virtual), SF2 real,
  F pre-fills seed 1, bronze **not** created.
- `B=4, T=2, bronze=T` → both SFs skipped, F = seed 1 vs seed 2
  directly, no bronze.
- `B=8, T=8, bronze=T` → 4 QFs, 2 SFs, F, 3RD (8 rows).
- `B=8, T=6, bronze=T` → the worked example in §3.2.
- `B=8, T=5, bronze=T` → three seats virtual; only one real QF
  (seed 4 vs seed 5); both SF slots and F pre-fill from byes.
- `B=16, T=16, bronze=F` → 8 `R16:*`, 4 QF, 2 SF, F (15 rows, no
  bronze).

Integration tests (DB-backed, real `Match.save()` path):

- End-to-end generate for `B=8, T=8` → all codes unique and
  correctly formatted; placeholders resolve to the right feeder
  codes; home/away orientation has upper seed as home.
- Re-generation blocked when matches exist (error text asserted).
- Guard errors: `T=0`, `T=1`, `T>B`, wrong `stage_type`, missing
  `se_bracket_size`.
- Actor attribution: `generate_single_elim(..., actor=user)` stamps
  auditlog entries with the actor.
- `freeze_active_entries` sets `frozen_at` on active entries after
  successful generation.

All tests live in `soccer/tests/test_fixtures_single_elim.py`.

## 8. Follow-ups unblocked

- **#24 Placeholder resolution service** — will consume the
  "Winner of …" / "Runner-up of …" strings this generator writes.
  Scanned by the resolver using `home_placeholder__endswith` or an
  exact prefix-plus-code match. (Design for #24 follows in its own
  spec.)
- **#25 Auto-seed from previous stage** — will call this generator
  after populating StageEntry seeds from the prior stage's
  standings, inside the same transaction.
