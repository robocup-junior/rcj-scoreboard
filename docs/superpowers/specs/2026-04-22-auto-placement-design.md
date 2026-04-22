# Auto-placement algorithm — design

Issue: [#26](https://github.com/robocup-junior/rcj-scoreboard/issues/26)
Spec reference: [§9 Schedule auto-placement](./2026-04-15-rcj-scoreboard-design.md)

## 1. Goals

Ship the greedy, constraint-checking match auto-placer sketched in spec §9.
Deterministic. No backtracking. Two entry points:

- **Fill unscheduled** — only touches matches with `scheduled_start IS NULL`. Safe to re-run.
- **Reset & re-place** — clears scheduled-state matches in the stage, then fills.

Return a `placed / unplaced` report the organizer-feedback UI (spec §9.5) can render.

## 2. Non-goals

- UI (buttons, modal, HTMX) — separate issue.
- Backtracking — spec §9.6 explicitly out of v1.
- Per-league duration overrides — #41, Phase 2.
- Day-of batch shift / drag-drop — #42, Phase 2.
- Audit-logging `MatchReferee` assignments — that model is not registered with auditlog; scope is #26-unrelated.

## 3. Module placement and public API

Single flat module: `soccer/scheduling.py`, next to `soccer/standings.py`. The
existing `soccer/services/` package holds per-model service objects; scheduling
is a cross-model algorithm and belongs at the app root.

```python
@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[tuple[Match, str]]

def autoplace_stage(
    stage: Stage,
    *,
    n_referees_per_match: int = 1,
    mode: Literal["fill", "reset"] = "fill",
    actor: User | None = None,
) -> AutoplaceReport
```

- `n_referees_per_match` must be `>= 1` (`ValueError` otherwise).
- `mode="fill"` is the default; "reset" requires an explicit caller choice (UI
  gates behind a confirmation).
- `actor` drives audit attribution via `soccer.fixtures.common.actor_context`.
  `None` is accepted for programmatic callers / tests; admin views pass
  `request.user`.

## 4. Preconditions

1. `stage.league.tournament.schedule_template.autoplace_enabled` must be `True`;
   otherwise raise `ValueError`. The UI hides the button when disabled — this is
   defense-in-depth.
2. `stage.league_app == "soccer"` — out of an abundance of caution; non-soccer
   stages shouldn't reach this call path.

## 5. Algorithm

Greedy in `Match.sequence` order. Each iteration is independent — no
backtracking.

### 5.1 Reset step (mode="reset" only)

Inside the transaction, before the fill loop:

```python
Match.objects.filter(
    stage=stage, status=Match.Status.SCHEDULED
).update(scheduled_start=None, venue=None)

MatchReferee.objects.filter(
    match__stage=stage, match__status=Match.Status.SCHEDULED
).delete()
```

Terminal-status matches (`completed`, `forfeited`, `cancelled`,
`withdrawn_forfeit`) are untouched — their historical slot and ref assignments
are preserved. The `.update()` path is a same-state (scheduled→scheduled)
transition, so it does not fight the state-machine guard in `Match.save()`.

### 5.2 Preload

Once, at run start:

- `eligible_venues`: `tournament.venues.prefetch_related("leagues", "availability")`,
  filtered to those where `venue.leagues` is empty (universal) OR contains
  `stage.league`.
- `venue_occupancy[venue_id] -> list[(start, end)]`: every match in the
  tournament with non-null `scheduled_start` and `venue`, regardless of
  status. Sorted.
- `team_occupancy[team_id] -> list[(start, end)]`: every match in the
  tournament with non-null `scheduled_start` and non-null team FK. Sorted.
- Referee data for the tournament: `active=True` referees with
  `prefetch_related("availability", "league_eligibilities", "conflicts")`.
- `ref_occupancy[ref_id] -> list[(start, end)]` built from existing
  `MatchReferee` rows in the tournament.
- `ref_match_count[ref_id] -> int` — pre-existing match assignments.

### 5.3 Per-match loop

For each `Match` in the stage with `scheduled_start IS NULL` and
`status=SCHEDULED`, ordered by `sequence`:

1. **Skip unresolved placeholders**: if `home_team_id is None` or
   `away_team_id is None`, record `"teams not yet resolved"` and continue.
   Re-runs after placeholder resolution (spec §7.4) pick these up.

2. **Resolve duration**: `effective_duration = match.duration or
   schedule_template.default_match_duration`.

3. **Enumerate candidate `(venue, start)` pairs**:
   For each `venue` in `eligible_venues`, for each `VenueAvailability` window:
   - Combine date + naive start time in `tournament.timezone` → aware
     `window_start`. Same for `window_end`.
   - From `venue_occupancy[venue_id]` restricted to this window, find the
     earliest `start` such that:
     - `start >= window_start`,
     - `start >= previous_end + break_between_matches` for every occupancy
       interval preceding `start`,
     - `start + effective_duration <= window_end`.
   - Round `start` up to the minute.
   - Emit `(start, venue)` if one exists.

4. **Sort candidates** by `(start, venue.pk)` for stable ordering.

5. **Pick first valid slot** — iterate candidates in order, take the first
   where neither team has an overlapping interval in `team_occupancy`. Team
   overlap uses the bare game interval `[start, start+duration]`, not the
   break-padded interval used for venues: spec §9.6 explicitly excludes
   "rest between a team's matches" as a hard constraint. If no candidate
   passes, record `"no valid venue/time slot"` and continue.

6. **Pick referees** (see §6). If fewer than `n_referees_per_match` are
   eligible for this slot, record `"only K eligible referees available"` and
   continue — we do NOT try later slots in search of ref coverage (spec §9.1
   pseudocode: first valid slot, then ref check).

7. **Persist**:
   ```python
   match.scheduled_start = start
   match.venue = venue
   match.save(update_fields=["scheduled_start", "venue"])
   MatchReferee.objects.bulk_create([
       MatchReferee(match=match, referee=r, role=role)
       for r, role in assignments
   ])
   ```
   `Match.save()` auto-expands `update_fields` to include `version` +
   `updated_at` (see `_expand_update_fields` in `soccer/models.py`), so
   optimistic locking is preserved.

8. **Update in-memory state**: push `(start, start+duration)` into
   `venue_occupancy`, `team_occupancy` for both teams, `ref_occupancy` for
   each assigned ref, and increment `ref_match_count`.

### 5.4 Break between matches

Venue occupancy uses `[start, end]` intervals (no break bundled in). When
computing the earliest valid slot on a venue, the constraint
`start >= previous_end + break` applies across consecutive matches within a
single availability window. It does NOT apply across window boundaries — a
venue closed 12:00-13:00 has an implicit gap larger than any break, and
stacking a break on top would double-count.

## 6. Referee selection

For a candidate slot `(match, start, end)`:

1. **Filter** the preloaded referee pool to those that:
   - are `active=True`;
   - have a `RefereeLeagueEligibility` row for `match.stage.league`;
   - have at least one `RefereeAvailability` window with
     `starts_at <= start AND ends_at >= end` (closed intervals, matching
     `MatchReferee.clean` branch 5);
   - do NOT appear in `RefereeTeamConflict` for `home_team` or `away_team`;
   - are not in `ref_occupancy` with an interval overlapping `[start, end]`.

2. **Sort** by `(ref_match_count asc, position nulls_last, last_name,
   first_name, id)` — deterministic.

3. **Assign roles**: the first picked ref gets `MAIN`; the rest get
   `ASSISTANT`. No `RESERVE` (reserves are an operator-curated standby pool,
   not picker output).

4. Return up to `n_referees_per_match` `(referee, role)` pairs.

### 6.1 Why bulk_create is the sanctioned path

`MatchReferee.clean()` enforces seven branches (`soccer/models.py:1444-1561`).
`bulk_create` bypasses both `clean()` and the `m2m_changed` signal — this is
documented as "an operator-owned escape hatch" in the model source. The
eligibility filter above covers branches 3–7. Branches 1 (match scheduled) and
2 (not a bye) are structurally guaranteed: we set `scheduled_start`
immediately before the create, and byes have `status=completed` so they never
enter the loop.

A regression test must run `MatchReferee.full_clean()` on every row the
algorithm writes, to pin the pre-check ↔ `clean()` agreement.

## 7. Locking posture

Matches the `soccer/services/auto_seed.py` precedent (lines 173, 231, 345,
432, 456, 484). Inside `transaction.atomic`:

```python
locked_stage = Stage.objects.select_for_update().get(pk=stage.pk)
list(Match.objects.select_for_update().filter(stage=stage))
```

`Stage FOR UPDATE` serializes auto-place runs against each other and against
other stage mutations. `Match FOR UPDATE` on the target stage serializes our
writes against concurrent match edits on the same stage and prevents stale
`version` writes.

Tournament-wide reads (for `venue_occupancy`, `team_occupancy`,
`ref_occupancy`) are not locked — concurrent auto-places on other stages are
serialized by their own `Stage FOR UPDATE`. A concurrent ad-hoc edit on a
different stage's match could in theory produce a stale occupancy snapshot,
but the resulting conflict is caught by the next re-run. v1-acceptable.

## 8. Audit attribution

The function is wrapped in `actor_context(actor)` (see
`soccer/fixtures/common.py:17`) so `Match` auditlog entries carry the
triggering user. `None` falls through to the existing no-actor code path
used by tests and programmatic callers.

## 9. Collateral fix: `MatchReferee._DEFAULT_EFFECTIVE_DURATION`

`soccer/models.py:1376` hardcodes a 25-minute duration constant, with an
inline TODO ("replace with a resolver that walks match.duration → league
override → template"). The referenced models now exist. This spec replaces
the constant with:

```python
def _effective_duration_for(match: Match) -> datetime.timedelta:
    if match.duration is not None:
        return match.duration
    template = match.stage.league.tournament.schedule_template
    return template.default_match_duration
```

(No league-override lookup in v1 — that's #41.) Removes the drift between
our scheduler's duration and `MatchReferee.clean()`'s duration when a host
customizes `ScheduleTemplate.default_match_duration`. Tests that currently
assume the 25-minute constant still pass because the default template uses
that value.

## 10. Report shape

```python
@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[tuple[Match, str]]
```

Reason strings are the literal phrases enumerated above:
- `"teams not yet resolved"`
- `"no valid venue/time slot"`
- `"only K eligible referees available"` (K substituted)

Callers format reasons for operator display (spec §9.5). Reasons are the
algorithm's externalized failure taxonomy — keeping them as literal strings
lets the UI group / style without parsing structured fields.

## 11. Test plan

File: `soccer/tests/test_scheduling.py`. Factories in
`soccer/tests/factories.py` already cover every dependency
(`VenueAvailabilityFactory`, `MatchFactory`, `RefereeFactory`, etc.).

Per issue #26 AC, plus additions:

1. **Happy path**: 3 matches, 2 venues, 2 refs; all placed; times non-overlapping; refs balanced.
2. **Unplaceable on ref conflict**: sole ref conflicted with a team → match unplaced with ref reason.
3. **Unplaceable on team overlap**: pre-existing tournament-wide match blocks the only candidate window.
4. **Unplaceable on venue availability**: no window long enough → match unplaced.
5. **Reset doesn't touch completed**: completed match keeps venue / start / refs.
6. **Reset doesn't touch forfeited / cancelled / withdrawn_forfeit**: regression on the "preserve any non-scheduled" decision.
7. **Fill-mode idempotence**: two consecutive `mode="fill"` runs produce identical DB state.
8. **Post-fix re-run**: adding ref availability + re-running in fill mode places the previously-unplaced match without disturbing already-placed ones.
9. **Placeholder-resolution progress**: SE stage with placeholder second-round matches — round 1 placed on first run; round 2 skipped with `"teams not yet resolved"`; after resolving placeholders + re-run, round 2 picks up.
10. **Venue league filter — non-empty**: venue with `leagues={A}` skipped for a B match.
11. **Venue league filter — empty is universal**: venue with no leagues usable for any league.
12. **Break respected**: two consecutive matches on one venue separated by at least `break_between_matches`.
13. **`n_referees_per_match=2` assigns MAIN + ASSISTANT**: role labels correct.
14. **Load-balancing tie-break**: two equally-eligible refs → lower `match_count` wins.
15. **`autoplace_enabled=False` raises ValueError** before any DB write.
16. **`bulk_create` integrity**: after a run, every created `MatchReferee` passes `full_clean()` (pins the pre-check ↔ clean() agreement from §6.1).
17. **Bye handling**: byes (status=completed) are silently skipped — no "no valid slot" row for them.
18. **Actor attribution**: with `actor=host_user`, the Match audit entries carry that actor; with `actor=None`, entries land under system.
19. **Cross-stage referee conflict**: a ref busy on another stage at time T is excluded from stage-under-test matches at time T.
20. **DST-adjacent windows** (optional): documented limitation, not a failing test — just a comment explaining that spring-forward could create a nonexistent local time which `zoneinfo` resolves via `fold=0`.

## 12. Known limitations (documented, not fixed)

- `MatchReferee` writes are not audit-logged (that model is not registered).
- Concurrent auto-place on unrelated stages can produce stale tournament-wide
  occupancy snapshots; re-runs reconcile.
- DST transitions inside an availability window can produce surprising
  wall-clock times; `zoneinfo` default resolution applies.
- First-slot-only ref coverage: a match that fails ref eligibility at its
  earliest slot is marked unplaced even if a later slot would have worked
  (explicit §9.6 v1 constraint).
