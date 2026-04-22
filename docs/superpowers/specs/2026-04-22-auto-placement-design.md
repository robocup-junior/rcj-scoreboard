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
def autoplace_stage(
    stage: Stage,
    *,
    n_referees_per_match: int = 1,
    mode: Literal["fill", "reset"] = "fill",
    actor: User | None = None,
) -> AutoplaceReport
```

See §10 for the full `AutoplaceReport` / `Unplaced` / `UnplacedReason`
types, and §6b for reusable primitives the function composes.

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

**Intentional expansion beyond issue #26 AC.** The acceptance criterion says
"preserves completed matches." We preserve *all* non-scheduled matches because
`Match.save`'s state-machine guard (`soccer/models.py:581-598`) already treats
the four terminal statuses identically: none of them can transition back to
`scheduled` except via the dedicated reopen endpoint (#29). Clearing their
slot would require `.update()` bypass of that guard and would rewrite
operational history for forfeits/cancels that really happened at a specific
venue and time. The expansion is a free consequence of the existing state
machine; the AC wording is shorthand.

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
   `away_team_id is None`, record `UnplacedReason.TEAMS_NOT_RESOLVED` and
   continue. Re-runs after placeholder resolution (spec §7.4) pick these up.

2. **Resolve duration**: `effective_duration = effective_match_duration(match)`
   (the shared primitive defined in §6b; single source of truth for the
   duration chain so #41 league overrides extend in one place).

3. **Find the earliest candidate start in each window.** For each `venue` in
   `eligible_venues`, for each `VenueAvailability` window:
   - Combine `(date, starts_at)` / `(date, ends_at)` in
     `tournament.timezone` → aware `window_start` / `window_end`.
   - Call `earliest_valid_start(...)` defined below. This sweeps forward
     from `window_start`, pushing past any blocker that would overlap
     `[start, start + duration]`, until either a valid start is found or
     the window is exhausted.
   - If the sweep returns a start, emit the candidate `(start, venue)`.
     Otherwise no candidate on this window.

   ```python
   def earliest_valid_start(
       window_start, window_end, duration,
       venue_occupancy_in_window,   # list[(vs, ve)] — times the venue is in use
       team_occupancy_combined,     # list[(ts, te)] — home ∪ away, overlapping window
       break_between_matches,
   ) -> datetime | None:
       """Earliest S in [window_start, window_end - duration] such that:
         - for every (vs, ve): S >= ve + break  OR  S + duration + break <= vs
         - for every (ts, te): S >= te           OR  S + duration      <= ts
       Sweeps forward; advances S to the end of the first conflicting blocker.
       """
       start = window_start
       while start + duration <= window_end:
           conflict_end = None
           for vs, ve in venue_occupancy_in_window:
               if start + duration + break_between_matches <= vs: continue
               if start >= ve + break_between_matches: continue
               cand = ve + break_between_matches
               conflict_end = cand if conflict_end is None else max(conflict_end, cand)
           for ts, te in team_occupancy_combined:
               if start + duration <= ts: continue
               if start >= te: continue
               conflict_end = te if conflict_end is None else max(conflict_end, te)
           if conflict_end is None:
               return round_up_to_minute(start)
           start = conflict_end
       return None
   ```

   The symmetric checks (`S + duration + break <= vs` vs `S >= ve + break`)
   are what guarantee correctness in both directions: the candidate slot
   neither runs into a later blocker nor is chased by an earlier one.

4. **Sort candidates** across all venues by `(start, venue.pk)` for stable,
   deterministic ordering.

5. **Pick the earliest candidate.** Candidates from step 3 already satisfy
   every slot-validity rule (venue window, venue overlap + break, team
   overlap). The first in sorted order wins. If no candidate exists on any
   venue, record `UnplacedReason.NO_VALID_SLOT` and continue.

   **Team-overlap semantics.** The team-blocking interval is the bare game
   window `[start, start+duration]`, not the break-padded venue interval.
   Umbrella spec §9.2(3) says "overlapping that interval" and is ambiguous as
   to which interval it refers to — the bare game window of §9.2(1) or the
   break-padded venue window of §9.2(2). We resolve in favor of the bare
   window because spec §9.6 explicitly excludes "rest between a team's
   matches" as a hard constraint.

6. **Pick referees** (see §6). If fewer than `n_referees_per_match` are
   eligible for this slot, record
   `UnplacedReason.INSUFFICIENT_REFEREES(available=K, required=N)` and
   continue. Per umbrella §9.1 pseudocode, we do NOT try later slots in
   search of better ref coverage — first valid slot wins, ref eligibility is
   the second check. **Known limitation:** a match can be reported as
   "insufficient referees" even if a later slot on the same venue would
   have had refs available. Umbrella §9.6 pins this ("no backtracking,
   match order locks decisions"); hosts resolve by adding ref availability
   at the reported slot and re-running.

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

## 6b. Reusable primitives

Umbrella §9.6 says quick-edit, batch-shift, and conflict-preview UIs (#42,
Phase 2) "use the same server-side scheduling primitives as auto-place." To
avoid reimplementing overlap checks in those callers, the module exposes:

```python
def effective_match_duration(match: Match) -> datetime.timedelta: ...
    # match.duration → ScheduleTemplate.default_match_duration.
    # #41 will extend this to consult LeagueScheduleOverrides — the
    # single point of change.

def check_venue_slot(
    match: Match,
    venue: Venue,
    start: datetime.datetime,
    *,
    availability_windows: Iterable[tuple[datetime, datetime]],
    venue_occupancy: Mapping[int, list[tuple[datetime, datetime]]],
    break_between_matches: datetime.timedelta,
) -> VenueSlotResult: ...
    # Returns ok/reason for a single (venue, start). Enforces every
    # slot-validity rule in umbrella spec §9.2 bullets 1, 2, and 4:
    # (1) the proposed [start, start+duration] fits inside one of
    # availability_windows; (2) no venue_occupancy interval on this venue
    # overlaps [start, start+duration+break_between_matches]; (4) the
    # venue.leagues filter (caller passes a pre-filtered venue here or
    # the primitive rejects when match.league not in venue.leagues and
    # venue.leagues is non-empty — caller's choice which path, to avoid
    # double-checking in the greedy loop). Used by quick-edit inline
    # conflict preview and batch-shift validator (#42).

def check_team_availability(
    match: Match,
    start: datetime.datetime,
    *,
    team_occupancy: Mapping[int, list[tuple[datetime, datetime]]],
) -> TeamSlotResult: ...

def check_referee_eligibility(
    referee: Referee,
    match: Match,
    start: datetime.datetime,
    *,
    ref_occupancy: Mapping[int, list[tuple[datetime, datetime]]],
) -> RefSlotResult: ...
```

Auto-place composes these into the greedy loop. The quick-edit popover and
batch-shift validator in #42 compose them against a candidate `(match, start,
venue)` supplied by the operator. The result types carry structured reason
codes (not strings) so the UI can style / pluralize without parsing.

## 7. Locking posture

Umbrella §10.5 is explicit: auto-place locks "matches of target stage + all
`VenueAvailability` + `RefereeAvailability` in the window." Inside
`transaction.atomic`, in pk-ascending order to avoid deadlocks with
concurrent auto-places on other stages:

```python
locked_stage = Stage.objects.select_for_update().get(pk=stage.pk)

# Match rows we will write. Locks both against concurrent edits AND
# against another auto-place run that might already hold these.
list(
    Match.objects.select_for_update()
    .filter(stage=stage)
    .order_by("pk")
)

# Tournament-wide availability rows consulted during placement. Locking
# them means a second auto-place cannot concurrently place a different
# stage's match into a slot we're about to claim.
tournament = stage.league.tournament
list(
    VenueAvailability.objects.select_for_update()
    .filter(venue__tournament=tournament)
    .order_by("pk")
)
list(
    RefereeAvailability.objects.select_for_update()
    .filter(referee__tournament=tournament)
    .order_by("pk")
)
```

This is heavier than #25's Stage+Match pattern because auto-place reads
tournament-wide state, not just the target stage. The cost is bounded —
availability rows are tens, not thousands.

**Deadlock avoidance.** All `select_for_update` calls use `order_by("pk")`.
Two concurrent auto-place runs on different stages of the same tournament
acquire the same availability rows in the same order, so the second blocks
cleanly instead of deadlocking.

**Scope of protection.** The locks above serialize auto-place runs against
each other and against manual edits on the *target* stage. They do NOT
serialize against manual scheduling edits on *other* stages of the same
tournament — a host using `PATCH /matches/{code}/` to reschedule a match
on stage B while auto-place runs on stage A takes a
`SELECT FOR UPDATE` only on that match row (spec §10.5 bullet 4), not on
availability. This is accepted as a v1 limitation:

- The race is narrow: a manual edit on stage B lands between
  auto-place's preload of `venue_occupancy` / `team_occupancy` and its
  placement writes. Auto-place can then claim a slot that stage B has
  newly occupied on the same venue. `Match.version` optimistic locking
  does *not* catch this — the edit and auto-place write different rows
  (stage B's match vs. stage A's match), so there is no per-row version
  collision. The conflict is a *semantic* double-book, not a row-level
  race.
- The double-book surfaces on the next re-run in fill mode, when the
  updated occupancy map shows the clash. Operator reconciles by
  clearing one of the two `scheduled_start`s and re-running.
- Blocking on every tournament-wide Match row during auto-place would
  freeze the entire event for the duration of the run. v1 prefers the
  narrower lock set, with the limitation documented in §12.

Documented as a known limitation in §12.

## 8. Audit attribution

The function is wrapped in `actor_context(actor)` (see
`soccer/fixtures/common.py:17`) so `Match` auditlog entries carry the
triggering user. `None` falls through to the existing no-actor code path
used by tests and programmatic callers.

## 9. Collateral fix: hoist `effective_match_duration` to a shared primitive

`soccer/models.py:1376` hardcodes `MatchReferee._DEFAULT_EFFECTIVE_DURATION`
to 25 minutes, with an inline TODO ("replace with a resolver that walks
match.duration → league override → template"). The referenced models now
exist. Two callers need the resolver: the new scheduler, and
`MatchReferee.clean()`. Duplicate implementations would drift — see issue #18
post-mortem.

Both call sites use the same primitive defined in §6b:

```python
# soccer/scheduling.py
def effective_match_duration(match: Match) -> datetime.timedelta:
    if match.duration is not None:
        return match.duration
    template = match.stage.league.tournament.schedule_template
    return template.default_match_duration
```

`MatchReferee.clean` branch 5 is updated to call this instead of using
`_DEFAULT_EFFECTIVE_DURATION`. The constant is removed. When #41 adds
`LeagueScheduleOverrides`, the resolver grows one `match.stage.league`
lookup; both call sites benefit automatically.

Tests that assumed the 25-minute constant still pass because the default
`ScheduleTemplate.default_match_duration` is 25 min. A new test covers the
fix: a tournament with `default_match_duration=30 min` drives both the
scheduler's eligibility window and `MatchReferee.clean()`'s availability
check to 30 min.

## 10. Report shape

```python
class UnplacedReason(enum.Enum):
    TEAMS_NOT_RESOLVED = "teams_not_resolved"
    NO_VALID_SLOT = "no_valid_slot"
    INSUFFICIENT_REFEREES = "insufficient_referees"

@dataclass(frozen=True)
class Unplaced:
    match: Match
    reason: UnplacedReason
    detail: dict  # structured per-reason payload; see table below
```

Detail schema per reason:

| `reason` | `detail` keys |
|---|---|
| `TEAMS_NOT_RESOLVED` | `{}` (empty) |
| `NO_VALID_SLOT` | `{}` (empty — the algorithm tried every venue and every window; no finer attribution is meaningful) |
| `INSUFFICIENT_REFEREES` | `{"available": K, "required": N, "attempted_start_iso": "2026-04-22T14:00:00+02:00", "attempted_venue_id": 7}` |

```python
@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[Unplaced]
```

The `attempted_*` fields on `INSUFFICIENT_REFEREES` carry the slot the
algorithm actually evaluated — the one that passed venue + team checks
but had fewer than `required` eligible referees. The match is **not**
persisted at that slot (nothing is written for an unplaced match); the
fields exist so the UI can render "no eligible referees at Field 3,
14:00" without re-running the candidate search. They let §9.5's
operator-modal narrative ("Anna is the only eligible ref and she's busy
14:00–14:25") be reconstructed in the view layer against the reported
`(start, venue)`.

**Why structured over AC's literal "reason_string".** Issue #26 AC says
"list of `(match, reason_string)`." We expose a structured form because:

- `"only K eligible referees available"` is a dynamic template. The UI
  needs K=0 to read "no referees" and K=1 to drop the plural-s. A
  structured `detail` dict lets the template own pluralization.
- Reason *codes* are stable across display-string changes and translation;
  strings are not.
- The `Unplaced.as_string()` convenience method produces the legacy
  string form for log lines and CSV exports that expected it.

## 11. Test plan

File: `soccer/tests/test_scheduling.py`. Factories in
`soccer/tests/factories.py` already cover every dependency
(`VenueAvailabilityFactory`, `MatchFactory`, `RefereeFactory`, etc.).

Per issue #26 AC, plus additions:

1. **Happy path**: 3 matches, 2 venues, 2 refs; all placed; times non-overlapping; refs balanced.
2. **Unplaceable on ref conflict**: sole ref conflicted with a team → match unplaced, `reason=INSUFFICIENT_REFEREES`, `detail={"available": 0, "required": 1, "attempted_start_iso": ..., "attempted_venue_id": ...}`.
3. **Unplaceable on team overlap**: pre-existing tournament-wide match blocks every window on every venue; match unplaced with `NO_VALID_SLOT`.
4. **Team-overlap sweep within a window**: venue's earliest slot coincides with one team's other match, but a later slot in the same window is free; the match is placed at the later slot (regression for codex finding #1).
5. **Unplaceable on venue availability**: no window long enough → `NO_VALID_SLOT`.
6. **Reset doesn't touch completed**: completed match keeps venue / start / refs.
7. **Reset doesn't touch forfeited / cancelled / withdrawn_forfeit**: regression on the "preserve any non-scheduled" decision (AC expansion).
8. **Fill-mode idempotence**: two consecutive `mode="fill"` runs produce identical DB state.
9. **Post-fix re-run**: adding ref availability + re-running in fill mode places the previously-unplaced match without disturbing already-placed ones.
10. **Placeholder-resolution progress**: SE stage with placeholder second-round matches — round 1 placed on first run; round 2 skipped with `TEAMS_NOT_RESOLVED`; after resolving placeholders + re-run, round 2 picks up.
11. **Venue league filter — non-empty**: venue with `leagues={A}` skipped for a B match.
12. **Venue league filter — empty is universal**: venue with no leagues usable for any league.
13. **Break respected**: two consecutive matches on one venue separated by at least `break_between_matches`.
14. **`n_referees_per_match=2` assigns MAIN + ASSISTANT**: role labels correct.
15. **Load-balancing tie-break**: two equally-eligible refs → lower `match_count` wins.
16. **`autoplace_enabled=False` raises ValueError** before any DB write.
17. **`bulk_create` integrity**: after a run, every created `MatchReferee` passes `full_clean()` (pins the pre-check ↔ clean() agreement from §6.1).
18. **Bye handling**: byes (status=completed) are silently skipped — no `NO_VALID_SLOT` row for them.
19. **Actor attribution**: with `actor=host_user`, the Match audit entries carry that actor; with `actor=None`, entries land under system.
20. **Cross-stage referee conflict**: a ref busy on another stage at time T is excluded from stage-under-test matches at time T.
21. **Custom `default_match_duration` drives both scheduler and `MatchReferee.clean`**: tournament with template duration 30 min rejects a 25-min availability window everywhere (regression for the §9 collateral fix).
22. **Reusable primitives**: direct tests for `check_venue_slot`, `check_team_availability`, `check_referee_eligibility` — each returns a structured ok/reason result for supplied inputs; covers #42's future call sites.
23. **Concurrent-run serialization** (optional, if feasible under SQLite): two threads invoking `autoplace_stage` on different stages of the same tournament do not double-book a venue/ref. The availability-row locks in §7 are the defense.

## 12. Known limitations (documented, not fixed)

- `MatchReferee` writes are not audit-logged (that model is not registered).
- DST transitions inside an availability window can produce surprising
  wall-clock times; `zoneinfo` default resolution applies (`fold=0`).
- First-slot-only ref coverage: a match that fails ref eligibility at its
  earliest valid (venue, team) slot is marked unplaced even if a later slot
  would have had refs available. Spec §9.6 pins this as a v1 constraint;
  hosts add ref availability at the reported slot and re-run.
- Cross-stage manual edits during an auto-place run on another stage are
  not serialized by the §7 locks (see "Scope of protection"). The narrow
  race between auto-place's preload and a concurrent manual edit on a
  different stage can produce an overlapping write; the collision surfaces
  on re-run. A tournament-wide lock on every Match would freeze the event
  during placement — rejected for v1.
