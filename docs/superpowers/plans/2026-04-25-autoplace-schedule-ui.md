# Auto-place schedule UI implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the host-facing UI for `soccer.scheduling.autoplace_stage` (issue #55), including a real dry-run preview on the confirm page, a session-stashed report after running, an entry-list CTA, and a working link from the #53 fixture-generation flash.

**Architecture:** Extract a `predict_autoplace(stage)` dry-run from `autoplace_stage` (sharing one private `_run` core), then add `core/autoplace_views.py` with two views (`StageAutoplaceView` for confirm + POST, `StageAutoplaceReportView` for the popped session report). Two new templates under `templates/stage/`. CTA on `templates/stage_entry/list.html`; flash link from `core/fixture_generation_views.py`.

**Tech Stack:** Django 6.x, pytest-django, factory-boy, vanilla server-rendered HTML (existing project conventions).

**Spec:** `docs/superpowers/specs/2026-04-25-autoplace-schedule-ui-design.md`.

---

## File structure

**Modify:**
- `soccer/scheduling.py` — extract `_run`, add `predict_autoplace`, add `PlannedPlacement`, extend `AutoplaceReport.placed`.
- `core/tournament_urls.py` — two new `path(...)` entries.
- `core/stage_entry_views.py` — add `has_matches` to `StageEntryListView` context.
- `templates/stage_entry/list.html` — add the "Auto-place schedule" CTA.
- `core/fixture_generation_views.py` — replace the `(coming soon)` flash with a `mark_safe` link.
- `core/tests/test_fixture_generation_views.py` — update the flash assertion.
- `soccer/tests/test_scheduling.py` — new tests for `predict_autoplace`.

**Create:**
- `core/autoplace_views.py` — two views + plan / report dataclasses + reason-label dict.
- `templates/stage/autoplace_confirm.html` — confirm page.
- `templates/stage/autoplace_report.html` — popped session report.
- `core/tests/test_autoplace_views.py` — view tests.

---

## Phase A — Dry-run extraction in `soccer/scheduling.py`

Three small, sequential changes. After Phase A all existing scheduling tests pass; nothing user-visible has changed yet.

### Task 1: Extend `AutoplaceReport` with `placed` field + `PlannedPlacement` dataclass

**Files:**
- Modify: `soccer/scheduling.py:97-110` (Unplaced + AutoplaceReport area)
- Modify: `soccer/scheduling.py:50-62` (`__all__`)
- Test: `soccer/tests/test_scheduling.py` (extend `TestReportTypes` class)

- [ ] **Step 1: Write the failing test**

Add to `soccer/tests/test_scheduling.py` inside the existing `TestReportTypes` class (around line 115):

```python
def test_autoplace_report_placed_defaults_to_empty_list(self):
    from soccer.scheduling import AutoplaceReport

    report = AutoplaceReport(placed_count=0, unplaced=[])
    assert report.placed == []

def test_planned_placement_has_required_fields(self):
    """PlannedPlacement is a frozen dataclass holding the
    proposed (match, start, venue, assignments) tuple."""
    from soccer.scheduling import PlannedPlacement

    # Just confirm the dataclass exists and is frozen — using
    # MagicMock spares us building real Match/Venue/Referee here.
    from unittest.mock import MagicMock
    pp = PlannedPlacement(
        match=MagicMock(),
        start=MagicMock(),
        venue=MagicMock(),
        assignments=[],
    )
    with pytest.raises(Exception):  # FrozenInstanceError or AttributeError
        pp.match = MagicMock()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestReportTypes::test_autoplace_report_placed_defaults_to_empty_list soccer/tests/test_scheduling.py::TestReportTypes::test_planned_placement_has_required_fields -v`
Expected: FAIL — `placed` attribute missing on `AutoplaceReport`; `PlannedPlacement` not importable.

- [ ] **Step 3: Add `PlannedPlacement` and extend `AutoplaceReport`**

Edit `soccer/scheduling.py`. After the `Unplaced` dataclass (around line 105) add:

```python
@dataclass(frozen=True)
class PlannedPlacement:
    """A proposed placement decision. Returned (in a list) by
    :func:`autoplace_stage` and :func:`predict_autoplace` so callers
    that want to preview / log / display per-match outcomes can do so
    without re-running the algorithm.

    ``assignments`` is the same shape :func:`_pick_referees` returns:
    a list of ``(Referee, MatchReferee.Role)`` tuples in pick order.
    """

    match: Match
    start: datetime.datetime
    venue: object  # core.Venue; kept untyped to avoid a runtime import.
    assignments: list  # list[tuple[Referee, MatchReferee.Role]]
```

Then change `AutoplaceReport` to:

```python
@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[Unplaced]
    placed: list[PlannedPlacement] = field(default_factory=list)
```

Add `"PlannedPlacement"` to `__all__` (alphabetically, between `Unplaced` and `UnplacedReason` — actually after `InsufficientRefereesDetail`).

- [ ] **Step 4: Run the new tests to verify they pass**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestReportTypes -v`
Expected: PASS — all tests in that class.

- [ ] **Step 5: Run the full scheduling test file to verify no regression**

Run: `uv run pytest soccer/tests/test_scheduling.py -v`
Expected: PASS — every test continues to pass; `AutoplaceReport(placed_count=..., unplaced=[...])` keyword calls still work because `placed` has a default.

- [ ] **Step 6: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -F - <<'EOF'
feat(soccer): #55 add PlannedPlacement + AutoplaceReport.placed

Previously AutoplaceReport carried only counts (placed_count) and
the Unplaced list; this commit adds a defaulted .placed field of
type list[PlannedPlacement] so dry-run and real-run paths can both
return per-match decisions for UI consumers.

- Add PlannedPlacement frozen dataclass (match, start, venue,
  assignments) next to Unplaced
- Extend AutoplaceReport with placed: list[PlannedPlacement] =
  field(default_factory=list); existing callers untouched
- Re-export PlannedPlacement from __all__
EOF
```

---

### Task 2: Extract `_attempt_match` + populate `report.placed` from real run

Refactor the per-match loop body into a pure helper that returns either a `PlannedPlacement` or an `Unplaced`, and have the real run persist + record the placement. Existing tests remain the regression net.

**Files:**
- Modify: `soccer/scheduling.py:617-748` (autoplace_stage body)
- Test: `soccer/tests/test_scheduling.py` (add a real-run-populates-`.placed` test)

- [ ] **Step 1: Write the failing test**

Add to `soccer/tests/test_scheduling.py` inside `TestAutoplaceHappyPath` (around line 712, right after the existing happy-path test):

```python
def test_real_run_populates_placed_with_proposed_decisions(self):
    """Regression: AutoplaceReport.placed should mirror placed_count
    after a real run so callers can show per-match details."""
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    from soccer.models import SoccerStageConfig

    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

    tz = zoneinfo.ZoneInfo(tournament.timezone)
    day_start = datetime.datetime.combine(
        tournament.start_date, datetime.time(9, 0), tzinfo=tz
    )

    venue = CoreVenueFactory(tournament=tournament, name="Field 1")
    VenueAvailabilityFactory(
        venue=venue,
        date=tournament.start_date,
        starts_at=datetime.time(9, 0),
        ends_at=datetime.time(12, 0),
    )

    ref = RefereeFactory(tournament=tournament)
    RefereeLeagueEligibilityFactory(referee=ref, league=league)
    RefereeAvailabilityFactory(
        referee=ref,
        starts_at=day_start - datetime.timedelta(hours=1),
        ends_at=day_start + datetime.timedelta(hours=5),
    )

    teams = [TeamFactory(league=league) for _ in range(2)]
    match = MatchFactory(
        stage=stage,
        sequence=1,
        home_team=teams[0],
        away_team=teams[1],
        scheduled_start=None,
        venue=None,
        duration=datetime.timedelta(minutes=25),
    )

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 1
    assert len(report.placed) == 1
    placement = report.placed[0]
    assert placement.match == match
    assert placement.start == day_start
    assert placement.venue == venue
    assert len(placement.assignments) == 1
    assert placement.assignments[0][0] == ref
    assert placement.assignments[0][1] == MatchReferee.Role.MAIN
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplaceHappyPath::test_real_run_populates_placed_with_proposed_decisions -v`
Expected: FAIL — `len(report.placed) == 0`, the field is empty after a real run.

- [ ] **Step 3: Refactor the per-match decision into `_attempt_match`**

Edit `soccer/scheduling.py`. Add this helper above `autoplace_stage` (around line 615, just before the function):

```python
def _attempt_match(
    match,
    state: SchedulingState,
    n_referees_per_match: int,
) -> PlannedPlacement | Unplaced:
    """Pure decision step for one match: try to find a candidate slot
    on any eligible venue and pick referees. Returns either a
    :class:`PlannedPlacement` (success) or an :class:`Unplaced` (with
    a structured reason). Does NOT mutate ``state`` or the database;
    callers are responsible for both.
    """
    if match.home_team_id is None or match.away_team_id is None:
        return Unplaced(match=match, reason=UnplacedReason.TEAMS_NOT_RESOLVED, detail={})

    candidates = _iter_candidates_for_match(match, state)
    if not candidates:
        return Unplaced(match=match, reason=UnplacedReason.NO_VALID_SLOT, detail={})

    start, venue = candidates[0]
    assignments = _pick_referees(match, start, state, n_referees_per_match)
    if len(assignments) < n_referees_per_match:
        detail: InsufficientRefereesDetail = {
            "available": len(assignments),
            "required": n_referees_per_match,
            "attempted_start_iso": start.isoformat(),
            "attempted_venue_id": venue.id,
        }
        return Unplaced(match=match, reason=UnplacedReason.INSUFFICIENT_REFEREES, detail=detail)

    return PlannedPlacement(match=match, start=start, venue=venue, assignments=assignments)
```

Then replace the body of the `for match in pending:` loop in `autoplace_stage` (currently lines 717-740 inside the `with transaction.atomic()` block) with:

```python
        for match in pending:
            outcome = _attempt_match(match, state, n_referees_per_match)
            if isinstance(outcome, Unplaced):
                _record_unplaced(match, outcome.reason, outcome.detail, unplaced)
                continue
            _place_match(match, outcome.start, outcome.venue, outcome.assignments, state)
            placed.append(outcome)
            placed_count += 1
```

Initialize `placed: list[PlannedPlacement] = []` next to `unplaced: list[Unplaced] = []` (around line 704). Update the final return:

```python
        return AutoplaceReport(
            placed_count=placed_count,
            unplaced=unplaced,
            placed=placed,
        )
```

- [ ] **Step 4: Run the new test to verify it passes**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplaceHappyPath::test_real_run_populates_placed_with_proposed_decisions -v`
Expected: PASS.

- [ ] **Step 5: Run the full scheduling test file to verify no regression**

Run: `uv run pytest soccer/tests/test_scheduling.py -v`
Expected: PASS — every existing test still green. `_attempt_match` is a pure refactor of the existing loop body.

- [ ] **Step 6: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -F - <<'EOF'
refactor(soccer): #55 extract _attempt_match + populate .placed

Previously the per-match decision (resolve teams → find candidate
slot → pick refs) was inlined in autoplace_stage's loop and the only
output was the unplaced list + placed_count. This commit extracts
the decision into a pure helper that returns PlannedPlacement |
Unplaced, and threads the placement through to the new
AutoplaceReport.placed field so callers can read per-match
outcomes.

- Add private _attempt_match(match, state, n_refs) returning
  PlannedPlacement on success or Unplaced on any of the three
  fail branches (TEAMS_NOT_RESOLVED, NO_VALID_SLOT,
  INSUFFICIENT_REFEREES)
- Rewrite the autoplace_stage loop in terms of _attempt_match, so
  state mutation and DB writes stay in one place
- Populate AutoplaceReport.placed; existing tests stay green
EOF
```

---

### Task 3: Add `predict_autoplace` public dry-run function

**Files:**
- Modify: `soccer/scheduling.py` (add `predict_autoplace`, add `__all__` entry)
- Test: `soccer/tests/test_scheduling.py` (new `TestPredictAutoplace` class)

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_scheduling.py` (place the new class near `TestAutoplaceHappyPath`):

```python
@pytest.mark.django_db
class TestPredictAutoplace:
    """Dry-run path. Same algorithm as autoplace_stage(mode='fill'),
    but no DB writes, no transactions, no actor context."""

    def _build_happy_stage(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        teams = [TeamFactory(league=league) for _ in range(3)]
        for i, (h, a) in enumerate([(0, 1), (0, 2), (1, 2)]):
            MatchFactory(
                stage=stage,
                sequence=i + 1,
                home_team=teams[h],
                away_team=teams[a],
                scheduled_start=None,
                venue=None,
                duration=datetime.timedelta(minutes=25),
            )
        return tournament, league, stage, venue, ref, day_start

    def test_dry_run_returns_proposed_placements(self):
        _, _, stage, _, _, _ = self._build_happy_stage()

        report = scheduling.predict_autoplace(stage)

        assert report.placed_count == 3
        assert len(report.placed) == 3
        assert report.unplaced == []

    def test_dry_run_writes_nothing_to_db(self):
        _, _, stage, _, _, _ = self._build_happy_stage()
        before_audit_count = LogEntry.objects.count()

        scheduling.predict_autoplace(stage)

        from soccer.models import Match

        for m in Match.objects.filter(stage=stage):
            assert m.scheduled_start is None
            assert m.venue is None
        assert MatchReferee.objects.filter(match__stage=stage).count() == 0
        assert LogEntry.objects.count() == before_audit_count

    def test_dry_run_parity_with_real_run(self):
        """Predict, then run for real. Counts and unplaced rows
        should match because the dry-run wrote nothing — the real run
        sees the same input state."""
        _, _, stage, _, _, _ = self._build_happy_stage()

        dry = scheduling.predict_autoplace(stage)
        real = scheduling.autoplace_stage(stage)

        assert dry.placed_count == real.placed_count
        assert len(dry.unplaced) == len(real.unplaced)
        # Match codes in the proposed placements should match the real ones.
        dry_codes = sorted(p.match.code for p in dry.placed)
        real_codes = sorted(p.match.code for p in real.placed)
        assert dry_codes == real_codes

    def test_dry_run_honors_in_memory_occupancy(self):
        """Two pending matches sharing a team must be placed in
        non-overlapping slots in the dry-run too — i.e.,
        state.add_placement runs in dry-run mode."""
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        teams = [TeamFactory(league=league) for _ in range(3)]
        # Two matches that share team[0].
        for i, (h, a) in enumerate([(0, 1), (0, 2)]):
            MatchFactory(
                stage=stage,
                sequence=i + 1,
                home_team=teams[h],
                away_team=teams[a],
                scheduled_start=None,
                venue=None,
                duration=datetime.timedelta(minutes=25),
            )

        report = scheduling.predict_autoplace(stage)

        assert report.placed_count == 2
        starts = sorted(p.start for p in report.placed)
        # Second match must start at or after first match's end (25 min later).
        assert (starts[1] - starts[0]) >= datetime.timedelta(minutes=25)
```

- [ ] **Step 2: Run the new tests to verify they fail**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestPredictAutoplace -v`
Expected: FAIL with `AttributeError: module 'soccer.scheduling' has no attribute 'predict_autoplace'`.

- [ ] **Step 3: Implement `_run` + `predict_autoplace`**

Edit `soccer/scheduling.py`. Replace the body of `autoplace_stage` (everything after the validation block up to the `return AutoplaceReport(...)`) with a delegation to a new `_run` helper, and add `predict_autoplace`.

Concretely, the body of `autoplace_stage` from `logger.info("autoplace.start ...")` onward becomes a call to `_run(...)`. Refactored shape:

```python
def _run(
    stage,
    *,
    n_referees_per_match: int,
    mode: Literal["fill", "reset"],
    persist: bool,
    actor,
) -> AutoplaceReport:
    """Shared core of autoplace_stage and predict_autoplace.

    When ``persist=True``: holds Stage / Match / Availability locks,
    runs the reset step if mode='reset', wraps the work in
    ``transaction.atomic`` + ``actor_context``, and persists each
    successful placement via :func:`_place_match`.

    When ``persist=False``: skips locks, transaction, actor context,
    and the reset step (always 'fill'). Each successful placement is
    recorded in-memory via :meth:`SchedulingState.add_placement` so
    later iterations see the proposed occupancy, but no DB writes
    happen.
    """
    from core.models import Stage
    from soccer.models import (
        Match,
        MatchReferee,
        RefereeAvailability,
        VenueAvailability,
    )

    logger.info(
        "autoplace.start stage=%s tournament=%s mode=%s n_refs=%d "
        "actor=%s persist=%s",
        stage.pk,
        stage.league.tournament_id,
        mode,
        n_referees_per_match,
        getattr(actor, "pk", None),
        persist,
    )

    def _do_work() -> AutoplaceReport:
        if persist and mode == "reset":
            MatchReferee.objects.filter(
                match__stage=stage, match__status=Match.Status.SCHEDULED
            ).delete()
            Match.objects.filter(stage=stage, status=Match.Status.SCHEDULED).update(
                scheduled_start=None, venue=None
            )

        state = _build_preload(stage)
        unplaced: list[Unplaced] = []
        placed: list[PlannedPlacement] = []
        placed_count = 0

        pending = list(
            Match.objects.filter(
                stage=stage,
                status=Match.Status.SCHEDULED,
                scheduled_start__isnull=True,
            )
            .select_related("stage__league__tournament", "home_team", "away_team")
            .order_by("sequence", "id")
        )

        for match in pending:
            outcome = _attempt_match(match, state, n_referees_per_match)
            if isinstance(outcome, Unplaced):
                _record_unplaced(match, outcome.reason, outcome.detail, unplaced)
                continue
            if persist:
                _place_match(match, outcome.start, outcome.venue, outcome.assignments, state)
            else:
                # Mirror _place_match's state mutation without DB writes,
                # so subsequent iterations see this placement's occupancy.
                duration = effective_match_duration(match)
                state.add_placement(
                    match=match,
                    start=outcome.start,
                    end=outcome.start + duration,
                    venue=outcome.venue,
                    referee_ids=[ref.id for ref, _role in outcome.assignments],
                )
            placed.append(outcome)
            placed_count += 1

        logger.info(
            "autoplace.end stage=%s placed=%d unplaced=%d persist=%s",
            stage.pk,
            placed_count,
            len(unplaced),
            persist,
        )
        return AutoplaceReport(
            placed_count=placed_count,
            unplaced=unplaced,
            placed=placed,
        )

    if not persist:
        return _do_work()

    with transaction.atomic(), actor_context(actor):
        Stage.objects.select_for_update().filter(pk=stage.pk).first()
        list(Match.objects.select_for_update().filter(stage=stage).order_by("pk"))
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
        return _do_work()
```

Then `autoplace_stage` becomes a thin shell:

```python
def autoplace_stage(
    stage: Stage,
    *,
    n_referees_per_match: int = 1,
    mode: Literal["fill", "reset"] = "fill",
    actor: User | None = None,
) -> AutoplaceReport:
    """Greedy auto-placer for a stage's unscheduled matches.

    See spec §5 (algorithm), §7 (locking), §10 (report shape).
    """
    from soccer.models import ScheduleTemplate

    if n_referees_per_match < 1:
        raise ValueError(f"n_referees_per_match must be >= 1, got {n_referees_per_match}")
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    try:
        template = stage.league.tournament.schedule_template
    except ScheduleTemplate.DoesNotExist as exc:
        raise ValueError(
            f"tournament {stage.league.tournament_id} has no ScheduleTemplate; "
            "cannot auto-place. Check the post_save signal fired when the "
            "tournament was created (spec §5.2)."
        ) from exc
    if not template.autoplace_enabled:
        raise ValueError("autoplace_enabled is False for this tournament's schedule template")
    try:
        zoneinfo.ZoneInfo(stage.league.tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"tournament {stage.league.tournament_id} has invalid timezone "
            f"{stage.league.tournament.timezone!r}; cannot auto-place."
        ) from exc
    if mode not in ("fill", "reset"):
        raise ValueError(f"mode must be 'fill' or 'reset', got {mode!r}")

    return _run(
        stage,
        n_referees_per_match=n_referees_per_match,
        mode=mode,
        persist=True,
        actor=actor,
    )


def predict_autoplace(
    stage: Stage,
    *,
    n_referees_per_match: int = 1,
) -> AutoplaceReport:
    """Dry-run of :func:`autoplace_stage`.

    Runs the same algorithm in memory and returns an
    :class:`AutoplaceReport` whose ``.placed`` list contains the
    proposed :class:`PlannedPlacement` for every match the algorithm
    would place, alongside the same ``.unplaced`` entries the real
    run would emit. Performs zero DB writes, no audit log entries,
    no transaction, no SELECT FOR UPDATE locks.

    Mode is implicitly ``"fill"``; dry-running ``"reset"`` would have
    to simulate the reset in memory and is unneeded for the
    confirm-page use case (#55).

    Validation mirrors :func:`autoplace_stage` so the host is told
    about misconfigured inputs at preview time, not just on POST.
    """
    from soccer.models import ScheduleTemplate

    if n_referees_per_match < 1:
        raise ValueError(f"n_referees_per_match must be >= 1, got {n_referees_per_match}")
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    try:
        template = stage.league.tournament.schedule_template
    except ScheduleTemplate.DoesNotExist as exc:
        raise ValueError(
            f"tournament {stage.league.tournament_id} has no ScheduleTemplate; "
            "cannot auto-place."
        ) from exc
    if not template.autoplace_enabled:
        raise ValueError("autoplace_enabled is False for this tournament's schedule template")
    try:
        zoneinfo.ZoneInfo(stage.league.tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"tournament {stage.league.tournament_id} has invalid timezone "
            f"{stage.league.tournament.timezone!r}; cannot auto-place."
        ) from exc

    return _run(
        stage,
        n_referees_per_match=n_referees_per_match,
        mode="fill",
        persist=False,
        actor=None,
    )
```

Add `"PlannedPlacement"` and `"predict_autoplace"` to `__all__` (alphabetical position).

- [ ] **Step 4: Run new tests to verify they pass**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestPredictAutoplace -v`
Expected: PASS — all four tests.

- [ ] **Step 5: Run the full scheduling test file**

Run: `uv run pytest soccer/tests/test_scheduling.py -v`
Expected: PASS — every existing test still green. The autoplace_stage shell still validates inputs and delegates; behavior is unchanged.

- [ ] **Step 6: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -F - <<'EOF'
feat(soccer): #55 add predict_autoplace dry-run

Previously autoplace_stage was the only entry point and always
wrote to the DB; this commit splits the algorithm into a private
_run(persist=...) core shared by autoplace_stage (persist=True,
takes locks + transaction + actor context) and the new
predict_autoplace (persist=False, read-only).

- Add public predict_autoplace(stage, *, n_referees_per_match)
  returning an AutoplaceReport with proposed PlannedPlacements +
  Unplaced rows, no DB writes
- Extract _run as the shared core; autoplace_stage validates +
  delegates with persist=True
- predict_autoplace also validates (so the confirm page surfaces
  template / timezone errors at preview time)
- predict_autoplace skips the reset step by design (mode is
  implicitly 'fill')

Existing scheduling tests stay green. New tests cover dry-run
parity, no-DB-writes, and in-memory occupancy mutation.
EOF
```

---

## Phase B — URL routes

### Task 4: Wire URL routes

**Files:**
- Modify: `core/tournament_urls.py:134-138` (after existing fixture-gen route)

- [ ] **Step 1: Add the routes**

Edit `core/tournament_urls.py`. Find the `name="stage_generate_fixtures_confirm"` entry (around line 134-138). After it, add:

```python
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/autoplace/new/",
        autoplace_views.StageAutoplaceView.as_view(),
        name="stage_autoplace_confirm",
    ),
    path(
        "leagues/<str:abbrev>/stages/<int:pk>/autoplace/report/",
        autoplace_views.StageAutoplaceReportView.as_view(),
        name="stage_autoplace_report",
    ),
```

At the top of the file, add the import alongside the other view-module imports (find the existing `from core import ... fixture_generation_views ...` block):

```python
from core import autoplace_views
```

(Place it alphabetically next to `fixture_generation_views`.)

- [ ] **Step 2: Verify the import is reachable but the views are deferred**

We can't run the project yet — the module doesn't exist. That's fine; the import error will surface in Task 5 once we create the module. We're only staging the routes here.

Run: `uv run python -c "from core import tournament_urls"` (this will fail with `ModuleNotFoundError: No module named 'core.autoplace_views'` until the module exists).

This task does NOT pass tests on its own; it's wired in tandem with Task 5. **Do not commit yet** — combine with Task 5.

---

## Phase C — Skeleton view + plan + reason labels

Each task in this phase follows TDD. After Phase C the confirm page renders preconditions but not the dry-run preview yet (that comes in Task 7).

### Task 5: Create `core/autoplace_views.py` skeleton + `_AutoplacePlan` + GET confirm

**Files:**
- Create: `core/autoplace_views.py`
- Create: `templates/stage/autoplace_confirm.html`
- Create: `core/tests/test_autoplace_views.py`

- [ ] **Step 1: Write the failing test**

Create `core/tests/test_autoplace_views.py`:

```python
"""Tests for core.autoplace_views (#55).

See docs/superpowers/specs/2026-04-25-autoplace-schedule-ui-design.md.
"""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from core.tests.factories import (
    VenueFactory as CoreVenueFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    SoccerStageConfig,
)
from soccer.tests.factories import (
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    VenueAvailabilityFactory,
)


def _confirm_url(tournament, league, stage):
    return reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _frozen_stage_with_matches(tournament, league):
    """Build a stage with frozen entries + one unplaced Match."""
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    teams = [TeamFactory(league=league) for _ in range(2)]
    for t in teams:
        stage.entries.create(team=t, frozen_at=datetime.datetime.now(tz=datetime.UTC))
    MatchFactory(
        stage=stage,
        sequence=1,
        home_team=teams[0],
        away_team=teams[1],
        scheduled_start=None,
        venue=None,
        duration=datetime.timedelta(minutes=25),
    )
    return stage


@pytest.mark.django_db
class TestStageAutoplaceConfirmGet:
    def _login(self, client, user):
        client.force_login(user)

    def test_get_renders_confirm_page_for_host(self, host_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        # Add venue availability + an eligible ref + availability
        # so all preconditions pass.
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        self._login(client, host_user(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        assert response.status_code == 200
        plan = response.context["plan"]
        assert plan.can_run is True
        assert plan.pending_match_count == 1
        assert plan.total_match_count == 1
        assert plan.eligible_referee_count == 1
        assert plan.venue_window_count == 1
```

This test uses two fixtures we need to register: `host_user` (a callable that returns a user with TournamentMembership host scope) and `client`.

Check if these fixtures already exist: `grep -n "host_user\|editor_user\|viewer_user" core/tests/conftest.py 2>/dev/null` — they may already be in conftest. If not, we'll add them in Step 1b.

- [ ] **Step 1b: Confirm/add user fixtures**

Run: `uv run grep -n "host_user\|editor_user\|viewer_user" core/tests/conftest.py 2>/dev/null || echo "not present"`

If they're not present, copy the fixture pattern from `core/tests/test_fixture_generation_views.py` (which uses the same role-gated setup); reference its imports/setup directly in `core/tests/test_autoplace_views.py` instead of conftest. Look at `grep -n "def test_get_redirects_anon\|host_user\|client" core/tests/test_fixture_generation_views.py | head -10` to see how that file structures user setup, then copy the pattern. **If the fixtures live in a conftest, the new test file picks them up automatically.**

- [ ] **Step 2: Run the failing test**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplaceConfirmGet -v`
Expected: FAIL — `core.autoplace_views` doesn't exist (`NoReverseMatch` or `ImportError`).

- [ ] **Step 3: Create `core/autoplace_views.py`**

Create the file with this content:

```python
"""Host-facing auto-place schedule UI (#55).

Two views, one URL space:

- :class:`StageAutoplaceView` — GET renders a confirm page with a
  precondition table; POST runs ``autoplace_stage(mode="fill")``,
  stashes the report on the session, and redirects to the report
  view.
- :class:`StageAutoplaceReportView` — GET pops the stashed
  ``_AutoplaceReport`` from the session and renders the per-match
  unplaced detail.

Precondition + view-model logic lives in this module, isolated from
``soccer.scheduling`` so the algorithm stays pure. Reason labels for
the unplaced rows are mapped server-side; templates render them
directly.
"""

from __future__ import annotations

import zoneinfo
from dataclasses import dataclass, field
from typing import NamedTuple

from django.contrib import messages
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.views import View
from django.views.generic import TemplateView

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import StageEntry
from soccer.models import Match
from soccer.scheduling import (
    AutoplaceReport,
    UnplacedReason,
    autoplace_stage,
    predict_autoplace,
)

_FAIL = "fail"
_WARN = "warn"
_OK = "ok"


_UNPLACED_REASON_LABELS = {
    UnplacedReason.TEAMS_NOT_RESOLVED.value: "Teams not yet resolved",
    UnplacedReason.NO_VALID_SLOT.value: "No valid venue + time slot",
    UnplacedReason.INSUFFICIENT_REFEREES.value: "Not enough eligible referees",
}


_SESSION_KEY_PREFIX = "autoplace_report_"


def _session_key(stage) -> str:
    return f"{_SESSION_KEY_PREFIX}{stage.pk}"


class _Precondition(NamedTuple):
    label: str
    status: str  # _OK | _WARN | _FAIL
    detail: str


class _ProposedRow(NamedTuple):
    match_code: str
    start_iso: str
    venue_name: str
    referee_names: str  # comma-joined


class _UnplacedRow(NamedTuple):
    match_code: str
    reason_label: str
    detail_text: str


@dataclass
class _AutoplacePlan:
    stage_type_display: str
    pending_match_count: int
    total_match_count: int
    venue_window_count: int
    venue_window_hours: float
    eligible_referee_count: int
    proposed_placed: list[_ProposedRow] = field(default_factory=list)
    proposed_unplaced: list[_UnplacedRow] = field(default_factory=list)
    preconditions: list[_Precondition] = field(default_factory=list)

    @property
    def can_run(self) -> bool:
        if self.pending_match_count == 0:
            return False
        return all(p.status != _FAIL for p in self.preconditions)


@dataclass
class _AutoplaceReport:
    placed_count: int = 0
    unplaced: list[dict] = field(default_factory=list)

    @classmethod
    def from_result(cls, result: AutoplaceReport) -> "_AutoplaceReport":
        return cls(
            placed_count=result.placed_count,
            unplaced=[
                {
                    "match_code": u.match.code,
                    "reason": u.reason.value,
                    "detail": dict(u.detail),
                }
                for u in result.unplaced
            ],
        )

    def to_session(self) -> dict:
        return {
            "placed_count": self.placed_count,
            "unplaced": list(self.unplaced),
        }

    @classmethod
    def from_session(cls, payload) -> "_AutoplaceReport | None":
        if payload is None:
            return None
        return cls(**payload)


def _display_stage_type(stage) -> str:
    """Human-readable label for ``stage.stage_type``. Mirrors
    ``core.fixture_generation_views._display_stage_type``."""
    return stage.stage_type.replace("_", " ").title()


def _eligible_referee_count(stage) -> int:
    """Count referees that are (a) active, (b) league-eligible for
    the stage's league, and (c) have at least one availability window.

    Same definition as the precondition check in :func:`_build_plan`,
    so the summary card and the precondition row are computed from
    one place.
    """
    from soccer.models import Referee

    return (
        Referee.objects.filter(
            tournament=stage.league.tournament,
            active=True,
            league_eligibilities__league=stage.league,
            availability__isnull=False,
        )
        .distinct()
        .count()
    )


def _venue_window_summary(stage) -> tuple[int, float]:
    """Return (window_count, total_hours) across eligible venues for
    this stage's league. ``eligible`` mirrors
    ``soccer.scheduling._build_preload``: a venue with no league
    filter is universal; otherwise it must list this stage's league.
    """
    tournament = stage.league.tournament
    count = 0
    total_seconds = 0.0
    for venue in tournament.venues.prefetch_related("leagues", "availability"):
        league_ids = [lg.id for lg in venue.leagues.all()]
        if league_ids and stage.league_id not in league_ids:
            continue
        for window in venue.availability.all():
            count += 1
            start_dt = datetime.datetime.combine(window.date, window.starts_at)
            end_dt = datetime.datetime.combine(window.date, window.ends_at)
            total_seconds += (end_dt - start_dt).total_seconds()
    return count, total_seconds / 3600.0


def _build_plan(stage) -> _AutoplacePlan:
    """Pure read; returns the view-model for the confirm page.

    Order of operations:

    1. Compute the cheap precondition checks first.
    2. If any precondition fails, return early with empty
       ``proposed_*`` lists — running the dry-run on a misconfigured
       stage would just produce all-unplaced rows with the same root
       cause.
    3. Otherwise, run :func:`predict_autoplace` and convert each
       PlannedPlacement / Unplaced into a row.
    """
    from soccer.models import ScheduleTemplate

    tournament = stage.league.tournament
    pending_match_count = Match.objects.filter(
        stage=stage,
        scheduled_start__isnull=True,
        status=Match.Status.SCHEDULED,
    ).count()
    total_match_count = Match.objects.filter(stage=stage).count()
    venue_window_count, venue_window_hours = _venue_window_summary(stage)
    eligible_referee_count = _eligible_referee_count(stage)

    plan = _AutoplacePlan(
        stage_type_display=_display_stage_type(stage),
        pending_match_count=pending_match_count,
        total_match_count=total_match_count,
        venue_window_count=venue_window_count,
        venue_window_hours=venue_window_hours,
        eligible_referee_count=eligible_referee_count,
    )

    if not stage.entries.filter(frozen_at__isnull=False).exists():
        plan.preconditions.append(
            _Precondition(
                "Stage frozen",
                _FAIL,
                "Generate fixtures first; auto-placement runs after generation.",
            )
        )
    else:
        plan.preconditions.append(_Precondition("Stage frozen", _OK, ""))

    if total_match_count == 0:
        plan.preconditions.append(
            _Precondition(
                "Stage has matches",
                _FAIL,
                "No matches in this stage; generate fixtures first.",
            )
        )
    else:
        plan.preconditions.append(
            _Precondition(
                "Stage has matches",
                _OK,
                f"{pending_match_count} of {total_match_count} unscheduled.",
            )
        )

    template = None
    try:
        template = tournament.schedule_template
    except ScheduleTemplate.DoesNotExist:
        plan.preconditions.append(
            _Precondition(
                "Schedule template configured",
                _FAIL,
                "Tournament has no schedule template. Re-create the "
                "tournament or check the post-save signal.",
            )
        )
    else:
        plan.preconditions.append(_Precondition("Schedule template configured", _OK, ""))

    if template is not None:
        if not template.autoplace_enabled:
            plan.preconditions.append(
                _Precondition(
                    "Auto-placement enabled",
                    _FAIL,
                    "Enable auto-placement on the tournament's schedule template.",
                )
            )
        else:
            plan.preconditions.append(_Precondition("Auto-placement enabled", _OK, ""))

    try:
        zoneinfo.ZoneInfo(tournament.timezone)
        plan.preconditions.append(_Precondition("Timezone valid", _OK, ""))
    except zoneinfo.ZoneInfoNotFoundError:
        plan.preconditions.append(
            _Precondition(
                "Timezone valid",
                _FAIL,
                f"Tournament timezone {tournament.timezone!r} is not recognised.",
            )
        )

    if venue_window_count == 0:
        plan.preconditions.append(
            _Precondition(
                "Venue availability present",
                _FAIL,
                "No venue windows in the stage's date range; add availability rows.",
            )
        )
    else:
        plan.preconditions.append(
            _Precondition(
                "Venue availability present",
                _OK,
                f"{venue_window_count} window{pluralize(venue_window_count)}.",
            )
        )

    if eligible_referee_count == 0:
        plan.preconditions.append(
            _Precondition(
                "Referee availability present",
                _FAIL,
                "No active league-eligible referees with availability.",
            )
        )
    else:
        plan.preconditions.append(
            _Precondition(
                "Referee availability present",
                _OK,
                f"{eligible_referee_count} eligible referee"
                f"{pluralize(eligible_referee_count)}.",
            )
        )

    # If any precondition failed, skip the dry-run — see docstring.
    if any(p.status == _FAIL for p in plan.preconditions):
        return plan

    # Dry-run preview. Wired in Task 7.
    return plan


class StageAutoplaceView(HostRequiredMixin, _StageScopedMixin, View):
    """GET renders the confirm plan; POST runs autoplace_stage."""

    template_name = "stage/autoplace_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    def _context(self):
        stage = self.get_stage()
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "plan": _build_plan(stage),
            "unplaced_reason_labels": _UNPLACED_REASON_LABELS,
        }

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        # POST handler is wired in Task 8.
        return self.get(request, *args, **kwargs)


class StageAutoplaceReportView(HostRequiredMixin, _StageScopedMixin, TemplateView):
    """GET pops the stashed report and renders unplaced detail."""

    template_name = "stage/autoplace_report.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        payload = self.request.session.pop(_session_key(stage), None)
        ctx["report"] = _AutoplaceReport.from_session(payload)
        ctx["unplaced_reason_labels"] = _UNPLACED_REASON_LABELS
        return ctx
```

**Note:** `_venue_window_summary` references `datetime` — add `import datetime` near the top of the module (next to `import zoneinfo`).

- [ ] **Step 4: Create the confirm template stub**

The view tests assert on `response.context`, but the template still has to render without exploding. Create `templates/stage/autoplace_confirm.html`:

```django
{% extends "tournament/_base_tournament.html" %}

{% block topbar_crumbs_extra %}
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_list' slug=tournament.slug %}">Leagues</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.abbrev }}</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">{{ stage.name }}</a>
  <span class="sep">/</span>
  <span class="cur">Auto-place schedule</span>
{% endblock %}

{% block tournament_heading %}
  Auto-place schedule — {{ stage.name }}
{% endblock %}

{% block tournament_content %}
  {% if error_message %}
    <div class="alert alert-danger" role="alert" style="margin:0 28px 14px">
      <strong>Auto-place failed.</strong> {{ error_message }}
    </div>
  {% endif %}

  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">Summary</div>
    </div>
    <dl class="summary-dl" style="padding:12px 18px">
      <dt>Stage type</dt>
      <dd>{{ plan.stage_type_display }}</dd>
      <dt>Matches to place</dt>
      <dd>{{ plan.pending_match_count }} / {{ plan.total_match_count }}</dd>
      <dt>Venue availability</dt>
      <dd>{{ plan.venue_window_count }} window{{ plan.venue_window_count|pluralize }}, {{ plan.venue_window_hours|floatformat:1 }} h total</dd>
      <dt>Eligible referees</dt>
      <dd>{{ plan.eligible_referee_count }}</dd>
    </dl>
  </div>

  {% if plan.preconditions %}
    <div class="panel">
      <div class="panel-head"><div class="panel-title">Preconditions</div></div>
      <table class="table table-sm table-borderless">
        <tbody>
          {% for p in plan.preconditions %}
            <tr>
              <td style="width:28px">
                {% if p.status == "ok" %}<span class="pill ok">✓</span>
                {% elif p.status == "warn" %}<span class="pill warn">⚠</span>
                {% else %}<span class="pill danger">✗</span>{% endif %}
              </td>
              <td>
                <strong>{{ p.label }}</strong>
                {% if p.detail %}<div class="muted">{{ p.detail }}</div>{% endif %}
              </td>
            </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  {% endif %}

  {% if plan.proposed_placed or plan.proposed_unplaced %}
    {% if plan.proposed_placed %}
      <div class="panel">
        <div class="panel-head">
          <div class="panel-title">Will place — {{ plan.proposed_placed|length }} match{{ plan.proposed_placed|length|pluralize:"es" }}</div>
        </div>
        <table class="table table-sm">
          <thead>
            <tr><th>Match</th><th>Start</th><th>Venue</th><th>Referees</th></tr>
          </thead>
          <tbody>
            {% for row in plan.proposed_placed %}
              <tr>
                <td class="mono">{{ row.match_code }}</td>
                <td class="mono">{{ row.start_iso }}</td>
                <td>{{ row.venue_name }}</td>
                <td class="muted">{{ row.referee_names }}</td>
              </tr>
            {% endfor %}
          </tbody>
        </table>
      </div>
    {% endif %}

    {% if plan.proposed_unplaced %}
      <div class="panel">
        <div class="panel-head">
          <div class="panel-title">Won't place — {{ plan.proposed_unplaced|length }} match{{ plan.proposed_unplaced|length|pluralize:"es" }}</div>
        </div>
        <table class="table table-sm">
          <thead>
            <tr><th>Match</th><th>Reason</th><th>Detail</th></tr>
          </thead>
          <tbody>
            {% for row in plan.proposed_unplaced %}
              <tr>
                <td class="mono">{{ row.match_code }}</td>
                <td>{{ row.reason_label }}</td>
                <td class="muted">{{ row.detail_text }}</td>
              </tr>
            {% endfor %}
          </tbody>
        </table>
      </div>
    {% endif %}
  {% endif %}

  <form method="post"
        action="{% url 'tournament:stage_autoplace_confirm' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}"
        style="margin:0 28px 14px">
    {% csrf_token %}
    <button type="submit" class="btn btn-primary"
            {% if not plan.can_run %}disabled{% endif %}>Auto-place</button>
    <a class="btn btn-outline-secondary"
       href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Cancel</a>
  </form>
{% endblock %}
```

- [ ] **Step 5: Run the test**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplaceConfirmGet -v`
Expected: PASS — the GET renders, plan has the right counts.

- [ ] **Step 6: Run the full new test file**

Run: `uv run pytest core/tests/test_autoplace_views.py -v`
Expected: PASS — only one test exists so far.

- [ ] **Step 7: Commit**

```bash
git add core/autoplace_views.py core/tournament_urls.py templates/stage/autoplace_confirm.html core/tests/test_autoplace_views.py
git commit -F - <<'EOF'
feat(core): #55 add autoplace confirm view skeleton + plan

Previously hosts had no UI for auto-placing a stage's schedule
outside the SE advance pipeline. This commit adds the GET confirm
page with a precondition-only view-model; POST and dry-run preview
land in follow-up commits.

- Add core/autoplace_views.py with StageAutoplaceView (GET only
  for now), StageAutoplaceReportView, _AutoplacePlan and
  _AutoplaceReport dataclasses, and the _UNPLACED_REASON_LABELS
  map
- Wire two routes (stage_autoplace_confirm, stage_autoplace_report)
  in core/tournament_urls.py
- Add templates/stage/autoplace_confirm.html with summary card,
  preconditions table, and the placeholders for the dry-run
  preview tables
- Add core/tests/test_autoplace_views.py with the happy-path GET
  test (more cases follow)
EOF
```

---

### Task 6: Test each precondition fail individually

**Files:**
- Modify: `core/tests/test_autoplace_views.py`

- [ ] **Step 1: Add precondition tests**

Append to `core/tests/test_autoplace_views.py`:

```python
@pytest.mark.django_db
class TestStageAutoplaceConfirmPreconditions:
    def _login(self, client, host_user, tournament):
        client.force_login(host_user(tournament))

    def test_unfrozen_stage_fails(self, host_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        self._login(client, host_user, tournament)
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Stage frozen" and p.status == "fail" for p in plan.preconditions
        )

    def test_stage_without_matches_fails(self, host_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        # Frozen entries but no matches.
        team = TeamFactory(league=league)
        stage.entries.create(team=team, frozen_at=datetime.datetime.now(tz=datetime.UTC))

        self._login(client, host_user, tournament)
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Stage has matches" and p.status == "fail"
            for p in plan.preconditions
        )

    def test_autoplace_disabled_fails(self, host_user, client):
        tournament = TournamentFactory()
        tournament.schedule_template.autoplace_enabled = False
        tournament.schedule_template.save()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        self._login(client, host_user, tournament)
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Auto-placement enabled" and p.status == "fail"
            for p in plan.preconditions
        )

    def test_no_venue_availability_fails(self, host_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        # Add ref availability but skip venue availability.
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        self._login(client, host_user, tournament)
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Venue availability present" and p.status == "fail"
            for p in plan.preconditions
        )

    def test_no_referee_availability_fails(self, host_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        # No refs; precondition should fail.

        self._login(client, host_user, tournament)
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Referee availability present" and p.status == "fail"
            for p in plan.preconditions
        )

    def test_invalid_timezone_fails(self, host_user, client):
        tournament = TournamentFactory(timezone="Not/A/Real/Zone")
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        self._login(client, host_user, tournament)
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Timezone valid" and p.status == "fail"
            for p in plan.preconditions
        )
```

- [ ] **Step 2: Run the tests**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplaceConfirmPreconditions -v`
Expected: PASS — six tests, one per fail row.

- [ ] **Step 3: Commit**

```bash
git add core/tests/test_autoplace_views.py
git commit -F - <<'EOF'
test(core): #55 cover each autoplace confirm precondition fail

Adds parametrized-style coverage for the six preconditions in
_build_plan (stage frozen / has matches / template configured /
autoplace enabled / timezone valid / venue + ref availability
present), so a future change to a check surfaces here as a
specific failure.
EOF
```

---

### Task 7: Wire `predict_autoplace` into `_build_plan` for the dry-run preview

**Files:**
- Modify: `core/autoplace_views.py` (`_build_plan` body + small helpers)
- Modify: `core/tests/test_autoplace_views.py` (add preview tests)

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_autoplace_views.py`:

```python
@pytest.mark.django_db
class TestStageAutoplaceConfirmPreview:
    """Dry-run preview: when all preconditions pass, the confirm page
    surfaces proposed_placed + proposed_unplaced rows."""

    def _login(self, client, host_user, tournament):
        client.force_login(host_user(tournament))

    def _setup_happy(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        return tournament, league, stage, venue, ref

    def test_preview_populated_for_happy_path(self, host_user, client):
        tournament, league, stage, venue, ref = self._setup_happy()

        self._login(client, host_user, tournament)
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is True
        assert len(plan.proposed_placed) == 1
        row = plan.proposed_placed[0]
        assert row.venue_name == "Field 1"
        assert ref.last_name in row.referee_names
        assert plan.proposed_unplaced == []

    def test_preview_partial_unplaceable(self, host_user, client):
        """Match with placeholder teams ends up in proposed_unplaced."""
        tournament, league, stage, _, _ = self._setup_happy()

        # Add a second Match with home_team / away_team unresolved.
        MatchFactory(
            stage=stage,
            sequence=2,
            home_team=None,
            away_team=None,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        self._login(client, host_user, tournament)
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is True
        assert len(plan.proposed_placed) == 1
        assert len(plan.proposed_unplaced) == 1
        unplaced = plan.proposed_unplaced[0]
        assert unplaced.reason_label == "Teams not yet resolved"

    def test_preview_skipped_when_preconditions_fail(self, host_user, client):
        """Dry-run not invoked when preconditions block the run —
        guards against burning DB round-trips on misconfigured stages."""
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        # No venue availability → precondition fails.

        self._login(client, host_user, tournament)
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert plan.proposed_placed == []
        assert plan.proposed_unplaced == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplaceConfirmPreview -v`
Expected: FAIL — `proposed_placed` is empty (we haven't wired the dry-run yet).

- [ ] **Step 3: Wire `predict_autoplace` into `_build_plan`**

In `core/autoplace_views.py`, add helpers above `_build_plan`:

```python
def _format_proposed_row(placement) -> _ProposedRow:
    refs = ", ".join(
        f"{ref.first_name} {ref.last_name}" for ref, _role in placement.assignments
    )
    return _ProposedRow(
        match_code=placement.match.code,
        start_iso=placement.start.isoformat(timespec="minutes"),
        venue_name=placement.venue.name,
        referee_names=refs,
    )


def _format_unplaced_row(unplaced) -> _UnplacedRow:
    label = _UNPLACED_REASON_LABELS.get(unplaced.reason.value, unplaced.reason.value)
    detail = unplaced.detail or {}
    if unplaced.reason.value == UnplacedReason.INSUFFICIENT_REFEREES.value:
        detail_text = (
            f"{detail.get('available', 0)} of {detail.get('required', 0)} needed "
            f"at venue id {detail.get('attempted_venue_id')} · "
            f"{detail.get('attempted_start_iso', '')[:16].replace('T', ' ')}"
        )
    else:
        detail_text = ""
    return _UnplacedRow(
        match_code=unplaced.match.code,
        reason_label=label,
        detail_text=detail_text,
    )
```

Then replace the early `return plan` after the precondition loop with:

```python
    if any(p.status == _FAIL for p in plan.preconditions):
        return plan

    # Dry-run preview. Same algorithm as the real run; no DB writes.
    # Treat any service-layer ValueError as a soft failure of the
    # preview (precondition checks should have caught all of them,
    # but defensively we don't want a 500 here).
    try:
        preview = predict_autoplace(stage)
    except ValueError:
        return plan

    plan.proposed_placed = [_format_proposed_row(p) for p in preview.placed]
    plan.proposed_unplaced = [_format_unplaced_row(u) for u in preview.unplaced]
    return plan
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplaceConfirmPreview -v`
Expected: PASS — all three tests.

- [ ] **Step 5: Run all view tests to verify no regression**

Run: `uv run pytest core/tests/test_autoplace_views.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add core/autoplace_views.py core/tests/test_autoplace_views.py
git commit -F - <<'EOF'
feat(core): #55 wire predict_autoplace into confirm-page preview

Previously _build_plan computed only preconditions; this commit
adds the dry-run preview so the host sees exactly which matches
will be placed and which won't, before clicking Run.

- Call predict_autoplace(stage) when all preconditions pass
- Convert each PlannedPlacement → _ProposedRow (code, start
  ISO-formatted, venue, comma-joined referee names) and each
  Unplaced → _UnplacedRow (code, reason label, detail text)
- Skip the dry-run when any precondition fails — running the
  algorithm against a misconfigured stage produces all-unplaced
  rows with the same root cause and wastes DB round-trips
- Tests cover happy path, partial unplaceability, and the
  skip-when-failed branch
EOF
```

---

### Task 8: Implement POST handler with session stash + redirect

**Files:**
- Modify: `core/autoplace_views.py` (`StageAutoplaceView.post`)
- Modify: `core/tests/test_autoplace_views.py` (POST tests)

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_autoplace_views.py`:

```python
@pytest.mark.django_db
class TestStageAutoplacePost:
    def _login(self, client, host_user, tournament):
        client.force_login(host_user(tournament))

    def _setup_happy(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        return tournament, league, stage

    def test_post_happy_path_redirects_to_report(self, host_user, client):
        tournament, league, stage = self._setup_happy()

        self._login(client, host_user, tournament)
        response = client.post(_confirm_url(tournament, league, stage))

        assert response.status_code == 302
        assert response.url == reverse(
            "tournament:stage_autoplace_report",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        # Match was actually placed.
        from soccer.models import Match
        m = Match.objects.get(stage=stage)
        assert m.scheduled_start is not None
        assert m.venue is not None
        # Session stash carries the report.
        session = client.session
        key = f"autoplace_report_{stage.pk}"
        assert key in session
        assert session[key]["placed_count"] == 1
        assert session[key]["unplaced"] == []

    def test_post_partial_run_uses_warning_flash(self, host_user, client):
        tournament, league, stage = self._setup_happy()
        # Add an unresolvable match.
        MatchFactory(
            stage=stage,
            sequence=2,
            home_team=None,
            away_team=None,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        self._login(client, host_user, tournament)
        response = client.post(_confirm_url(tournament, league, stage), follow=False)
        # Inspect messages on the redirect.
        from django.contrib.messages import get_messages
        msgs = list(get_messages(response.wsgi_request))
        assert any("couldn't be placed" in str(m) for m in msgs)
        assert any(m.level_tag == "warning" for m in msgs)

    def test_post_value_error_re_renders_confirm(self, host_user, client, monkeypatch):
        tournament, league, stage = self._setup_happy()

        from core import autoplace_views

        def _boom(*args, **kwargs):
            raise ValueError("boom")

        monkeypatch.setattr(autoplace_views, "autoplace_stage", _boom)

        self._login(client, host_user, tournament)
        response = client.post(_confirm_url(tournament, league, stage))

        assert response.status_code == 200
        assert b"boom" in response.content
        # No DB write.
        from soccer.models import Match
        m = Match.objects.get(stage=stage)
        assert m.scheduled_start is None
```

- [ ] **Step 2: Run the failing tests**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplacePost -v`
Expected: FAIL — POST currently delegates to GET; nothing happens, no redirect, no session stash.

- [ ] **Step 3: Implement the POST handler**

In `core/autoplace_views.py`, replace `StageAutoplaceView.post` with:

```python
    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        try:
            result = autoplace_stage(stage, mode="fill", actor=request.user)
        except ValueError as exc:
            ctx = self._context()
            ctx["error_message"] = str(exc)
            return render(request, self.template_name, ctx)
        request.session[_session_key(stage)] = (
            _AutoplaceReport.from_result(result).to_session()
        )
        if result.unplaced:
            messages.warning(
                request,
                f"Auto-placed {result.placed_count} match"
                f"{pluralize(result.placed_count, 'es')}; "
                f"{len(result.unplaced)} couldn't be placed.",
            )
        else:
            messages.success(
                request,
                f"Auto-placed {result.placed_count} match"
                f"{pluralize(result.placed_count, 'es')}.",
            )
        return redirect(
            "tournament:stage_autoplace_report",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=stage.pk,
        )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplacePost -v`
Expected: PASS — all three tests.

- [ ] **Step 5: Commit**

```bash
git add core/autoplace_views.py core/tests/test_autoplace_views.py
git commit -F - <<'EOF'
feat(core): #55 wire autoplace POST + session-stashed report

Previously the POST handler on StageAutoplaceView delegated to GET
as a placeholder; this commit calls autoplace_stage(mode='fill'),
stashes the report on the session, and redirects to the report
view.

- Run autoplace_stage on POST; catch only ValueError (the same
  posture as soccer.advance_views) so programming bugs still 500
- Stash _AutoplaceReport.from_result(...).to_session() under the
  per-stage session key; pop on the report view
- Use messages.success on a clean run, messages.warning when any
  matches couldn't be placed
- Tests cover the happy path, partial run with warning flash, and
  ValueError re-render with no DB write
EOF
```

---

### Task 9: Render the report template

**Files:**
- Create: `templates/stage/autoplace_report.html`
- Modify: `core/tests/test_autoplace_views.py` (report-view tests)

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_autoplace_views.py`:

```python
def _report_url(tournament, league, stage):
    return reverse(
        "tournament:stage_autoplace_report",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


@pytest.mark.django_db
class TestStageAutoplaceReportGet:
    def _login(self, client, host_user, tournament):
        client.force_login(host_user(tournament))

    def test_empty_state_when_no_payload(self, host_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        self._login(client, host_user, tournament)
        response = client.get(_report_url(tournament, league, stage))

        assert response.status_code == 200
        assert response.context["report"] is None
        assert b"No report yet" in response.content

    def test_payload_renders_and_is_popped(self, host_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        # Stash a payload directly.
        client.force_login(host_user(tournament))
        session = client.session
        session[f"autoplace_report_{stage.pk}"] = {
            "placed_count": 3,
            "unplaced": [
                {
                    "match_code": "F1",
                    "reason": "no_valid_slot",
                    "detail": {},
                },
                {
                    "match_code": "SF1",
                    "reason": "insufficient_referees",
                    "detail": {
                        "available": 0,
                        "required": 1,
                        "attempted_start_iso": "2026-04-25T14:00:00+02:00",
                        "attempted_venue_id": 7,
                    },
                },
            ],
        }
        session.save()

        response = client.get(_report_url(tournament, league, stage))

        assert response.status_code == 200
        report = response.context["report"]
        assert report.placed_count == 3
        assert len(report.unplaced) == 2
        assert b"F1" in response.content
        assert b"No valid venue + time slot" in response.content
        assert b"Not enough eligible referees" in response.content

        # Second GET shows empty state (payload popped).
        response2 = client.get(_report_url(tournament, league, stage))
        assert response2.context["report"] is None
```

- [ ] **Step 2: Run the failing tests**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplaceReportGet -v`
Expected: FAIL — the template doesn't exist yet, `TemplateDoesNotExist`.

- [ ] **Step 3: Create the template**

Create `templates/stage/autoplace_report.html`:

```django
{% extends "tournament/_base_tournament.html" %}

{% block topbar_crumbs_extra %}
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_list' slug=tournament.slug %}">Leagues</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:league_detail' slug=tournament.slug abbrev=league.abbrev %}">{{ league.abbrev }}</a>
  <span class="sep">/</span>
  <a href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">{{ stage.name }}</a>
  <span class="sep">/</span>
  <span class="cur">Auto-place · report</span>
{% endblock %}

{% block tournament_heading %}
  Auto-place report — {{ stage.name }}
{% endblock %}

{% block tournament_content %}
  <div class="panel">
    <div class="panel-head">
      <div class="panel-title">Last run</div>
    </div>

    {% if not report %}
      <div class="panel-empty">
        No report yet.
        <a href="{% url 'tournament:stage_autoplace_confirm' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Open the auto-place confirm page</a> to run.
      </div>
    {% else %}
      <div style="padding:12px 18px">
        Placed <strong>{{ report.placed_count }}</strong> match{{ report.placed_count|pluralize:"es" }}.
        {% if report.unplaced %}
          <strong>{{ report.unplaced|length }}</strong> couldn't be placed.
        {% endif %}
      </div>

      {% if report.unplaced %}
        <div class="panel-subhead" style="padding:0 18px">Unplaced matches</div>
        <table class="table table-sm">
          <thead>
            <tr><th>Match</th><th>Reason</th><th>Detail</th></tr>
          </thead>
          <tbody>
            {% for u in report.unplaced %}
              <tr>
                <td class="mono">{{ u.match_code }}</td>
                <td>{{ unplaced_reason_labels|default_if_none:""|dictsort:0|join:"" }}{# label resolved below #}{{ unplaced_reason_labels|get:u.reason }}</td>
                <td class="muted">
                  {% if u.reason == "insufficient_referees" %}
                    {{ u.detail.available }} of {{ u.detail.required }} needed at venue id {{ u.detail.attempted_venue_id }} · {{ u.detail.attempted_start_iso|slice:":16"|cut:"T" }}
                  {% endif %}
                </td>
              </tr>
            {% endfor %}
          </tbody>
        </table>
      {% endif %}

      <div style="padding:12px 18px">
        <a class="btn btn-outline-secondary"
           href="{% url 'tournament:entry_list' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Back to entries</a>
        <a class="btn btn-primary"
           href="{% url 'tournament:stage_autoplace_confirm' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">Run again</a>
      </div>
    {% endif %}
  </div>
{% endblock %}
```

**Important — Django template gotcha:** Django templates can't index a dict by a variable key with `dict[key]`. The line above uses `unplaced_reason_labels|get:u.reason` which requires a custom template filter. Two options:

- **Simpler:** resolve the label in the view, not the template. Add a `_format_unplaced_dict_row(u)` helper that returns `{"match_code": ..., "reason_label": ..., "detail_text": ...}` and have `_AutoplaceReport.unplaced` carry rows in that shape (label already resolved). Then the template just does `{{ u.reason_label }}`. **Use this approach.**

So instead, modify `_AutoplaceReport.from_result` to resolve the label up-front. Edit `core/autoplace_views.py`:

```python
@dataclass
class _AutoplaceReport:
    placed_count: int = 0
    unplaced: list[dict] = field(default_factory=list)

    @classmethod
    def from_result(cls, result: AutoplaceReport) -> "_AutoplaceReport":
        return cls(
            placed_count=result.placed_count,
            unplaced=[
                {
                    "match_code": u.match.code,
                    "reason": u.reason.value,
                    "reason_label": _UNPLACED_REASON_LABELS.get(
                        u.reason.value, u.reason.value
                    ),
                    "detail": dict(u.detail),
                }
                for u in result.unplaced
            ],
        )
```

And the test's hand-stashed payload needs `reason_label` too — update `test_payload_renders_and_is_popped` so the stash carries `"reason_label": "No valid venue + time slot"` and `"reason_label": "Not enough eligible referees"`.

Then simplify the template's unplaced row body to:

```django
<td>{{ u.reason_label }}</td>
<td class="muted">
  {% if u.reason == "insufficient_referees" %}
    {{ u.detail.available }} of {{ u.detail.required }} needed at venue id {{ u.detail.attempted_venue_id }} · {{ u.detail.attempted_start_iso|slice:":16"|cut:"T" }}
  {% endif %}
</td>
```

- [ ] **Step 4: Update the failing test to use the resolved-label payload**

Edit the `test_payload_renders_and_is_popped` test in step 1 — add `"reason_label": "No valid venue + time slot"` and `"reason_label": "Not enough eligible referees"` to the two `unplaced` dicts in `session[f"autoplace_report_{stage.pk}"]`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplaceReportGet -v`
Expected: PASS — both tests.

- [ ] **Step 6: Run the full view test file**

Run: `uv run pytest core/tests/test_autoplace_views.py -v`
Expected: PASS — all autoplace view tests.

- [ ] **Step 7: Commit**

```bash
git add templates/stage/autoplace_report.html core/autoplace_views.py core/tests/test_autoplace_views.py
git commit -F - <<'EOF'
feat(core): #55 render autoplace report template

Previously the report URL pointed at a not-yet-implemented template;
this commit renders the popped session payload as the unplaced
table + "Run again" link, mirroring the style of
templates/soccer/advance/report.html.

- Add templates/stage/autoplace_report.html with empty-state copy
  and an unplaced-matches table
- Resolve reason_label in _AutoplaceReport.from_result so the
  template doesn't need a custom dict-by-key filter
- Tests cover the empty state and a stashed payload (assert
  payload pops on first GET so a stale report can't bleed into a
  later visit)
EOF
```

---

### Task 10: Add permissions tests + reason-label completeness test

**Files:**
- Modify: `core/tests/test_autoplace_views.py`

- [ ] **Step 1: Add permission tests + label-completeness test**

Append to `core/tests/test_autoplace_views.py`:

```python
@pytest.mark.django_db
class TestStageAutoplacePermissions:
    """HostRequiredMixin: editor 403, viewer 404, anon login redirect."""

    def test_editor_gets_403_on_get(
        self, host_user, editor_user, client
    ):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(editor_user(tournament))
        assert client.get(_confirm_url(tournament, league, stage)).status_code == 403

    def test_editor_gets_403_on_post(self, editor_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(editor_user(tournament))
        assert client.post(_confirm_url(tournament, league, stage)).status_code == 403

    def test_viewer_gets_404(self, viewer_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(viewer_user(tournament))
        assert client.get(_confirm_url(tournament, league, stage)).status_code == 404

    def test_anon_redirected_to_login(self, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        response = client.get(_confirm_url(tournament, league, stage))
        assert response.status_code == 302
        assert "/login/" in response.url or "/accounts/login/" in response.url

    def test_report_requires_host(self, editor_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        client.force_login(editor_user(tournament))
        assert client.get(_report_url(tournament, league, stage)).status_code == 403


@pytest.mark.django_db
class TestUnplacedReasonLabelCompleteness:
    def test_every_enum_member_has_a_label(self):
        from core.autoplace_views import _UNPLACED_REASON_LABELS
        from soccer.scheduling import UnplacedReason

        for member in UnplacedReason:
            assert member.value in _UNPLACED_REASON_LABELS, (
                f"UnplacedReason.{member.name} has no entry in "
                f"_UNPLACED_REASON_LABELS — add one in core/autoplace_views.py."
            )
```

- [ ] **Step 2: Run the tests**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestStageAutoplacePermissions core/tests/test_autoplace_views.py::TestUnplacedReasonLabelCompleteness -v`
Expected: PASS — five permission tests + one completeness test.

- [ ] **Step 3: Commit**

```bash
git add core/tests/test_autoplace_views.py
git commit -F - <<'EOF'
test(core): #55 cover autoplace permissions + reason-label completeness

Pins HostRequiredMixin semantics for both autoplace views (editor
403, viewer 404, anon login redirect) and adds a meta-test that
every UnplacedReason enum member has a human-readable label, so
adding a new reason without a label fails CI loudly.
EOF
```

---

## Phase D — Entry list CTA + #53 flash replacement

### Task 11: Add `has_matches` context + CTA to entry list

**Files:**
- Modify: `core/stage_entry_views.py:170-182` (`StageEntryListView.get_context_data`)
- Modify: `templates/stage_entry/list.html:19-34` (actions block)
- Modify: `core/tests/test_autoplace_views.py` (CTA visibility test) OR `core/tests/test_stage_entry_views.py`

Look at where the entry-list view tests live: `grep -l "StageEntryListView\|stage_entry/list.html" core/tests/`. If a test file like `core/tests/test_stage_entry_views.py` exists, add the CTA test there; otherwise add it to `core/tests/test_autoplace_views.py` under `TestEntryListAutoplaceCTA`.

- [ ] **Step 1: Write the failing test**

Add to the appropriate test file:

```python
@pytest.mark.django_db
class TestEntryListAutoplaceCTA:
    """The 'Auto-place schedule' CTA appears only when the host can
    edit, the stage is frozen, and the stage has matches."""

    def _entry_list_url(self, tournament, league, stage):
        return reverse(
            "tournament:entry_list",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )

    def test_cta_visible_for_host_when_frozen_and_has_matches(
        self, host_user, client
    ):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        client.force_login(host_user(tournament))
        response = client.get(self._entry_list_url(tournament, league, stage))

        assert response.context["has_matches"] is True
        assert b"Auto-place schedule" in response.content

    def test_cta_hidden_when_no_matches(self, host_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        team = TeamFactory(league=league)
        stage.entries.create(team=team, frozen_at=datetime.datetime.now(tz=datetime.UTC))

        client.force_login(host_user(tournament))
        response = client.get(self._entry_list_url(tournament, league, stage))

        assert response.context["has_matches"] is False
        assert b"Auto-place schedule" not in response.content

    def test_cta_hidden_when_not_frozen(self, host_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        client.force_login(host_user(tournament))
        response = client.get(self._entry_list_url(tournament, league, stage))

        assert b"Auto-place schedule" not in response.content

    def test_cta_hidden_for_viewer(self, viewer_user, client):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        client.force_login(viewer_user(tournament))
        response = client.get(self._entry_list_url(tournament, league, stage))

        assert response.status_code == 200
        assert b"Auto-place schedule" not in response.content
```

- [ ] **Step 2: Run the failing tests**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestEntryListAutoplaceCTA -v`
Expected: FAIL — `has_matches` not in context; CTA absent.

- [ ] **Step 3: Add `has_matches` to view context**

Edit `core/stage_entry_views.py:170-182`. Inside `StageEntryListView.get_context_data`, after the `is_frozen` line, add:

```python
        ctx["has_matches"] = Match.objects.filter(stage=stage).exists()
```

Add the import at the top of the file: `from soccer.models import Match` (placed alongside the existing `core.models` imports).

- [ ] **Step 4: Add the CTA to the template**

Edit `templates/stage_entry/list.html` inside `{% block tournament_actions %}` (around line 19). After the existing `{% if can_edit and is_frozen %}` block for the Unfreeze button (line 30-33), add:

```django
  {% if can_edit and is_frozen and has_matches %}
    <a class="btn btn-primary"
       href="{% url 'tournament:stage_autoplace_confirm' slug=tournament.slug abbrev=league.abbrev pk=stage.pk %}">
      Auto-place schedule
    </a>
  {% endif %}
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest core/tests/test_autoplace_views.py::TestEntryListAutoplaceCTA -v`
Expected: PASS — all four tests.

- [ ] **Step 6: Commit**

```bash
git add core/stage_entry_views.py templates/stage_entry/list.html core/tests/test_autoplace_views.py
git commit -F - <<'EOF'
feat(core): #55 add 'Auto-place schedule' CTA to entry list

Previously the only path to the autoplace confirm page was a typed
URL; this commit wires a CTA on the stage entries page that shows
when the host can edit, the stage is frozen, and the stage has at
least one match.

- Add ctx['has_matches'] in StageEntryListView based on
  Match.objects.filter(stage=stage).exists()
- Add the CTA to the tournament_actions block of
  templates/stage_entry/list.html
- Tests cover: visible for host on a frozen stage with matches,
  hidden when not frozen / no matches, hidden for viewers
EOF
```

---

### Task 12: Replace #53's "(coming soon)" flash with a link

**Files:**
- Modify: `core/fixture_generation_views.py:18-39` (imports) and `:546-565` (POST flash)
- Modify: `core/tests/test_fixture_generation_views.py` (flash assertion)

- [ ] **Step 1: Inspect existing flash assertion**

Run: `uv run grep -n "coming soon\|Generated.*match" core/tests/test_fixture_generation_views.py | head -10`

Locate the assertion that checks the post-generate flash. It likely looks for `b"Next: auto-place the schedule (coming soon)"` or `b"coming soon"`. We'll update it to assert the link instead.

- [ ] **Step 2: Update the failing test**

In `core/tests/test_fixture_generation_views.py`, find the assertion that checks for `"coming soon"` in the response or messages — there should be 1-3 such places. Replace each with an assertion that the flash contains the autoplace confirm URL. Pattern:

```python
from django.urls import reverse

# ... inside the test that submits a successful generation ...

response = client.post(generate_url, follow=True)
expected_url = reverse(
    "tournament:stage_autoplace_confirm",
    kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
)
content = response.content.decode()
assert "(coming soon)" not in content
assert expected_url in content
assert "Auto-place the schedule" in content
```

- [ ] **Step 3: Run the test to verify it fails**

Run: `uv run pytest core/tests/test_fixture_generation_views.py -v -k "flash or coming or generate or post_happy"`
Expected: FAIL — the response still contains "(coming soon)" and not the URL.

- [ ] **Step 4: Update the flash in `core/fixture_generation_views.py`**

Edit `core/fixture_generation_views.py`. Add to the imports near the top (alongside the other `django.utils` imports — there are none yet, so place after `from django.template.defaultfilters import pluralize`):

```python
from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe
```

Replace the success flash in `StageGenerateFixturesView.post` (lines 555-558):

```python
        autoplace_url = reverse(
            "tournament:stage_autoplace_confirm",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": stage.pk,
            },
        )
        messages.success(
            request,
            mark_safe(
                f"Generated {match_count} match{pluralize(match_count, 'es')}. "
                f'<a href="{escape(autoplace_url)}">Auto-place the schedule.</a>'
            ),
        )
```

- [ ] **Step 5: Verify the messages template doesn't double-escape**

Run: `uv run grep -rn "messages\|message }}\|message|safe\|message|escape" templates/ | grep -i "message" | head -10`

If the messages template renders `{{ message }}` (auto-escapes safe strings as expected) we're fine. If it explicitly escapes (`{{ message|escape }}`), the link won't render — fall back to plain text:

```python
messages.success(
    request,
    f"Generated {match_count} match{pluralize(match_count, 'es')}. "
    f"Auto-place the schedule from the entries page.",
)
```

…and update the test assertion accordingly. **Default expectation: `mark_safe` works.**

- [ ] **Step 6: Run the test**

Run: `uv run pytest core/tests/test_fixture_generation_views.py -v`
Expected: PASS — every test green, including the updated flash assertion.

- [ ] **Step 7: Commit**

```bash
git add core/fixture_generation_views.py core/tests/test_fixture_generation_views.py
git commit -F - <<'EOF'
feat(core): #55 link autoplace from fixture-gen success flash

Previously the post-generate flash said "Next: auto-place the
schedule (coming soon)." — referencing a UI that hadn't shipped.
Now the autoplace confirm view exists, replace the parenthetical
with a real link so hosts can move from generation straight to
placement in one click.

- Build autoplace_url via reverse('tournament:stage_autoplace_confirm')
- Wrap the flash body in mark_safe so the anchor renders, with
  escape() defense on the URL even though reverse() output is
  already URL-safe
- Update test_fixture_generation_views to assert the link rather
  than the literal "(coming soon)" string
EOF
```

---

## Phase E — Final integration + sanity sweep

### Task 13: Run the full suite + manual smoke check

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest -x -q`
Expected: PASS — every test green. If anything fails, fix forward (don't bypass).

- [ ] **Step 2: Manual smoke check**

Start the dev server and click through the flow once:

```bash
uv run python manage.py runserver
```

Sequence to walk through:

1. Log in as a host.
2. Open a frozen stage with matches that has venue + ref availability.
3. Verify the entry-list page shows "Auto-place schedule" in the actions row.
4. Click the CTA → confirm page renders preconditions all-OK + the proposed-placements table.
5. Click "Auto-place" → redirected to the report page; placed_count visible.
6. Open the same confirm page again → the matches are already placed, so `pending_match_count == 0` and `can_run == False`. Sanity check that the Run button is disabled.
7. Verify the post-generation flash on a fresh stage (after running fixture-gen) shows the "Auto-place the schedule" link.

If any step misbehaves, file the discrepancy as a follow-up commit before declaring done.

- [ ] **Step 3: Final state check**

Run: `git status && git log --oneline origin/main..HEAD`
Expected: clean working tree; ~12 commits on top of main, all on the autoplace UI scope.

---

## Summary

This plan delivers issue #55 in 13 tasks across 5 phases:

- **A (1-3):** dry-run extraction in `soccer/scheduling.py` — the foundation everything else depends on.
- **B (4):** URL routing scaffolding.
- **C (5-10):** new view + view-model + templates + tests.
- **D (11-12):** entry-list CTA + replace #53's stub flash.
- **E (13):** full suite + manual smoke.

Each task TDD's its change with an explicit failing test → minimal implementation → passing test → commit cycle. Existing scheduling tests act as the safety net for the Phase-A refactor; new view tests pin permissions, preconditions, dry-run preview, POST behavior, session pop, and CTA gating.
