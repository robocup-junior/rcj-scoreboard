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

3. **Enumerate candidate slots** — a candidate is a `(venue, start)` pair that
   satisfies **both** venue and team constraints. For each `venue` in
   `eligible_venues`, for each `VenueAvailability` window:
   - Combine date + naive start time in `tournament.timezone` → aware
     `window_start`. Same for `window_end`.
   - Walk the window by stepping past each blocking interval in turn. A
     "blocking interval" is either (a) a `venue_occupancy` interval in this
     window, extended by `break_between_matches`, or (b) a `team_occupancy`
     interval for either team (bare — no break).
   - The earliest candidate start in this window is
     `max(window_start, all-preceding-blocker-ends)`, rounded up to the next
     whole minute. If `start + effective_duration <= window_end`, emit
     `(start, venue)`.
   - If that candidate fails only because of the team blocker (not the venue
     blocker), advance `start` to the team-blocker's end and retry — keep
     stepping until either a valid start is found or the window is exhausted.
     This ensures a match is not falsely unplaced when a venue has capacity
     but its earliest slot happens to coincide with a team's other game.

4. **Sort candidates** by `(start, venue.pk)` for stable, deterministic
   ordering across venues.

5. **Pick first valid slot.** Candidates already passed both venue and team
   checks in step 3 (team-overlap is part of the sweep, not a separate reject
   step). The first in sorted order wins. If no candidate exists across any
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
    venue_occupancy: Mapping[int, list[tuple[datetime, datetime]]],
    break_between_matches: datetime.timedelta,
) -> VenueSlotResult: ...
    # Returns ok/reason for a single (venue, start) — used by quick-edit
    # inline conflict preview.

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
    # Structured payload for reasons that need one. Currently only
    # INSUFFICIENT_REFEREES uses this: {"available": K, "required": N}.
    # TEAMS_NOT_RESOLVED and NO_VALID_SLOT carry an empty dict.
    detail: dict[str, int]

@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[Unplaced]
```

Issue #26 AC says the report returns `unplaced` as a "list of `(match,
reason_string)`." We expose a structured form because:

- `"only K eligible referees available"` is a dynamic string that the UI would
  have to re-parse to render (e.g. "N needed, K available" vs. K=0 "no
  referees" phrasing). A structured detail dict lets the template own
  pluralization and phrasing.
- Reason *codes* are stable across translation / display changes; reason
  strings are not.
- A `reason_string_for_admin(unplaced)` helper produces the legacy string
  form for log-line and CSV-export callers that expected a string.

Issue §9.5 shows the operator modal format:
> `LW#2:11` — no eligible referees (Anna is the only eligible ref and she's
> busy 14:00–14:25)
This is a rendering concern, built from the structured form in the view
layer. The algorithm is not responsible for the per-referee narration
(that's #42's conflict-preview panel); the algorithm reports "K of N refs
available at slot S" and the UI looks up who was busy.

## 11. Test plan

File: `soccer/tests/test_scheduling.py`. Factories in
`soccer/tests/factories.py` already cover every dependency
(`VenueAvailabilityFactory`, `MatchFactory`, `RefereeFactory`, etc.).

Per issue #26 AC, plus additions:

1. **Happy path**: 3 matches, 2 venues, 2 refs; all placed; times non-overlapping; refs balanced.
2. **Unplaceable on ref conflict**: sole ref conflicted with a team → match unplaced, `reason=INSUFFICIENT_REFEREES`, `detail={"available": 0, "required": 1}`.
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
