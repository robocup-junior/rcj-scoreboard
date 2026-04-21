# Placeholder resolution service — design (issue #24)

Spec refs: main design §7.3 (Single Elimination — placeholder
strings), §10.5 (explicit placeholder resolution replaces post-save
signal). Implements issue #24; unblocks #35 (API PATCH match result).

## 1. Scope

Implement `soccer.fixtures.resolve.resolve_downstream_placeholders(
match, *, actor=None)`, a narrow service that propagates a feeder
match's terminal result to every *scheduled* match in the same
tournament whose `home_placeholder` / `away_placeholder` references
the feeder's code.

- Called **inside** the caller's `transaction.atomic()` block — the
  result-submission endpoint (#35), or any future path that finalises
  a match. Not a `post_save` signal (spec §10.5).
- Idempotent: re-running with the same feeder state returns `0` and
  bumps no `version` counters.
- Narrow: the resolver reads placeholders and writes team slots.
  Cascading invalidation when a reopen makes a downstream match's
  recorded result stale is **not** this service's job — it belongs to
  the reopen endpoint (#29). The resolver fails loud if asked to
  change a slot on a non-scheduled dependent (see §5).

The "re-open a feeder clears dependents" acceptance test works
because after the reopen endpoint (or, in tests, a direct DB reopen)
drops the feeder back to `scheduled`, calling the resolver sees the
feeder has no winner and clears dependents that are **still**
`scheduled`. If a downstream dep already had a recorded result, #29
is responsible for reopening it first.

Out of scope:

- Placeholder syntax for non-SE formats (not in v1).
- The host-facing "reopen match" UX and its cascade policy (#29).
- The API PATCH optimistic-lock transaction (#35).

## 2. Public API

```python
def resolve_downstream_placeholders(match, *, actor=None) -> int:
    """Propagate ``match``'s result to every scheduled dependent in
    the same tournament.

    Inputs:
      match: a Match instance whose status just changed.
      actor: optional User for auditlog attribution on dependent
             writes. Defaults to None (system-initiated).

    Returns: number of dependent rows written. Useful for logging.
    Callers can ignore it; tests should query the DB to verify state.

    Raises:
      FixtureGenerationError when a dependent slot must change but
      the dependent is not in ``scheduled`` status. The caller (the
      reopen endpoint) is responsible for reopening dependents in
      leaf-to-root order before re-invoking the resolver.
    """
```

Module: `soccer/fixtures/resolve.py`. Re-exported from
`soccer/fixtures/__init__.py`.

## 3. Model changes

Minimal. One addition to the validator; no new properties, no new
methods, no new kwargs on existing methods, no migrations.

### 3.1 Reject draws in completed SE matches

Add a check inside `Match._record_completed_errors` (or a sibling
helper called from it) that rejects `home_goals == away_goals` when
`stage.stage_type == STAGE_TYPE_SINGLE_ELIM`:

```python
# In _record_completed_errors, after the paired-points check:
if (
    self._has_stage()
    and self.stage.stage_type == STAGE_TYPE_SINGLE_ELIM
    and self.home_goals is not None
    and self.home_goals == self.away_goals
):
    self._add_error(
        errors,
        "__all__",
        "Single-elim matches must have a winner; a tied score "
        "is not allowed. Record the tiebreak goals or use a "
        "forfeit/withdrawn_forfeit status.",
    )
```

Rationale (from codex counter-review):

- The invariant is "SE feeders must have a winner" — it lives with
  the data, not with the downstream consumer.
- The resolver's original design tried to guard this at `_desired_team`
  but short-circuited on `current_id == want_id`: for a still-unresolved
  dependent slot `(None, None)` matched, so a completed 2–2 feeder
  returned `_UNCHANGED` instead of raising — silent propagation of
  bad data. Pushing it to validation eliminates the bug class.
- This is a stage-type-specific rule; RR and Swiss matches can still
  tie. Keyed on `stage.stage_type`.
- Bulk-update / raw-SQL paths remain operator-owned escape hatches
  (same posture as the rest of `_validation_errors`).

## 4. Algorithm

```
# Module-private grammar constants. Must stay in sync with the
# literals emitted by soccer/fixtures/single_elim.py
# (_winner_placeholder + the bronze-match builder). v1 has no non-SE
# extension of this grammar; if one lands, promote these to a
# shared helper then.
_WINNER_PREFIX   = "Winner of "
_RUNNERUP_PREFIX = "Runner-up of "


resolve_downstream_placeholders(match, *, actor=None) -> int:
  # Atomic-block precondition — raised before any DB work.
  if not transaction.get_connection().in_atomic_block:
      raise RuntimeError(...)

  # Contract-violation guards at the public boundary (see §5).
  if match.is_bye:
      raise FixtureGenerationError("bye feeder")

  tournament_id = match.stage.league.tournament_id
  winner_tok    = f"{_WINNER_PREFIX}{match.code}"
  runnerup_tok  = f"{_RUNNERUP_PREFIX}{match.code}"

  winner, loser = _winner_loser(match)   # may be (None, None)

  # Terminal-with-result feeder that produced (None, None) means
  # bad data slipped past Match validation via a bulk-update path.
  # Fail loud so the submission rolls back.
  if (
      winner is None
      and loser is None
      and match.status in (COMPLETED, FORFEITED, WITHDRAWN_FORFEIT)
  ):
      raise FixtureGenerationError("terminal feeder with no determinable winner")

  with actor_context(actor):
    # Direct dependents, tournament-scoped, locked so concurrent
    # resolutions feeding the same dep (e.g., both semi-finals
    # finalising into F at once) serialise on the row.
    # ``of=("self",)`` scopes the row lock to soccer_match only,
    # so PostgreSQL does not also lock joined stage / league /
    # tournament rows.
    deps = (
        Match.objects
        .select_for_update(of=("self",))
        .filter(stage__league__tournament_id=tournament_id)
        .filter(
            Q(home_placeholder__in=[winner_tok, runnerup_tok])
            | Q(away_placeholder__in=[winner_tok, runnerup_tok])
        )
        .order_by("stage__order", "sequence", "id")
    )

    written = 0
    for dep in deps:
        changed = False

        # Home slot.
        if dep.home_placeholder == winner_tok:
            changed |= _set_if_changed(dep, "home_team", winner)
        elif dep.home_placeholder == runnerup_tok:
            changed |= _set_if_changed(dep, "home_team", loser)

        # Away slot.
        if dep.away_placeholder == winner_tok:
            changed |= _set_if_changed(dep, "away_team", winner)
        elif dep.away_placeholder == runnerup_tok:
            changed |= _set_if_changed(dep, "away_team", loser)

        if not changed:
            continue   # idempotent no-op

        if dep.status != Match.Status.SCHEDULED:
            raise FixtureGenerationError(
                f"Cannot change {dep.code} team slot: dependent is "
                f"{dep.status!r}; reopen it first."
            )

        dep.save()     # runs full validation, bumps version
        written += 1

    logger.info(
        "Placeholder resolution: feeder=%s status=%s deps=%d actor=%s",
        match.code, match.status, written,
        getattr(actor, "username", None),
    )
    return written
```

Pure helpers (module-private):

```python
def _winner_loser(match) -> tuple[Team | None, Team | None]:
    """Return (winner, loser) for a terminal feeder, or (None, None)
    when the feeder does not yet have a winner.

    (None, None) for:
      - scheduled (reopen path: dep teams should be cleared)
      - cancelled (no result)
      - completed with tied goals — which the model-level validator
        in §3.1 already rejects; this branch is a belt-and-suspenders
        guard against bulk-update paths that skip validation.

    Goals-first for ``completed`` matches (match-result policy).
    Points-first for ``forfeited`` / ``withdrawn_forfeit`` (no goals
    are recorded in the traditional sense; the canonical
    ``(points_win, 0)`` / ``(0, points_win)`` pair identifies the
    awarded side).

    ``is_bye=True`` rows are valid feeders only in the degenerate
    case where a later-round SE match feeds from a bye row (which
    the SE generator does not produce — byes pre-fill the real team
    directly into the next round). Returns (home_team, None) in
    that defensive case.
    """
    if match.is_bye:
        return match.home_team, None

    if match.status == Match.Status.COMPLETED:
        if match.home_goals is None or match.away_goals is None:
            return None, None
        if match.home_goals > match.away_goals:
            return match.home_team, match.away_team
        if match.home_goals < match.away_goals:
            return match.away_team, match.home_team
        return None, None   # draw — validator should have blocked it

    if match.status in (
        Match.Status.FORFEITED,
        Match.Status.WITHDRAWN_FORFEIT,
    ):
        if (match.home_points or 0) > (match.away_points or 0):
            return match.home_team, match.away_team
        return match.away_team, match.home_team

    return None, None   # scheduled, cancelled


def _set_if_changed(dep, attr, want):
    """Set ``dep.<attr>`` to ``want`` (a Team or None) if different
    from the current value. Returns True iff a change was made."""
    current_id = getattr(dep, f"{attr}_id")
    want_id = want.id if want is not None else None
    if current_id == want_id:
        return False
    setattr(dep, attr, want)
    return True
```

## 5. Error handling

**Raises ``RuntimeError`` (caller bug):**

- Called outside ``transaction.atomic()``. The service asserts
  ``transaction.get_connection().in_atomic_block`` at entry to
  make SQLite dev match PostgreSQL prod failure mode — without
  the check, ``select_for_update`` is a no-op on SQLite and
  raises ``TransactionManagementError`` only at query-execution
  time on PostgreSQL.

**Raises `FixtureGenerationError` (rolls back the caller's transaction):**

1. A dependent needs a slot change but `dep.status != SCHEDULED`.
   This is the "reopen has cached a stale team but the dep already
   has a recorded result" case. The caller (#29) must reopen the
   dependent before invoking the resolver.
2. Feeder is ``is_bye=True``. The SE generator does not emit
   byes as feeders (spec §7.3: byes pre-fill real teams into the
   next round). A direct call on a bye row is a contract
   violation. Refused at the public resolver boundary.
3. Feeder is in a terminal-with-result status (``completed``,
   ``forfeited``, ``withdrawn_forfeit``) but ``_winner_loser``
   cannot determine a winner (null or tied goals / points).
   This state is blocked by Match validation (§3.1 +
   ``_record_forfeit_shape_errors``) but a bulk-update path
   could land it. Refused at the public resolver boundary so
   the submission rolls back.

**Silently handled:**

1. No dependents match → returns `0`.
2. Dependent slot is already correct (winner/loser already stored or
   None stored when feeder is scheduled/cancelled) → no write.
3. Only one side of a dependent references this feeder → writes just
   that side.
4. Forfeit / withdrawn-forfeit feeder → points-first winner/loser.
5. Cancelled feeder → `(None, None)` → clears scheduled dependents'
   team slots. (If any dep is non-scheduled with a stale team, (1)
   fires.)

## 6. Concurrency

- `select_for_update()` on the dependent rows serialises concurrent
  resolutions touching the same dependent. Two submissions finalising
  both semi-finals simultaneously into `F`: one commits, the other
  re-locks, sees the first's write, and writes only the remaining
  side.
- Runs inside the caller's `transaction.atomic()` block. The service
  does not open its own transaction; the caller's ACID guarantee is
  the atomicity unit.
- On SQLite `select_for_update()` is a documented no-op (same posture
  as the single-elim generator). PostgreSQL is the production target.
- The resolver asserts ``transaction.get_connection().in_atomic_block``
  at entry and raises ``RuntimeError`` when called outside an atomic
  block. Without the check, ``select_for_update`` is silently a no-op
  on SQLite and raises ``TransactionManagementError`` only at query
  execution time on PostgreSQL — a DX divergence that made a missing
  ``transaction.atomic()`` look fine in local dev and explode under
  production load. The assertion is scoped to the resolver (not a
  project-wide utility) because the resolver is the only service
  that cannot open its own atomic block — it must run inside the
  caller's result-submission transaction.

## 7. Placeholder grammar

Two module-private constants in `resolve.py` (`_WINNER_PREFIX`,
`_RUNNERUP_PREFIX`) must match the literals emitted by
`soccer/fixtures/single_elim.py` (`_winner_placeholder` and the
bronze-match builder). A short comment at both sites points at the
other as the invariant.

Not extracted to a shared helper in `fixtures/common.py` in v1: the
grammar is two strings with a combined 5 call sites across 2 files,
it has not changed across the specs that use it, and no non-SE
extension is planned. If/when the grammar gains a third consumer or
a non-SE variant, promote to a shared helper at that point.

## 8. Logging

One `logger.info` line per call:

```
Placeholder resolution: feeder=<match.code> status=<match.status>
  deps=<n> actor=<username>
```

No winner/loser codes — keeps the log uncluttered and avoids forcing
lookups we don't already have in hand.

## 9. Testing

### 9.1 Unit tests on `_winner_loser`

In `soccer/tests/test_fixtures_resolve.py` (module-private helper
tested through a minimal import path, same pattern as
`test_fixtures_single_elim.py` tests `_bracket_plan`):

| Scenario                          | `(winner, loser)` |
| --------------------------------- | ----------------- |
| `scheduled`                       | `(None, None)`    |
| `cancelled`                       | `(None, None)`    |
| `completed`, goals 3–1            | `(home, away)`    |
| `completed`, goals 1–3            | `(away, home)`    |
| `completed`, goals 2–2 (defensive — validator rejects) | `(None, None)` |
| `forfeited`, home awarded         | `(home, away)`    |
| `forfeited`, away awarded         | `(away, home)`    |
| `withdrawn_forfeit`, home present | `(home, away)`    |
| `is_bye=True`                     | `(home, None)`    |

### 9.2 Model-level tests

In `soccer/tests/test_match_models.py`:

- **SE draw rejected.** A `completed` match in an SE stage with
  `home_goals == away_goals` raises `ValidationError` with the SE
  draw message.
- **RR draw allowed.** Same shape in an RR stage saves cleanly.
- **Swiss draw allowed.** Same for Swiss.

### 9.3 Integration tests on `resolve_downstream_placeholders`

In `soccer/tests/test_fixtures_resolve.py`. Every test generates the
SE bracket via the #23 generator so placeholder strings on disk
match the production path.

1. **4-team SE.** Complete SF1 (3–1) → F.home_team is SF1 winner.
   Bronze variant: 3RD.home_team is SF1 loser. Complete SF2 (2–0)
   → F.away_team + 3RD.away_team filled.
2. **8-team SE.** Sequentially complete QF1..QF4; after each, only
   the corresponding SF slot is filled; F and 3RD remain unresolved
   until both SFs finalise.
3. **Third-place match routes loser, not winner.** With
   `has_third_place_match=True`, completing both SFs fills
   3RD.home_team with loser-of-SF1 (not winner) and 3RD.away_team
   with loser-of-SF2. Separate case with `has_third_place_match=
   False`: no 3RD row exists to resolve into, resolver handles
   gracefully.
4. **Idempotency.** Complete SF1, call resolver twice. Second call
   returns `0`; F.version unchanged from first call.
5. **Re-open clears dependents (scheduled deps).** Complete QF1 →
   SF1.home_team set. Use a direct `Match.objects.filter(pk=QF1).
   update(status=scheduled, home_goals=None, away_goals=None,
   home_points=None, away_points=None, reported_by=None,
   reported_at=None)` to simulate #29's reopen (bypassing the
   state-machine guard that blocks this in production). Call the
   resolver on QF1; assert SF1.home_team is now None, SF1.version
   bumped.
6. **Re-open with completed dep raises.** Same setup as (5), but
   complete SF1 before reopening QF1. Reopening QF1 via the update
   trick and calling the resolver raises `FixtureGenerationError`
   mentioning SF1's status — caller (#29) must reopen SF1 first.
7. **Forfeit feeder resolves correctly.** SF1 forfeited (home
   awarded). F.home_team = home team; 3RD.home_team = forfeiting
   away team.
8. **Concurrent resolution.** On PostgreSQL only (skipped on
   SQLite): two threads each finalise a different feeder whose
   winner resolves into the same F (e.g., SF1 and SF2). Final F
   has both teams set; resolver on one side serialises on
   `select_for_update`.

### 9.4 Tests deliberately NOT included

(Note: the earlier decision to skip a non-atomic-caller test was
reversed after codex round 1 surfaced the SQLite/PG DX divergence.
The resolver now asserts ``in_atomic_block`` at entry and is
covered by an integration test — see §6 and §11.)

- **State-machine bypass test.** No such bypass exists in the
  revised design.
- **RR feeder returns 0.** "Filter matched nothing" is database
  mechanics, not service behavior.
- **Cascade reopen tests.** Cascade invalidation lives in #29.

## 10. File structure

- **Create** `soccer/fixtures/resolve.py` — resolver module.
  Exports `resolve_downstream_placeholders`. Module-private
  constants `_WINNER_PREFIX`, `_RUNNERUP_PREFIX`. Module-private
  helpers `_winner_loser`, `_set_if_changed`.
- **Modify** `soccer/fixtures/__init__.py` — re-export
  `resolve_downstream_placeholders`.
- **Modify** `soccer/models.py` — add the SE draw check inside
  `Match._record_completed_errors`.
- **Create** `soccer/tests/test_fixtures_resolve.py` — unit tests
  for helpers (§9.1) and integration tests (§9.3).
- **Modify** `soccer/tests/test_match_models.py` — add SE draw /
  non-SE draw tests (§9.2).

No changes to `soccer/fixtures/common.py` or
`soccer/fixtures/single_elim.py` — the placeholder grammar is a
pair of module-private constants that duplicate the literals in
the generator (see §7).

No migrations.

## 11. Decisions log (brainstorm + counter-review; frozen at merge)

- **Q1** — single dual-purpose function (scheduled deps filled or
  cleared based on feeder state).
- **Q2** — private `_winner_loser(match)` helper in the resolver
  module. Goals for `completed` (matches result policy, avoids
  conflating with host-overridden points); points for forfeit
  variants (canonical there).
- **Q3** — reject SE draws at the model validation layer (§3.1),
  not in the resolver. The resolver retains a defensive `(None,
  None)` fallback for the bulk-path edge case.
- **Q4** — cascade invalidation is **not** part of the resolver;
  belongs to the reopen service (#29). Resolver raises when asked
  to change a non-scheduled dependent.

Codex counter-review notes consumed:

- Cascade reopen scope-creep removed (BLOCKER 1).
- Draw guard moved to validator, closing the
  `current_id == want_id` short-circuit bug (BLOCKER 2).
- `_reopen_for_cascade` and `skip_state_machine` kwarg dropped
  (BLOCKER 3).
- `winner_team` / `loser_team` properties demoted to a private
  helper (IMP 1).
- Points-only winner source replaced with goals-for-completed /
  points-for-forfeit (IMP 2).
- `_UNCHANGED` sentinel replaced with plain `_set_if_changed`
  returning a bool (IMP 3).
- Return type changed from `list[Match]` to `int` (IMP 4).
- `cascaded_this_pass` phantom removed (IMP 5).
- Double-version-bump risk eliminated (IMP 6).
- Non-atomic-caller enforcement added at service level after codex
  round 1 flagged the SQLite/PG DX divergence (IMP 7 from the
  brainstorm was inverted; see §6 and round-1 commits 6269d19 /
  f6a6da3).
- Shared placeholder grammar kept as module-private constants
  (NIT 4 acknowledged but inverted on second review: 2 files with
  5 literals and no grammar extension planned for v1 is simpler
  than a shared helper).
- Logging stripped to feeder/status/count/actor (NIT 5).
