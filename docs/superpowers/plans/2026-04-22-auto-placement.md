# Auto-placement Algorithm Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the greedy, constraint-checking auto-placement algorithm from `docs/superpowers/specs/2026-04-22-auto-placement-design.md` (issue #26).

**Architecture:** One new flat module `soccer/scheduling.py` exposing four reusable primitives (`effective_match_duration`, `check_venue_slot`, `check_team_availability`, `check_referee_eligibility`), the internal sweep helper `_earliest_valid_start`, and the top-level `autoplace_stage(stage, *, n_referees_per_match, mode, actor)`. Collateral refactor in `soccer/models.py` removes `MatchReferee._DEFAULT_EFFECTIVE_DURATION` and routes `MatchReferee.clean()` branch 5 through the new shared resolver.

**Tech Stack:** Python 3.14, Django 6.0.x, pytest / pytest-django, factory-boy, `zoneinfo`, `django-auditlog`.

---

## File Structure

**Create:**
- `soccer/scheduling.py` — all primitives + `autoplace_stage`.
- `soccer/tests/test_scheduling.py` — test file for the new module.

**Modify:**
- `soccer/models.py:1376` — remove `_DEFAULT_EFFECTIVE_DURATION` constant.
- `soccer/models.py:1504-1525` — `MatchReferee.clean()` branch 5 calls `effective_match_duration(match)` instead of using the constant.

No migrations. No new models. No new admin or views.

---

## Task 1: Skeleton module + `effective_match_duration` + hoist `MatchReferee.clean`

**Files:**
- Create: `soccer/scheduling.py`
- Create: `soccer/tests/test_scheduling.py`
- Modify: `soccer/models.py` (remove constant, update clean branch 5)

- [ ] **Step 1: Create skeleton `soccer/scheduling.py` with docstring and imports**

Create the new file with only the module docstring and bare imports:

```python
"""Auto-placement algorithm for soccer matches (spec §9, issue #26).

See docs/superpowers/specs/2026-04-22-auto-placement-design.md.

Exposes four reusable primitives consumed by both the greedy auto-placer
and the future quick-edit / batch-shift UIs (#42):

- :func:`effective_match_duration`
- :func:`check_venue_slot`
- :func:`check_team_availability`
- :func:`check_referee_eligibility`

Plus the top-level :func:`autoplace_stage`. All DB-bound operations run
inside ``transaction.atomic`` with the locking posture pinned in
umbrella spec §10.5.

Known limitation: DST transitions inside a ``VenueAvailability`` window
resolve via ``zoneinfo`` defaults (``fold=0``). RCJ events rarely span
DST; see spec §12.
"""

from __future__ import annotations

import datetime
import enum
import zoneinfo
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from django.db import transaction

if TYPE_CHECKING:
    from django.contrib.auth import get_user_model

    from core.models import Stage, Venue
    from soccer.models import Match, Referee

    User = get_user_model()
```

- [ ] **Step 2: Write the failing test for `effective_match_duration`**

Add to `soccer/tests/test_scheduling.py`:

```python
"""Tests for soccer.scheduling (#26).

See docs/superpowers/specs/2026-04-22-auto-placement-design.md.
"""

import datetime

import pytest

from soccer import scheduling
from soccer.tests.factories import (
    MatchFactory,
    ScheduleTemplateFactory,
)


@pytest.mark.django_db
class TestEffectiveMatchDuration:
    def test_returns_match_duration_when_set(self):
        match = MatchFactory(duration=datetime.timedelta(minutes=17))
        assert scheduling.effective_match_duration(match) == datetime.timedelta(minutes=17)

    def test_falls_back_to_template_when_match_duration_null(self):
        match = MatchFactory(duration=None)
        template = match.stage.league.tournament.schedule_template
        template.default_match_duration = datetime.timedelta(minutes=30)
        template.save()
        match.refresh_from_db()
        assert scheduling.effective_match_duration(match) == datetime.timedelta(minutes=30)

    def test_returns_default_template_value_without_override(self):
        match = MatchFactory(duration=None)
        # Tournament auto-creates a ScheduleTemplate with 25-min default.
        assert scheduling.effective_match_duration(match) == datetime.timedelta(minutes=25)
```

- [ ] **Step 3: Run the tests to confirm they fail**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestEffectiveMatchDuration -v`
Expected: FAIL with `AttributeError: module 'soccer.scheduling' has no attribute 'effective_match_duration'`.

- [ ] **Step 4: Implement `effective_match_duration`**

Add to `soccer/scheduling.py`:

```python
def effective_match_duration(match: "Match") -> datetime.timedelta:
    """Resolve a match's effective duration.

    Chain (spec §9): ``match.duration`` → ``ScheduleTemplate
    .default_match_duration``. When #41 lands, a ``LeagueScheduleOverrides``
    check will slot in between. Both the scheduler and
    :meth:`MatchReferee.clean` consume this resolver so the two stay in
    lockstep when a host customizes the template.
    """
    if match.duration is not None:
        return match.duration
    return match.stage.league.tournament.schedule_template.default_match_duration
```

- [ ] **Step 5: Run the tests to confirm they pass**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestEffectiveMatchDuration -v`
Expected: 3 PASSED.

- [ ] **Step 6: Refactor `MatchReferee.clean` to use the new resolver**

In `soccer/models.py`, locate `MatchReferee.clean` (around line 1504) and replace:

```python
        effective_duration = (
            match.duration if match.duration is not None else self._DEFAULT_EFFECTIVE_DURATION
        )
```

with:

```python
        from soccer.scheduling import effective_match_duration

        effective_duration = effective_match_duration(match)
```

Then remove the class-level constant (around line 1376):

```python
    # 25-minute fallback matches ScheduleTemplate.default_match_duration
    # in spec §5.2. When ScheduleTemplate (#19) and
    # LeagueScheduleOverrides (#41) land, replace this constant with a
    # resolver that walks match.duration → league override → template.
    _DEFAULT_EFFECTIVE_DURATION = datetime.timedelta(minutes=25)
```

Delete the entire block. (The `datetime` import at module top stays — other classes use it.)

- [ ] **Step 7: Add regression test that custom template duration drives `MatchReferee.clean`**

Append to `soccer/tests/test_scheduling.py`:

```python
from django.core.exceptions import ValidationError

from core.tests.factories import TournamentFactory, LeagueFactory, StageFactory
from soccer.models import Match, MatchReferee
from soccer.tests.factories import (
    RefereeFactory,
    RefereeAvailabilityFactory,
    RefereeLeagueEligibilityFactory,
)


@pytest.mark.django_db
class TestMatchRefereeHonoursCustomDuration:
    """Regression for spec §9 collateral fix: MatchReferee.clean must
    use the shared resolver, not a hardcoded constant."""

    def test_custom_30min_template_rejects_25min_availability(self):
        import zoneinfo

        tournament = TournamentFactory()
        tournament.schedule_template.default_match_duration = datetime.timedelta(minutes=30)
        tournament.schedule_template.save()

        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        match = MatchFactory(
            stage=stage, scheduled_start=start, duration=None
        )  # duration=None → uses template

        referee = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=referee, league=league)
        # Window covers 25 min, not 30 min.
        RefereeAvailabilityFactory(
            referee=referee,
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=25),
        )

        mr = MatchReferee(match=match, referee=referee)
        with pytest.raises(ValidationError) as exc_info:
            mr.clean()
        # Error message includes the 30-min end, not 25-min.
        assert "availability window covering this match" in str(exc_info.value)
```

- [ ] **Step 8: Run the whole test file to confirm green**

Run: `uv run pytest soccer/tests/test_scheduling.py -v`
Expected: 4 PASSED.

- [ ] **Step 9: Run the existing MatchReferee test suite to confirm no regression**

Run: `uv run pytest soccer/tests/test_matchreferee_models.py -v`
Expected: all existing tests still PASS (the constant removal must not break the 25-min default path, which still holds because `ScheduleTemplate.default_match_duration` defaults to 25 min).

- [ ] **Step 10: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py soccer/models.py
git commit -F - <<'EOF'
feat(soccer): #26 add scheduling module + hoist duration resolver

Previously MatchReferee._DEFAULT_EFFECTIVE_DURATION was a hardcoded
25-minute constant, while the scheduler needed to read the tournament's
ScheduleTemplate.default_match_duration. Two call sites of the same
resolver would drift when a host customized the template. This commit
introduces the shared primitive.

- Add soccer/scheduling.py as the new flat module for auto-placement
  (spec §9). Initially exports only effective_match_duration.
- Replace MatchReferee.clean branch 5's constant lookup with a call
  to effective_match_duration. Remove the class-level constant.
- Regression test locks the new behavior: a custom 30-minute template
  rejects a 25-minute-covering RefereeAvailability, proving the clean
  check honours the template not the old constant.
EOF
```

---

## Task 2: Report types + `autoplace_stage` preconditions

**Files:**
- Modify: `soccer/scheduling.py`
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_scheduling.py`:

```python
from soccer.models import STAGE_TYPE_ROUND_ROBIN
from core.tests.factories import StageFactory


@pytest.mark.django_db
class TestAutoplacePreconditions:
    def test_raises_when_autoplace_disabled(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        t = stage.league.tournament
        t.schedule_template.autoplace_enabled = False
        t.schedule_template.save()

        with pytest.raises(ValueError, match="autoplace_enabled"):
            scheduling.autoplace_stage(stage)

    def test_raises_when_n_referees_below_one(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        with pytest.raises(ValueError, match="n_referees_per_match"):
            scheduling.autoplace_stage(stage, n_referees_per_match=0)

    def test_raises_when_stage_is_not_soccer(self):
        stage = StageFactory(league_app="not-soccer")
        with pytest.raises(ValueError, match="league_app"):
            scheduling.autoplace_stage(stage)


@pytest.mark.django_db
class TestReportTypes:
    def test_unplaced_reason_enum_values(self):
        assert scheduling.UnplacedReason.TEAMS_NOT_RESOLVED.value == "teams_not_resolved"
        assert scheduling.UnplacedReason.NO_VALID_SLOT.value == "no_valid_slot"
        assert scheduling.UnplacedReason.INSUFFICIENT_REFEREES.value == "insufficient_referees"

    def test_autoplace_report_is_composable(self):
        report = scheduling.AutoplaceReport(placed_count=0, unplaced=[])
        assert report.placed_count == 0
        assert report.unplaced == []
```

- [ ] **Step 2: Run tests to confirm they fail**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplacePreconditions soccer/tests/test_scheduling.py::TestReportTypes -v`
Expected: FAIL with `AttributeError: has no attribute 'autoplace_stage' / 'UnplacedReason' / 'AutoplaceReport'`.

- [ ] **Step 3: Add report types + `autoplace_stage` stub**

In `soccer/scheduling.py`, after `effective_match_duration`:

```python
class UnplacedReason(enum.Enum):
    TEAMS_NOT_RESOLVED = "teams_not_resolved"
    NO_VALID_SLOT = "no_valid_slot"
    INSUFFICIENT_REFEREES = "insufficient_referees"


@dataclass(frozen=True)
class Unplaced:
    """A single match the algorithm could not place. See spec §10 for
    the detail-schema-per-reason table."""

    match: "Match"
    reason: UnplacedReason
    detail: dict = field(default_factory=dict)


@dataclass
class AutoplaceReport:
    placed_count: int
    unplaced: list[Unplaced]


SOCCER_LEAGUE_APP = "soccer"


def autoplace_stage(
    stage: "Stage",
    *,
    n_referees_per_match: int = 1,
    mode: Literal["fill", "reset"] = "fill",
    actor: "User | None" = None,
) -> AutoplaceReport:
    """Greedy auto-placer for a stage's unscheduled matches.

    See spec §5 (algorithm), §7 (locking), §10 (report shape).
    """
    if n_referees_per_match < 1:
        raise ValueError(
            f"n_referees_per_match must be >= 1, got {n_referees_per_match}"
        )
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    if not stage.league.tournament.schedule_template.autoplace_enabled:
        raise ValueError(
            "autoplace_enabled is False for this tournament's schedule template"
        )

    raise NotImplementedError("autoplace_stage body lands in later tasks")
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py -v -k "Preconditions or ReportTypes"`
Expected: 5 PASSED.

- [ ] **Step 5: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -m "feat(soccer): #26 add report types + autoplace_stage preconditions

Adds the UnplacedReason enum, Unplaced / AutoplaceReport dataclasses
per spec §10, and the outer autoplace_stage signature with three
precondition checks (n_referees_per_match >= 1, soccer league app,
autoplace_enabled). Body still raises NotImplementedError — landed in
subsequent tasks."
```

---

## Task 3: `_earliest_valid_start` helper

**Files:**
- Modify: `soccer/scheduling.py`
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_scheduling.py`:

```python
import zoneinfo


def _dt(h, m=0):
    """Aware datetime at the given hour/minute on 2026-05-01 in UTC."""
    return datetime.datetime(2026, 5, 1, h, m, tzinfo=datetime.timezone.utc)


class TestEarliestValidStart:
    """Pure-function tests. No DB. Spec §5.3 step 3 pseudocode."""

    def test_empty_window_returns_window_start(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9)

    def test_window_too_short_returns_none(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(9, 20),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got is None

    def test_venue_blocker_pushes_start_past_block_plus_break(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[(_dt(9), _dt(9, 25))],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9, 30)  # 9:25 end + 5-min break

    def test_team_blocker_uses_bare_interval_no_break(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[],
            team_occupancy_combined=[(_dt(9), _dt(9, 25))],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9, 25)  # no break padding for teams

    def test_both_blockers_interact(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[(_dt(9), _dt(9, 25))],  # forces >= 9:30
            team_occupancy_combined=[(_dt(9, 30), _dt(10))],   # forces >= 10:00
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(10)

    def test_returns_none_when_no_fit_before_window_end(self):
        # Venue busy most of the window; the tail is < duration.
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(9, 50),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[(_dt(9), _dt(9, 25))],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        # 9:25 + 5 = 9:30; 9:30 + 25 = 9:55 > 9:50 → None.
        assert got is None

    def test_symmetric_venue_check_rejects_start_that_runs_into_later_block(self):
        # Venue blocker starts at 9:10; a 9:00 start of 25 min would
        # overlap [9:00, 9:25]-ish? Actually venue blocker at 9:10-9:35
        # means start must satisfy start+25+5 <= 9:10 → start <= 8:40,
        # OR start >= 9:40. Earliest is 9:40.
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(11),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[(_dt(9, 10), _dt(9, 35))],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9, 40)

    def test_rounds_start_up_to_whole_minute(self):
        # Push window_start to a sub-minute moment.
        weird_start = _dt(9).replace(second=13, microsecond=456000)
        got = scheduling._earliest_valid_start(
            window_start=weird_start,
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9, 1)  # rounded up to :01:00

    def test_ordering_of_blockers_does_not_matter(self):
        # Same blockers, different list order → same result.
        venue_a = [(_dt(9), _dt(9, 25)), (_dt(10), _dt(10, 25))]
        venue_b = list(reversed(venue_a))
        kwargs = dict(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        got_a = scheduling._earliest_valid_start(venue_occupancy_in_window=venue_a, **kwargs)
        got_b = scheduling._earliest_valid_start(venue_occupancy_in_window=venue_b, **kwargs)
        assert got_a == got_b
```

- [ ] **Step 2: Run tests to confirm they fail**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestEarliestValidStart -v`
Expected: FAIL with `AttributeError: module has no attribute '_earliest_valid_start'`.

- [ ] **Step 3: Implement `_earliest_valid_start`**

Add to `soccer/scheduling.py`:

```python
def _round_up_to_minute(dt: datetime.datetime) -> datetime.datetime:
    """Round an aware datetime up to the next whole minute.

    If already whole-minute (second == microsecond == 0), return unchanged.
    """
    if dt.second == 0 and dt.microsecond == 0:
        return dt
    return dt.replace(second=0, microsecond=0) + datetime.timedelta(minutes=1)


def _earliest_valid_start(
    *,
    window_start: datetime.datetime,
    window_end: datetime.datetime,
    duration: datetime.timedelta,
    venue_occupancy_in_window: list[tuple[datetime.datetime, datetime.datetime]],
    team_occupancy_combined: list[tuple[datetime.datetime, datetime.datetime]],
    break_between_matches: datetime.timedelta,
) -> datetime.datetime | None:
    """Return the earliest aware datetime S in this window such that:

    - ``S >= window_start`` and ``S + duration <= window_end``;
    - for every ``(vs, ve)`` in ``venue_occupancy_in_window``:
      ``S >= ve + break`` OR ``S + duration + break <= vs``;
    - for every ``(ts, te)`` in ``team_occupancy_combined``:
      ``S >= te`` OR ``S + duration <= ts``.

    Returns ``None`` if no such S exists. Rounds the returned start up
    to the next whole minute (spec §5.3 pseudocode).
    """
    start = window_start
    while start + duration <= window_end:
        conflict_end: datetime.datetime | None = None
        for vs, ve in venue_occupancy_in_window:
            if start + duration + break_between_matches <= vs:
                continue
            if start >= ve + break_between_matches:
                continue
            cand = ve + break_between_matches
            conflict_end = cand if conflict_end is None else max(conflict_end, cand)
        for ts, te in team_occupancy_combined:
            if start + duration <= ts:
                continue
            if start >= te:
                continue
            conflict_end = te if conflict_end is None else max(conflict_end, te)
        if conflict_end is None:
            rounded = _round_up_to_minute(start)
            # Rounding may push us past window_end; re-check.
            if rounded + duration <= window_end:
                return rounded
            return None
        start = conflict_end
    return None
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestEarliestValidStart -v`
Expected: 9 PASSED.

- [ ] **Step 5: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -m "feat(soccer): #26 implement _earliest_valid_start sweep

Pure-function helper that sweeps a venue availability window and
returns the earliest whole-minute start where a match of the given
duration fits, honouring both venue occupancy (with break padding)
and team occupancy (bare interval). Mirrors the pseudocode in spec
§5.3 step 3 verbatim.

Round-up-to-minute is applied post-sweep and re-checks against the
window end so a rounded start that would overflow yields None."
```

---

## Task 4: `check_venue_slot` primitive

**Files:**
- Modify: `soccer/scheduling.py`
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_scheduling.py`:

```python
class TestCheckVenueSlot:
    """Pure-function tests. Spec §6b."""

    def test_ok_when_inside_window_and_no_occupancy(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],  # universal
            start=_dt(9),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is True
        assert result.reason is None

    def test_rejects_when_start_outside_any_window(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(13),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "outside_window"

    def test_rejects_when_match_end_exceeds_window(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(11, 40),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "outside_window"  # 11:40 + 25 = 12:05 > 12:00

    def test_rejects_on_venue_occupancy_overlap(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(9, 10),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[(_dt(9), _dt(9, 25))],  # blocks 9:10
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "venue_occupied"

    def test_rejects_on_break_violation_after_prior_match(self):
        # Prior match ends at 9:25; break is 5 min; must start >= 9:30.
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(9, 27),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[(_dt(9), _dt(9, 25))],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "venue_occupied"

    def test_accepts_exactly_on_break_boundary(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(9, 30),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[(_dt(9), _dt(9, 25))],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is True

    def test_rejects_when_league_filter_excludes_match_league(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=7,
            venue_league_ids=[1, 2, 3],  # league 7 not in list
            start=_dt(9),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "league_mismatch"

    def test_accepts_when_venue_leagues_empty_universal(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=7,
            venue_league_ids=[],  # universal
            start=_dt(9),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is True
```

- [ ] **Step 2: Run tests to confirm they fail**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestCheckVenueSlot -v`
Expected: FAIL.

- [ ] **Step 3: Implement `check_venue_slot` and its result type**

Add to `soccer/scheduling.py`:

```python
@dataclass(frozen=True)
class SlotCheckResult:
    """Return type for the reusable slot-check primitives.

    ``ok`` is True on pass. ``reason`` is one of a small set of string
    codes on fail — never a free-form message. UI consumers map the
    code to display text. See spec §6b.
    """

    ok: bool
    reason: str | None = None


def check_venue_slot(
    *,
    match_duration: datetime.timedelta,
    match_league_id: int,
    venue_league_ids: list[int],
    start: datetime.datetime,
    availability_windows: list[tuple[datetime.datetime, datetime.datetime]],
    venue_occupancy: list[tuple[datetime.datetime, datetime.datetime]],
    break_between_matches: datetime.timedelta,
) -> SlotCheckResult:
    """Check whether ``start`` on this venue is a legal slot for a match
    of ``match_duration``.

    Enforces umbrella spec §9.2 bullets 1 (window), 2 (venue overlap +
    break), 4 (venue league filter; empty ``venue_league_ids`` means
    universal). Does NOT check team overlap — use
    :func:`check_team_availability` for that.
    """
    if venue_league_ids and match_league_id not in venue_league_ids:
        return SlotCheckResult(ok=False, reason="league_mismatch")

    end = start + match_duration
    in_window = any(
        ws <= start and end <= we for ws, we in availability_windows
    )
    if not in_window:
        return SlotCheckResult(ok=False, reason="outside_window")

    for vs, ve in venue_occupancy:
        if end + break_between_matches <= vs:
            continue
        if start >= ve + break_between_matches:
            continue
        return SlotCheckResult(ok=False, reason="venue_occupied")

    return SlotCheckResult(ok=True)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestCheckVenueSlot -v`
Expected: 8 PASSED.

- [ ] **Step 5: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -m "feat(soccer): #26 add check_venue_slot primitive

Checks umbrella spec §9.2 bullets 1, 2, 4 for a proposed (venue,
start). Pure function, no DB. Returns a structured SlotCheckResult
with ok + reason code so #42's quick-edit and batch-shift UIs can
compose it without string parsing."
```

---

## Task 5: `check_team_availability` primitive

**Files:**
- Modify: `soccer/scheduling.py`
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
class TestCheckTeamAvailability:
    def test_ok_when_both_teams_free(self):
        result = scheduling.check_team_availability(
            match_duration=datetime.timedelta(minutes=25),
            start=_dt(9),
            home_team_occupancy=[],
            away_team_occupancy=[],
        )
        assert result.ok is True

    def test_rejects_on_home_team_overlap(self):
        result = scheduling.check_team_availability(
            match_duration=datetime.timedelta(minutes=25),
            start=_dt(9),
            home_team_occupancy=[(_dt(9), _dt(9, 25))],
            away_team_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "home_team_overlap"

    def test_rejects_on_away_team_overlap(self):
        result = scheduling.check_team_availability(
            match_duration=datetime.timedelta(minutes=25),
            start=_dt(9),
            home_team_occupancy=[],
            away_team_occupancy=[(_dt(9, 10), _dt(9, 35))],
        )
        assert result.ok is False
        assert result.reason == "away_team_overlap"

    def test_accepts_back_to_back_no_break(self):
        # Team overlap uses BARE interval, no break padding.
        result = scheduling.check_team_availability(
            match_duration=datetime.timedelta(minutes=25),
            start=_dt(9, 25),
            home_team_occupancy=[(_dt(9), _dt(9, 25))],
            away_team_occupancy=[],
        )
        assert result.ok is True  # touches but does not overlap
```

- [ ] **Step 2: Run tests to confirm they fail**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestCheckTeamAvailability -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

Add to `soccer/scheduling.py`:

```python
def check_team_availability(
    *,
    match_duration: datetime.timedelta,
    start: datetime.datetime,
    home_team_occupancy: list[tuple[datetime.datetime, datetime.datetime]],
    away_team_occupancy: list[tuple[datetime.datetime, datetime.datetime]],
) -> SlotCheckResult:
    """Check whether both teams are free during ``[start, start + match_duration]``.

    Spec §5.3 step 5: team overlap uses the bare game interval, NOT the
    break-padded venue interval. Umbrella §9.6 excludes "rest between a
    team's matches" as a hard constraint.
    """
    end = start + match_duration
    for ts, te in home_team_occupancy:
        if end <= ts or start >= te:
            continue
        return SlotCheckResult(ok=False, reason="home_team_overlap")
    for ts, te in away_team_occupancy:
        if end <= ts or start >= te:
            continue
        return SlotCheckResult(ok=False, reason="away_team_overlap")
    return SlotCheckResult(ok=True)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestCheckTeamAvailability -v`
Expected: 4 PASSED.

- [ ] **Step 5: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -m "feat(soccer): #26 add check_team_availability primitive

Pure function that checks whether home and away teams are both free
for [start, start+duration]. Bare interval semantics (no break
padding), per spec §5.3 reconciliation of umbrella §9.2 vs §9.6."
```

---

## Task 6: `check_referee_eligibility` primitive

**Files:**
- Modify: `soccer/scheduling.py`
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
from soccer.tests.factories import (
    RefereeTeamConflictFactory,
    VenueFactory,
    VenueAvailabilityFactory,
)
from core.tests.factories import TeamFactory


@pytest.mark.django_db
class TestCheckRefereeEligibility:
    """DB-bound tests: the primitive walks referee relations."""

    def _fresh_tournament_league_stage(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        return tournament, league, stage

    def _scheduled_match(self, stage, **kwargs):
        tournament = stage.league.tournament
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        start = kwargs.pop(
            "scheduled_start",
            datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz),
        )
        return MatchFactory(
            stage=stage,
            scheduled_start=start,
            duration=datetime.timedelta(minutes=25),
            **kwargs,
        )

    def _eligible_referee(self, tournament, league, match_start, match_end):
        referee = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=referee, league=league)
        RefereeAvailabilityFactory(
            referee=referee,
            starts_at=match_start - datetime.timedelta(hours=1),
            ends_at=match_end + datetime.timedelta(hours=1),
        )
        return referee

    def test_ok_for_fully_eligible_referee(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = self._eligible_referee(tournament, league, match.scheduled_start, end)

        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is True

    def test_rejects_inactive_referee(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = self._eligible_referee(tournament, league, match.scheduled_start, end)
        ref.active = False
        ref.save()

        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "inactive"

    def test_rejects_missing_league_eligibility(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        ref = RefereeFactory(tournament=tournament)  # no league eligibility
        # Give covering availability so we isolate the league failure.
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=match.scheduled_start - datetime.timedelta(hours=1),
            ends_at=match.scheduled_start + datetime.timedelta(hours=1),
        )
        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "league_not_eligible"

    def test_rejects_missing_availability_window(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        # No RefereeAvailability.
        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "no_availability"

    def test_rejects_team_conflict(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = self._eligible_referee(tournament, league, match.scheduled_start, end)
        RefereeTeamConflictFactory(referee=ref, team=match.home_team)

        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "team_conflict"

    def test_rejects_when_already_booked_overlapping(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = self._eligible_referee(tournament, league, match.scheduled_start, end)
        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[(match.scheduled_start, end)],
        )
        assert result.ok is False
        assert result.reason == "double_booked"
```

- [ ] **Step 2: Run tests to confirm they fail**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestCheckRefereeEligibility -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

Add to `soccer/scheduling.py`:

```python
def check_referee_eligibility(
    *,
    referee: "Referee",
    match: "Match",
    start: datetime.datetime,
    match_duration: datetime.timedelta,
    ref_occupancy: list[tuple[datetime.datetime, datetime.datetime]],
) -> SlotCheckResult:
    """Mirror of every ``MatchReferee.clean`` branch except the two
    (match scheduled / not bye) that are structurally guaranteed by
    callers of this primitive.

    Reason codes: ``inactive``, ``league_not_eligible``,
    ``no_availability``, ``team_conflict``, ``double_booked``.
    """
    if not referee.active:
        return SlotCheckResult(ok=False, reason="inactive")

    # Branch 6: league eligibility.
    if not referee.league_eligibilities.filter(league_id=match.stage.league_id).exists():
        return SlotCheckResult(ok=False, reason="league_not_eligible")

    # Branch 5: availability window covers [start, end].
    end = start + match_duration
    if not referee.availability.filter(
        starts_at__lte=start, ends_at__gte=end
    ).exists():
        return SlotCheckResult(ok=False, reason="no_availability")

    # Branch 7: team conflicts.
    team_ids = [tid for tid in (match.home_team_id, match.away_team_id) if tid is not None]
    if team_ids and referee.conflicts.filter(team_id__in=team_ids).exists():
        return SlotCheckResult(ok=False, reason="team_conflict")

    for rs, re_ in ref_occupancy:
        if end <= rs or start >= re_:
            continue
        return SlotCheckResult(ok=False, reason="double_booked")

    return SlotCheckResult(ok=True)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestCheckRefereeEligibility -v`
Expected: 6 PASSED.

- [ ] **Step 5: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -m "feat(soccer): #26 add check_referee_eligibility primitive

Mirrors MatchReferee.clean branches 3, 5, 6, 7 (active, availability,
league eligibility, team conflict) plus an in-memory double-book
check. Structured reason codes so the UI can style / pluralize
without string parsing. Branches 1 (match scheduled) and 2 (not bye)
are structurally guaranteed by callers and excluded."
```

---

## Task 7: Greedy loop wiring — preload + per-match placement

**Files:**
- Modify: `soccer/scheduling.py`
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the failing integration test (happy path)**

Append to `soccer/tests/test_scheduling.py`:

```python
from core.models import StageEntry
from core.tests.factories import VenueFactory as CoreVenueFactory, StageEntryFactory
from soccer.models import MatchReferee


@pytest.mark.django_db
class TestAutoplaceHappyPath:
    def test_places_three_matches_on_two_venues_with_two_refs(self):
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        # Two venues, each with a 9:00-12:00 window.
        v1 = CoreVenueFactory(tournament=tournament, name="Field 1")
        v2 = CoreVenueFactory(tournament=tournament, name="Field 2")
        VenueAvailabilityFactory(venue=v1, date=tournament.start_date,
                                 starts_at=datetime.time(9, 0),
                                 ends_at=datetime.time(12, 0))
        VenueAvailabilityFactory(venue=v2, date=tournament.start_date,
                                 starts_at=datetime.time(9, 0),
                                 ends_at=datetime.time(12, 0))

        # Two refs, both eligible and covering the window.
        refs = []
        for _ in range(2):
            ref = RefereeFactory(tournament=tournament)
            RefereeLeagueEligibilityFactory(referee=ref, league=league)
            RefereeAvailabilityFactory(
                referee=ref,
                starts_at=day_start - datetime.timedelta(hours=1),
                ends_at=day_start + datetime.timedelta(hours=5),
            )
            refs.append(ref)

        # Three teams, three matches, all SCHEDULED + unplaced.
        teams = [TeamFactory(league=league) for _ in range(3)]
        matches = []
        for i, (home, away) in enumerate([(0, 1), (0, 2), (1, 2)]):
            m = MatchFactory(
                stage=stage,
                sequence=i + 1,
                home_team=teams[home],
                away_team=teams[away],
                scheduled_start=None,
                venue=None,
                duration=datetime.timedelta(minutes=25),
            )
            matches.append(m)

        report = scheduling.autoplace_stage(stage)

        assert report.placed_count == 3
        assert report.unplaced == []
        for m in matches:
            m.refresh_from_db()
            assert m.scheduled_start is not None
            assert m.venue is not None
            assert MatchReferee.objects.filter(match=m).count() == 1
```

- [ ] **Step 2: Run test to confirm it fails**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplaceHappyPath -v`
Expected: FAIL with `NotImplementedError`.

- [ ] **Step 3: Implement the preload + fill loop**

Replace the `raise NotImplementedError(...)` in `autoplace_stage` with the full body. Add these helpers above `autoplace_stage`:

```python
def _window_to_aware(
    date: datetime.date,
    time_of_day: datetime.time,
    tz: zoneinfo.ZoneInfo,
) -> datetime.datetime:
    """Combine a ``VenueAvailability`` date + naive time in the
    tournament's timezone into an aware datetime. DST caveat in module
    docstring."""
    return datetime.datetime.combine(date, time_of_day, tzinfo=tz)


def _build_preload(stage):
    """Gather all tournament-wide state the fill loop needs. One pass
    per collection; all querysets pre-fetched."""
    from soccer.models import (
        Match,
        MatchReferee,
        Referee,
        VenueAvailability,
    )

    tournament = stage.league.tournament
    template = tournament.schedule_template
    tz = zoneinfo.ZoneInfo(tournament.timezone)

    eligible_venues = []
    for v in tournament.venues.prefetch_related("leagues", "availability"):
        league_ids = [lg.id for lg in v.leagues.all()]
        if league_ids and stage.league_id not in league_ids:
            continue
        windows = [
            (
                _window_to_aware(va.date, va.starts_at, tz),
                _window_to_aware(va.date, va.ends_at, tz),
            )
            for va in v.availability.all()
        ]
        eligible_venues.append((v, league_ids, windows))

    # Tournament-wide match occupancy.
    scheduled_matches = Match.objects.filter(
        stage__league__tournament=tournament,
        scheduled_start__isnull=False,
        venue__isnull=False,
    ).select_related("stage")
    venue_occupancy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]] = {}
    team_occupancy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]] = {}
    for m in scheduled_matches:
        end = m.scheduled_start + effective_match_duration(m)
        venue_occupancy.setdefault(m.venue_id, []).append((m.scheduled_start, end))
        for tid in (m.home_team_id, m.away_team_id):
            if tid is not None:
                team_occupancy.setdefault(tid, []).append((m.scheduled_start, end))

    # Tournament-wide ref occupancy + match count.
    ref_occupancy: dict[int, list[tuple[datetime.datetime, datetime.datetime]]] = {}
    ref_match_count: dict[int, int] = {}
    existing_assignments = MatchReferee.objects.filter(
        match__stage__league__tournament=tournament,
        match__scheduled_start__isnull=False,
    ).select_related("match")
    for mr in existing_assignments:
        end = mr.match.scheduled_start + effective_match_duration(mr.match)
        ref_occupancy.setdefault(mr.referee_id, []).append((mr.match.scheduled_start, end))
        ref_match_count[mr.referee_id] = ref_match_count.get(mr.referee_id, 0) + 1

    active_referees = list(
        Referee.objects.filter(tournament=tournament, active=True)
    )

    return {
        "tournament": tournament,
        "template": template,
        "tz": tz,
        "eligible_venues": eligible_venues,
        "venue_occupancy": venue_occupancy,
        "team_occupancy": team_occupancy,
        "ref_occupancy": ref_occupancy,
        "ref_match_count": ref_match_count,
        "active_referees": active_referees,
    }


def _iter_candidates_for_match(match, state):
    """Yield (start, venue) candidate tuples across all eligible venues,
    sorted by (start, venue.pk). Uses _earliest_valid_start per window."""
    duration = effective_match_duration(match)
    break_ = state["template"].break_between_matches
    home_occ = state["team_occupancy"].get(match.home_team_id, [])
    away_occ = state["team_occupancy"].get(match.away_team_id, [])
    team_combined = home_occ + away_occ

    candidates = []
    for venue, _league_ids, windows in state["eligible_venues"]:
        for ws, we in windows:
            in_window_venue = [
                (vs, ve)
                for vs, ve in state["venue_occupancy"].get(venue.id, [])
                if ve > ws and vs < we
            ]
            in_window_team = [
                (ts, te) for ts, te in team_combined if te > ws and ts < we
            ]
            start = _earliest_valid_start(
                window_start=ws,
                window_end=we,
                duration=duration,
                venue_occupancy_in_window=in_window_venue,
                team_occupancy_combined=in_window_team,
                break_between_matches=break_,
            )
            if start is not None:
                candidates.append((start, venue))
    candidates.sort(key=lambda c: (c[0], c[1].pk))
    return candidates


def _pick_referees(
    match,
    start,
    state,
    n_referees_per_match,
):
    """Return a list of (referee, role) pairs, up to n_referees_per_match.

    Sort key: (ref_match_count asc, position nulls_last, last_name,
    first_name, id). Role: first=MAIN, rest=ASSISTANT. (No RESERVE —
    operators curate reserves.)
    """
    from soccer.models import MatchReferee

    duration = effective_match_duration(match)
    eligible = []
    for ref in state["active_referees"]:
        result = check_referee_eligibility(
            referee=ref,
            match=match,
            start=start,
            match_duration=duration,
            ref_occupancy=state["ref_occupancy"].get(ref.id, []),
        )
        if result.ok:
            eligible.append(ref)

    eligible.sort(
        key=lambda r: (
            state["ref_match_count"].get(r.id, 0),
            1 if r.position is None else 0,
            r.position if r.position is not None else 0,
            r.last_name,
            r.first_name,
            r.id,
        )
    )
    picks = eligible[:n_referees_per_match]
    assignments = []
    for i, ref in enumerate(picks):
        role = MatchReferee.Role.MAIN if i == 0 else MatchReferee.Role.ASSISTANT
        assignments.append((ref, role))
    return assignments


def _place_match(match, start, venue, assignments, state):
    """Persist a single placement decision + update in-memory state."""
    from soccer.models import MatchReferee

    duration = effective_match_duration(match)
    end = start + duration

    match.scheduled_start = start
    match.venue = venue
    match.save(update_fields=["scheduled_start", "venue"])

    MatchReferee.objects.bulk_create(
        [MatchReferee(match=match, referee=ref, role=role) for ref, role in assignments]
    )

    state["venue_occupancy"].setdefault(venue.id, []).append((start, end))
    for tid in (match.home_team_id, match.away_team_id):
        if tid is not None:
            state["team_occupancy"].setdefault(tid, []).append((start, end))
    for ref, _role in assignments:
        state["ref_occupancy"].setdefault(ref.id, []).append((start, end))
        state["ref_match_count"][ref.id] = state["ref_match_count"].get(ref.id, 0) + 1
```

Replace the body of `autoplace_stage` (remove the `NotImplementedError` line) with the full loop:

```python
    from soccer.models import Match

    state = _build_preload(stage)
    unplaced: list[Unplaced] = []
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
        if match.home_team_id is None or match.away_team_id is None:
            unplaced.append(
                Unplaced(match=match, reason=UnplacedReason.TEAMS_NOT_RESOLVED, detail={})
            )
            continue

        candidates = _iter_candidates_for_match(match, state)
        if not candidates:
            unplaced.append(
                Unplaced(match=match, reason=UnplacedReason.NO_VALID_SLOT, detail={})
            )
            continue

        start, venue = candidates[0]
        assignments = _pick_referees(match, start, state, n_referees_per_match)
        if len(assignments) < n_referees_per_match:
            unplaced.append(
                Unplaced(
                    match=match,
                    reason=UnplacedReason.INSUFFICIENT_REFEREES,
                    detail={
                        "available": len(assignments),
                        "required": n_referees_per_match,
                        "attempted_start_iso": start.isoformat(),
                        "attempted_venue_id": venue.id,
                    },
                )
            )
            continue

        _place_match(match, start, venue, assignments, state)
        placed_count += 1

    return AutoplaceReport(placed_count=placed_count, unplaced=unplaced)
```

- [ ] **Step 4: Run the happy-path test**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplaceHappyPath -v`
Expected: PASS.

- [ ] **Step 5: Run the whole test file to confirm nothing regressed**

Run: `uv run pytest soccer/tests/test_scheduling.py -v`
Expected: all prior tests still PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -m "feat(soccer): #26 implement greedy fill loop

autoplace_stage now walks unscheduled matches in sequence order,
builds tournament-wide occupancy from one preload pass, and places
each match into the earliest valid (venue, start) slot that passes
both venue + team checks (via _earliest_valid_start). Referee
selection uses the check_referee_eligibility primitive with
(match-count, position, name, id) ordering. Persistence uses
Match.save(update_fields) + MatchReferee.objects.bulk_create — the
sanctioned escape hatch per soccer/models.py:1577.

Happy-path integration test places three round-robin matches across
two venues with two referees, verifies every match is written with
scheduled_start / venue / one MatchReferee row."
```

---

## Task 8: Unplaced-reason branch coverage

**Files:**
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write tests for each unplaced reason**

Append:

```python
@pytest.mark.django_db
class TestAutoplaceUnplacedReasons:
    def _setup_minimal(self):
        """Returns (tournament, league, stage, venue, ref) with one
        9:00-12:00 window on the venue and a fully-eligible ref."""
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )

        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        return tournament, league, stage, venue, ref, day_start

    def test_teams_not_resolved(self):
        _, league, stage, _venue, _ref, _day_start = self._setup_minimal()
        team = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage, sequence=1,
            home_team=team,
            away_team=None,  # placeholder
            home_placeholder="",
            away_placeholder="Winner of QF1",
            scheduled_start=None, venue=None,
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        assert len(report.unplaced) == 1
        u = report.unplaced[0]
        assert u.match == match
        assert u.reason == scheduling.UnplacedReason.TEAMS_NOT_RESOLVED
        assert u.detail == {}

    def test_no_valid_slot_when_window_too_short(self):
        tournament, league, stage, _venue, _ref, _ds = self._setup_minimal()
        # Override: swap the 3-hour window for a 10-minute one.
        from soccer.models import VenueAvailability
        VenueAvailability.objects.filter(venue__tournament=tournament).delete()
        VenueAvailabilityFactory(
            venue=_venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(9, 10),
        )
        team_a = TeamFactory(league=league)
        team_b = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage, sequence=1,
            home_team=team_a, away_team=team_b,
            scheduled_start=None, venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        assert report.unplaced[0].reason == scheduling.UnplacedReason.NO_VALID_SLOT
        assert report.unplaced[0].detail == {}

    def test_insufficient_referees(self):
        tournament, league, stage, venue, ref, day_start = self._setup_minimal()
        # Remove the ref's league eligibility so no refs are eligible.
        ref.league_eligibilities.all().delete()
        team_a = TeamFactory(league=league)
        team_b = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage, sequence=1,
            home_team=team_a, away_team=team_b,
            scheduled_start=None, venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        u = report.unplaced[0]
        assert u.reason == scheduling.UnplacedReason.INSUFFICIENT_REFEREES
        assert u.detail["available"] == 0
        assert u.detail["required"] == 1
        assert u.detail["attempted_venue_id"] == venue.id
        assert "attempted_start_iso" in u.detail
        # Match was NOT persisted at the attempted slot.
        match.refresh_from_db()
        assert match.scheduled_start is None
        assert match.venue is None
```

- [ ] **Step 2: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplaceUnplacedReasons -v`
Expected: 3 PASSED.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_scheduling.py
git commit -m "test(soccer): #26 cover every UnplacedReason branch

Three focused tests lock the three reason branches: TEAMS_NOT_RESOLVED
(placeholder away team), NO_VALID_SLOT (venue window shorter than
match duration), INSUFFICIENT_REFEREES (no eligible refs, attempted
slot recorded in detail). The INSUFFICIENT_REFEREES test also pins
the 'match not persisted at attempted slot' invariant."
```

---

## Task 9: Team-overlap sweep regression + venue league filter + break respected + bye skip

**Files:**
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write tests for the sweep semantics and filters**

Append:

```python
@pytest.mark.django_db
class TestAutoplaceSlotSweep:
    def test_sweeps_past_team_blocker_to_find_later_slot(self):
        """Regression for codex finding #1: earliest slot on venue
        conflicts with one team's other match, but a later slot in the
        same window is free. Match must be placed at the later slot."""
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage_a = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        stage_b = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=2)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage_a, rr_legs=1)
        SoccerStageConfig.objects.create(stage=stage_b, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        team_a = TeamFactory(league=league)
        team_b = TeamFactory(league=league)
        team_c = TeamFactory(league=league)

        # Pre-existing scheduled match in stage_a that ties up team_a at 9:00-9:25.
        from core.tests.factories import VenueFactory
        other_venue = CoreVenueFactory(tournament=tournament)
        MatchFactory(
            stage=stage_a, sequence=1,
            home_team=team_a, away_team=team_b,
            scheduled_start=day_start,
            duration=datetime.timedelta(minutes=25),
            venue=other_venue,
        )

        # The match we want to place in stage_b uses team_a at 9:00;
        # must sweep past team_a's 9:00-9:25 to 9:25.
        new_match = MatchFactory(
            stage=stage_b, sequence=1,
            home_team=team_a, away_team=team_c,
            scheduled_start=None, venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        report = scheduling.autoplace_stage(stage_b)
        assert report.placed_count == 1
        new_match.refresh_from_db()
        assert new_match.scheduled_start == day_start + datetime.timedelta(minutes=25)
        assert new_match.venue == venue


@pytest.mark.django_db
class TestAutoplaceVenueLeagueFilter:
    def _minimal_setup(self, venue_leagues_list):
        import zoneinfo
        tournament = TournamentFactory()
        league_a = LeagueFactory(tournament=tournament, name="A", abbrev="A")
        league_b = LeagueFactory(tournament=tournament, name="B", abbrev="B")
        stage = StageFactory(league=league_a, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        venue = CoreVenueFactory(tournament=tournament)
        if venue_leagues_list is not None:
            venue.leagues.set(venue_leagues_list)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league_a)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        team_a = TeamFactory(league=league_a)
        team_b = TeamFactory(league=league_a)
        match = MatchFactory(
            stage=stage, sequence=1,
            home_team=team_a, away_team=team_b,
            scheduled_start=None, venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        return stage, venue, league_a, league_b, match

    def test_empty_venue_leagues_is_universal(self):
        stage, venue, _a, _b, match = self._minimal_setup(venue_leagues_list=[])
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 1
        match.refresh_from_db()
        assert match.venue == venue

    def test_non_empty_venue_leagues_excludes_wrong_league(self):
        stage, venue, _a, league_b, match = self._minimal_setup(
            venue_leagues_list=None
        )
        # venue_leagues_list=None means we do our own setup below.
        # Add constraint: venue accepts only league B, but match is in A.
        venue.leagues.set([league_b])
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        assert report.unplaced[0].reason == scheduling.UnplacedReason.NO_VALID_SLOT


@pytest.mark.django_db
class TestAutoplaceBreakAndByes:
    def test_break_between_matches_respected(self):
        import zoneinfo
        tournament = TournamentFactory()
        tournament.schedule_template.break_between_matches = datetime.timedelta(minutes=15)
        tournament.schedule_template.save()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        # Four disjoint teams so the only constraint between m1 and m2
        # is the venue break, not team overlap.
        teams = [TeamFactory(league=league) for _ in range(4)]
        m1 = MatchFactory(stage=stage, sequence=1, home_team=teams[0],
                          away_team=teams[1], scheduled_start=None, venue=None,
                          duration=datetime.timedelta(minutes=25))
        m2 = MatchFactory(stage=stage, sequence=2, home_team=teams[2],
                          away_team=teams[3], scheduled_start=None, venue=None,
                          duration=datetime.timedelta(minutes=25))

        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 2

        m1.refresh_from_db()
        m2.refresh_from_db()
        # m1 at 9:00-9:25 on venue; m2 should start no earlier than
        # 9:25 + 15 min break = 9:40.
        assert m1.scheduled_start == day_start
        assert m2.scheduled_start >= day_start + datetime.timedelta(minutes=40)

    def test_byes_are_silently_skipped(self):
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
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

        team = TeamFactory(league=league)
        # A bye: home_team set, away_team None, is_bye=True, auto-completed.
        bye = MatchFactory(
            stage=stage, sequence=1,
            home_team=team, away_team=None,
            is_bye=True,
        )
        bye.refresh_from_db()
        assert bye.status == "completed"  # auto-filled

        report = scheduling.autoplace_stage(stage)
        # Bye is not in the pending list (status=completed); no entry at all.
        assert report.placed_count == 0
        assert report.unplaced == []
```

- [ ] **Step 2: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py -v -k "Sweep or LeagueFilter or BreakAndByes"`
Expected: 5 PASSED.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_scheduling.py
git commit -m "test(soccer): #26 cover slot sweep + venue league filter + break + byes

Five regression tests:
- _earliest_valid_start correctly sweeps past a team blocker to a
  later slot in the same window when the earliest would collide.
- empty venue.leagues means universal (match placed).
- non-empty venue.leagues excludes wrong-league matches (NO_VALID_SLOT).
- custom break_between_matches (15 min) is honoured between
  back-to-back matches on the same venue.
- bye matches (auto-completed) are silently skipped by the fill loop."
```

---

## Task 10: Reset mode

**Files:**
- Modify: `soccer/scheduling.py`
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
from django.utils import timezone as dj_timezone


@pytest.mark.django_db
class TestAutoplaceResetMode:
    def _make_terminal_match(self, stage, status, *, when, venue, refs=()):
        """Create a match pre-populated into a terminal state with venue
        + scheduled_start. Used to verify reset preserves terminal rows."""
        import zoneinfo
        tournament = stage.league.tournament
        league = stage.league
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        team_home = TeamFactory(league=league)
        team_away = TeamFactory(league=league)

        match = MatchFactory(
            stage=stage,
            home_team=team_home, away_team=team_away,
            scheduled_start=when,
            venue=venue,
            duration=datetime.timedelta(minutes=25),
        )
        # Drive into the terminal state.
        if status == "completed":
            match.status = "completed"
            match.home_goals = 3
            match.away_goals = 1
            match.reported_by_id = None
            # reported_by is required for completed; factory-adjacent.
            from core.tests.factories import UserFactory
            match.reported_by = UserFactory()
            match.reported_at = dj_timezone.now()
            match.save()
        elif status == "forfeited":
            match.status = "forfeited"
            match.home_goals = 0
            match.away_goals = 0
            match.home_points = tournament.points_win
            match.away_points = 0
            from core.tests.factories import UserFactory
            match.reported_by = UserFactory()
            match.reported_at = dj_timezone.now()
            match.save()
        elif status == "cancelled":
            match.status = "cancelled"
            match.save()
        elif status == "withdrawn_forfeit":
            match.status = "withdrawn_forfeit"
            match.home_goals = 0
            match.away_goals = 0
            match.home_points = tournament.points_win
            match.away_points = 0
            from core.tests.factories import UserFactory
            match.reported_by = UserFactory()
            match.reported_at = dj_timezone.now()
            match.save()
        return match

    def test_reset_clears_scheduled_match_state_and_refs(self):
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        t_a = TeamFactory(league=league)
        t_b = TeamFactory(league=league)
        # Pre-scheduled match with ref assigned.
        from soccer.tests.factories import MatchRefereeFactory
        match = MatchFactory(
            stage=stage, sequence=1,
            home_team=t_a, away_team=t_b,
            scheduled_start=day_start, venue=venue,
            duration=datetime.timedelta(minutes=25),
        )
        MatchRefereeFactory(match=match, referee=ref)

        # Now reset: should clear scheduled_start/venue AND remove
        # MatchReferee rows, then re-place.
        report = scheduling.autoplace_stage(stage, mode="reset")
        assert report.placed_count == 1
        match.refresh_from_db()
        # Re-placed — same slot is valid, so same slot.
        assert match.scheduled_start is not None
        assert match.venue is not None
        assert MatchReferee.objects.filter(match=match).count() == 1

    @pytest.mark.parametrize("terminal_status", [
        "completed", "forfeited", "cancelled", "withdrawn_forfeit",
    ])
    def test_reset_preserves_terminal_matches(self, terminal_status):
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )

        terminal = self._make_terminal_match(
            stage, terminal_status, when=day_start, venue=venue,
        )
        original_start = terminal.scheduled_start
        original_venue_id = terminal.venue_id

        scheduling.autoplace_stage(stage, mode="reset")
        terminal.refresh_from_db()
        assert terminal.scheduled_start == original_start
        assert terminal.venue_id == original_venue_id
        assert terminal.status == terminal_status
```

- [ ] **Step 2: Run tests to confirm they fail**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplaceResetMode -v`
Expected: FAIL (reset branch not implemented).

- [ ] **Step 3: Implement the reset step**

In `soccer/scheduling.py`, update `autoplace_stage` to handle mode="reset" before preload:

```python
    from soccer.models import Match, MatchReferee

    if mode == "reset":
        MatchReferee.objects.filter(
            match__stage=stage, match__status=Match.Status.SCHEDULED
        ).delete()
        Match.objects.filter(
            stage=stage, status=Match.Status.SCHEDULED
        ).update(scheduled_start=None, venue=None)
    elif mode != "fill":
        raise ValueError(f"mode must be 'fill' or 'reset', got {mode!r}")

    state = _build_preload(stage)
```

Replace the existing `state = _build_preload(stage)` (and the `from soccer.models import Match` line above it) with the block above.

- [ ] **Step 4: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplaceResetMode -v`
Expected: 5 PASSED (1 + 4 parametrize cases).

- [ ] **Step 5: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -m "feat(soccer): #26 implement reset mode

mode='reset' clears every SCHEDULED match's venue + scheduled_start
and deletes their MatchReferee rows, then runs the normal fill pass.
Terminal-status matches (completed, forfeited, cancelled,
withdrawn_forfeit) are untouched — their slot and referee
assignments are preserved as operational history, per spec §5.1.

The parametrized test locks the preservation invariant for all four
terminal statuses in one body."
```

---

## Task 11: Transaction + locking + actor attribution

**Files:**
- Modify: `soccer/scheduling.py`
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the failing tests**

Append:

```python
from auditlog.models import LogEntry


@pytest.mark.django_db
class TestAutoplaceAuditAndTransaction:
    def _runnable_stage_with_one_placeable_match(self):
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        t_a = TeamFactory(league=league)
        t_b = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage, sequence=1,
            home_team=t_a, away_team=t_b,
            scheduled_start=None, venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        return stage, match

    def test_actor_attribution_on_match_audit_entries(self):
        from core.tests.factories import UserFactory
        actor = UserFactory()
        stage, match = self._runnable_stage_with_one_placeable_match()
        scheduling.autoplace_stage(stage, actor=actor)

        entries = LogEntry.objects.filter(
            content_type__app_label="soccer",
            content_type__model="match",
            object_id=match.pk,
            action=LogEntry.Action.UPDATE,
        ).order_by("-timestamp")
        assert entries.exists()
        assert entries.first().actor_id == actor.id

    def test_no_actor_leaves_auditlog_entries_without_actor(self):
        stage, match = self._runnable_stage_with_one_placeable_match()
        scheduling.autoplace_stage(stage, actor=None)
        entries = LogEntry.objects.filter(
            content_type__app_label="soccer",
            content_type__model="match",
            object_id=match.pk,
            action=LogEntry.Action.UPDATE,
        )
        assert entries.exists()
        assert entries.first().actor_id is None


@pytest.mark.django_db(transaction=True)
class TestAutoplaceTransactionRollback:
    def test_exception_rolls_back_all_writes(self, monkeypatch):
        """If _place_match raises partway through, no partial writes
        should persist. Covers the transaction.atomic wrapping."""
        import zoneinfo
        from soccer.models import Match
        from soccer.tests.factories import MatchRefereeFactory  # noqa: F401

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        teams = [TeamFactory(league=league) for _ in range(3)]
        m1 = MatchFactory(stage=stage, sequence=1, home_team=teams[0],
                          away_team=teams[1], scheduled_start=None, venue=None,
                          duration=datetime.timedelta(minutes=25))
        m2 = MatchFactory(stage=stage, sequence=2, home_team=teams[1],
                          away_team=teams[2], scheduled_start=None, venue=None,
                          duration=datetime.timedelta(minutes=25))

        # Monkey-patch _place_match to raise on the 2nd call.
        call_counter = {"n": 0}
        real_place = scheduling._place_match

        def flaky_place(*args, **kwargs):
            call_counter["n"] += 1
            if call_counter["n"] == 2:
                raise RuntimeError("simulated failure on second match")
            real_place(*args, **kwargs)

        monkeypatch.setattr(scheduling, "_place_match", flaky_place)

        with pytest.raises(RuntimeError, match="simulated failure"):
            scheduling.autoplace_stage(stage)

        # Neither match should be persisted: the transaction rolled back.
        m1.refresh_from_db()
        m2.refresh_from_db()
        assert m1.scheduled_start is None
        assert m2.scheduled_start is None
```

- [ ] **Step 2: Run tests to confirm they fail**

Run: `uv run pytest soccer/tests/test_scheduling.py -v -k "AuditAndTransaction or TransactionRollback"`
Expected: FAIL (no transaction wrap + no actor context yet).

- [ ] **Step 3: Wire locking, transaction, and `actor_context` into `autoplace_stage`**

At the top of `soccer/scheduling.py`, add:

```python
from soccer.fixtures.common import actor_context
```

Rewrite `autoplace_stage` to wrap the body in `transaction.atomic` and acquire the locks. The final version:

```python
def autoplace_stage(
    stage: "Stage",
    *,
    n_referees_per_match: int = 1,
    mode: Literal["fill", "reset"] = "fill",
    actor: "User | None" = None,
) -> AutoplaceReport:
    """Greedy auto-placer for a stage's unscheduled matches.

    See spec §5 (algorithm), §7 (locking), §10 (report shape).
    """
    if n_referees_per_match < 1:
        raise ValueError(
            f"n_referees_per_match must be >= 1, got {n_referees_per_match}"
        )
    if stage.league_app != SOCCER_LEAGUE_APP:
        raise ValueError(
            f"stage.league_app must be {SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}"
        )
    if not stage.league.tournament.schedule_template.autoplace_enabled:
        raise ValueError(
            "autoplace_enabled is False for this tournament's schedule template"
        )
    if mode not in ("fill", "reset"):
        raise ValueError(f"mode must be 'fill' or 'reset', got {mode!r}")

    from core.models import Stage
    from soccer.models import Match, MatchReferee, RefereeAvailability, VenueAvailability

    with transaction.atomic(), actor_context(actor):
        # Lock the target stage + its matches per umbrella §10.5.
        Stage.objects.select_for_update().filter(pk=stage.pk).first()
        list(
            Match.objects.select_for_update()
            .filter(stage=stage)
            .order_by("pk")
        )
        # Tournament-wide availability locks, pk-ascending for deadlock
        # avoidance against concurrent runs on other stages.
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

        if mode == "reset":
            MatchReferee.objects.filter(
                match__stage=stage, match__status=Match.Status.SCHEDULED
            ).delete()
            Match.objects.filter(
                stage=stage, status=Match.Status.SCHEDULED
            ).update(scheduled_start=None, venue=None)

        state = _build_preload(stage)
        unplaced: list[Unplaced] = []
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
            if match.home_team_id is None or match.away_team_id is None:
                unplaced.append(
                    Unplaced(
                        match=match,
                        reason=UnplacedReason.TEAMS_NOT_RESOLVED,
                        detail={},
                    )
                )
                continue

            candidates = _iter_candidates_for_match(match, state)
            if not candidates:
                unplaced.append(
                    Unplaced(
                        match=match,
                        reason=UnplacedReason.NO_VALID_SLOT,
                        detail={},
                    )
                )
                continue

            start, venue = candidates[0]
            assignments = _pick_referees(match, start, state, n_referees_per_match)
            if len(assignments) < n_referees_per_match:
                unplaced.append(
                    Unplaced(
                        match=match,
                        reason=UnplacedReason.INSUFFICIENT_REFEREES,
                        detail={
                            "available": len(assignments),
                            "required": n_referees_per_match,
                            "attempted_start_iso": start.isoformat(),
                            "attempted_venue_id": venue.id,
                        },
                    )
                )
                continue

            _place_match(match, start, venue, assignments, state)
            placed_count += 1

        return AutoplaceReport(placed_count=placed_count, unplaced=unplaced)
```

- [ ] **Step 4: Run audit + rollback tests**

Run: `uv run pytest soccer/tests/test_scheduling.py -v -k "AuditAndTransaction or TransactionRollback"`
Expected: 3 PASSED.

- [ ] **Step 5: Run full file**

Run: `uv run pytest soccer/tests/test_scheduling.py -v`
Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -m "feat(soccer): #26 wrap autoplace in transaction + locks + actor_context

- transaction.atomic ensures partial-failure rollback (test
  monkey-patches _place_match to raise on second match, verifies
  neither match persists).
- SELECT FOR UPDATE on Stage, target-stage Match, tournament-wide
  VenueAvailability, tournament-wide RefereeAvailability per umbrella
  §10.5. All locks ordered by pk to avoid deadlock between concurrent
  runs on different stages.
- actor_context(actor) wraps the body so Match auditlog entries carry
  the triggering user (or no actor when called programmatically).
  Tests pin both paths.
- Added mode='invalid' → ValueError guard; the 'fill'/'reset' check
  is now explicit at function entry, not deferred to the branch."
```

---

## Task 12: n-referees role assignment + load-balancing tie-break

**Files:**
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the tests**

Append:

```python
@pytest.mark.django_db
class TestRefereeSelection:
    def _setup_two_refs_and_match(self):
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        refs = []
        for i in range(2):
            ref = RefereeFactory(tournament=tournament, last_name=f"Z{i}")
            RefereeLeagueEligibilityFactory(referee=ref, league=league)
            RefereeAvailabilityFactory(
                referee=ref,
                starts_at=day_start - datetime.timedelta(hours=1),
                ends_at=day_start + datetime.timedelta(hours=5),
            )
            refs.append(ref)
        t_a = TeamFactory(league=league)
        t_b = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage, sequence=1,
            home_team=t_a, away_team=t_b,
            scheduled_start=None, venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        return stage, match, refs

    def test_n_equals_2_assigns_main_then_assistant(self):
        stage, match, refs = self._setup_two_refs_and_match()
        report = scheduling.autoplace_stage(stage, n_referees_per_match=2)
        assert report.placed_count == 1
        assignments = MatchReferee.objects.filter(match=match).order_by("assigned_at")
        roles = list(assignments.values_list("role", flat=True))
        assert roles == ["main", "assistant"]

    def test_load_balancing_prefers_lower_match_count(self):
        """Two eligible refs: one already has a prior match, the other
        doesn't. The scheduler must pick the un-booked one."""
        import zoneinfo
        stage, match, refs = self._setup_two_refs_and_match()
        tournament = stage.league.tournament
        league = stage.league
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        # Give refs[0] an existing match at a non-overlapping time (so
        # it's still eligible) but with a prior ref assignment on it.
        other_venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=other_venue, date=tournament.start_date,
            starts_at=datetime.time(13, 0), ends_at=datetime.time(14, 0),
        )
        other_stage = StageFactory(league=league, order=2,
                                   stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=other_stage, rr_legs=1)
        prior_match = MatchFactory(
            stage=other_stage, sequence=1,
            home_team=match.home_team, away_team=TeamFactory(league=league),
            scheduled_start=day_start.replace(hour=13),
            venue=other_venue,
            duration=datetime.timedelta(minutes=25),
        )
        from soccer.tests.factories import MatchRefereeFactory
        MatchRefereeFactory(match=prior_match, referee=refs[0])

        report = scheduling.autoplace_stage(stage, n_referees_per_match=1)
        assert report.placed_count == 1
        picked = MatchReferee.objects.get(match=match).referee
        assert picked == refs[1]  # the un-booked one
```

- [ ] **Step 2: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestRefereeSelection -v`
Expected: 2 PASSED.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_scheduling.py
git commit -m "test(soccer): #26 pin multi-ref role + load-balancing tie-break

- n_referees_per_match=2 assigns first pick as MAIN, second as
  ASSISTANT (no RESERVE — reserves are operator-curated per spec §6).
- Between two equally-eligible refs, the one with fewer prior match
  assignments wins. The test creates a prior MatchReferee on refs[0]
  in another stage of the same tournament, then confirms the
  scheduler picks refs[1]."
```

---

## Task 13: MatchReferee bulk_create integrity

**Files:**
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the regression test**

Append:

```python
@pytest.mark.django_db
class TestMatchRefereeBulkCreateIntegrity:
    """Spec §6.1: our eligibility filter covers every branch that
    MatchReferee.clean would check. Pins the pre-check ↔ clean()
    agreement — if the scheduler writes a row that clean() would
    reject, this test fails."""

    def test_every_created_match_referee_passes_full_clean(self):
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        venues = [CoreVenueFactory(tournament=tournament) for _ in range(2)]
        for v in venues:
            VenueAvailabilityFactory(
                venue=v, date=tournament.start_date,
                starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
            )
        refs = []
        for _ in range(3):
            ref = RefereeFactory(tournament=tournament)
            RefereeLeagueEligibilityFactory(referee=ref, league=league)
            RefereeAvailabilityFactory(
                referee=ref,
                starts_at=day_start - datetime.timedelta(hours=1),
                ends_at=day_start + datetime.timedelta(hours=5),
            )
            refs.append(ref)

        teams = [TeamFactory(league=league) for _ in range(4)]
        for i, (h, a) in enumerate([(0, 1), (0, 2), (1, 2), (2, 3)]):
            MatchFactory(
                stage=stage, sequence=i + 1,
                home_team=teams[h], away_team=teams[a],
                scheduled_start=None, venue=None,
                duration=datetime.timedelta(minutes=25),
            )

        report = scheduling.autoplace_stage(stage, n_referees_per_match=2)
        assert report.placed_count > 0

        all_created = MatchReferee.objects.filter(match__stage=stage)
        assert all_created.exists()
        for mr in all_created:
            mr.full_clean()  # raises if any branch rejects
```

- [ ] **Step 2: Run test**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestMatchRefereeBulkCreateIntegrity -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_scheduling.py
git commit -m "test(soccer): #26 pin bulk_create clean-agreement invariant

Every MatchReferee row the scheduler writes must pass full_clean().
The scheduler uses bulk_create, which bypasses clean — this test
catches any drift between our pre-checks (in
check_referee_eligibility) and the seven branches in clean. Spec
§6.1 contract."
```

---

## Task 14: Fill-mode idempotence + post-fix re-run + placeholder progress

**Files:**
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the tests**

Append:

```python
@pytest.mark.django_db
class TestAutoplaceReRunSemantics:
    def _runnable_setup(self, n_matches=2):
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        teams = [TeamFactory(league=league) for _ in range(n_matches + 1)]
        matches = []
        for i in range(n_matches):
            m = MatchFactory(
                stage=stage, sequence=i + 1,
                home_team=teams[i], away_team=teams[i + 1],
                scheduled_start=None, venue=None,
                duration=datetime.timedelta(minutes=25),
            )
            matches.append(m)
        return stage, matches, ref, day_start

    def test_fill_mode_is_idempotent(self):
        stage, matches, _ref, _ds = self._runnable_setup()
        first = scheduling.autoplace_stage(stage, mode="fill")
        snapshot = [
            (m.pk, m.scheduled_start, m.venue_id)
            for m in [Match.objects.get(pk=x.pk) for x in matches]
        ]

        second = scheduling.autoplace_stage(stage, mode="fill")
        assert second.placed_count == 0  # nothing left unscheduled
        after = [
            (m.pk, m.scheduled_start, m.venue_id)
            for m in [Match.objects.get(pk=x.pk) for x in matches]
        ]
        assert snapshot == after

    def test_post_fix_rerun_places_previously_unplaced_without_disturbing_others(self):
        """First run: only one ref, only one window, three matches —
        one gets placed with a ref, two are unplaced
        (INSUFFICIENT_REFEREES after sequence 1 takes the ref slot).
        Add a second ref; re-run in fill mode; previously-placed match
        is untouched; unplaced ones get placed."""
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        # Only ONE ref whose window just barely covers the first match.
        ref1 = RefereeFactory(tournament=tournament, last_name="A")
        RefereeLeagueEligibilityFactory(referee=ref1, league=league)
        RefereeAvailabilityFactory(
            referee=ref1,
            starts_at=day_start,
            ends_at=day_start + datetime.timedelta(minutes=25),
        )
        teams = [TeamFactory(league=league) for _ in range(3)]
        m1 = MatchFactory(stage=stage, sequence=1, home_team=teams[0],
                          away_team=teams[1], scheduled_start=None, venue=None,
                          duration=datetime.timedelta(minutes=25))
        m2 = MatchFactory(stage=stage, sequence=2, home_team=teams[0],
                          away_team=teams[2], scheduled_start=None, venue=None,
                          duration=datetime.timedelta(minutes=25))

        report1 = scheduling.autoplace_stage(stage)
        m1.refresh_from_db(); m2.refresh_from_db()
        assert m1.scheduled_start is not None
        assert m2.scheduled_start is None  # unplaced

        placed_start = m1.scheduled_start
        placed_venue = m1.venue_id

        # Add another ref with a wide window.
        ref2 = RefereeFactory(tournament=tournament, last_name="B")
        RefereeLeagueEligibilityFactory(referee=ref2, league=league)
        RefereeAvailabilityFactory(
            referee=ref2,
            starts_at=day_start,
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        report2 = scheduling.autoplace_stage(stage, mode="fill")
        m1.refresh_from_db(); m2.refresh_from_db()
        # m1 untouched.
        assert m1.scheduled_start == placed_start
        assert m1.venue_id == placed_venue
        # m2 placed.
        assert m2.scheduled_start is not None

    def test_placeholder_resolution_progress(self):
        """SE round-1 has both teams resolved; round-2 has placeholders.
        First autoplace run: round 1 placed, round 2 TEAMS_NOT_RESOLVED.
        Resolve placeholders; fill-mode re-run places round 2."""
        import zoneinfo
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type="single_elim")
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage, se_bracket_size=4)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue, date=tournament.start_date,
            starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        teams = [TeamFactory(league=league) for _ in range(4)]
        # Round 1: both teams set.
        r1_a = MatchFactory(stage=stage, sequence=1,
                            home_team=teams[0], away_team=teams[1],
                            scheduled_start=None, venue=None,
                            duration=datetime.timedelta(minutes=25))
        r1_b = MatchFactory(stage=stage, sequence=2,
                            home_team=teams[2], away_team=teams[3],
                            scheduled_start=None, venue=None,
                            duration=datetime.timedelta(minutes=25))
        # Round 2 (final): placeholders.
        final = MatchFactory(stage=stage, sequence=3,
                             home_team=None, away_team=None,
                             home_placeholder="Winner of Match 1",
                             away_placeholder="Winner of Match 2",
                             scheduled_start=None, venue=None,
                             duration=datetime.timedelta(minutes=25))

        report1 = scheduling.autoplace_stage(stage)
        assert report1.placed_count == 2
        unplaced_reasons = [u.reason for u in report1.unplaced]
        assert unplaced_reasons == [scheduling.UnplacedReason.TEAMS_NOT_RESOLVED]

        # Resolve placeholders.
        final.home_team = teams[0]
        final.away_team = teams[2]
        final.home_placeholder = ""
        final.away_placeholder = ""
        final.save()

        report2 = scheduling.autoplace_stage(stage, mode="fill")
        assert report2.placed_count == 1
        final.refresh_from_db()
        assert final.scheduled_start is not None
```

(Add the `from soccer.models import Match` import at the top of the test file if not already present.)

- [ ] **Step 2: Run tests**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplaceReRunSemantics -v`
Expected: 3 PASSED.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_scheduling.py
git commit -m "test(soccer): #26 cover re-run semantics

Three focused tests:
- fill-mode idempotence: two consecutive runs produce identical DB.
- post-fix re-run: adding ref availability + re-running places
  previously-unplaced matches without disturbing already-placed ones.
- placeholder-resolution progress: SE round-2 matches are skipped
  with TEAMS_NOT_RESOLVED on first run; after a placeholder is
  resolved, fill-mode re-run picks up the resolved match."
```

---

## Task 15: Cross-stage referee conflict regression

**Files:**
- Modify: `soccer/tests/test_scheduling.py`

- [ ] **Step 1: Write the test**

Append:

```python
@pytest.mark.django_db
class TestAutoplaceCrossStageRefOccupancy:
    def test_ref_busy_on_other_stage_at_time_T_is_excluded_at_time_T(self):
        """A ref who officiates stage A's match at 9:00-9:25 must not be
        offered for stage B's 9:00 match."""
        import zoneinfo
        from soccer.tests.factories import MatchRefereeFactory
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage_a = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        stage_b = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=2)
        from soccer.models import SoccerStageConfig
        SoccerStageConfig.objects.create(stage=stage_a, rr_legs=1)
        SoccerStageConfig.objects.create(stage=stage_b, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(
            tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

        # Two venues so both stages can place simultaneously at 9:00.
        v1 = CoreVenueFactory(tournament=tournament)
        v2 = CoreVenueFactory(tournament=tournament)
        for v in (v1, v2):
            VenueAvailabilityFactory(
                venue=v, date=tournament.start_date,
                starts_at=datetime.time(9, 0), ends_at=datetime.time(12, 0),
            )

        # Only ONE referee. Will be assigned to stage_a's 9:00 match.
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        teams = [TeamFactory(league=league) for _ in range(4)]
        # stage_a 9:00 match already placed with ref.
        m_a = MatchFactory(
            stage=stage_a, sequence=1,
            home_team=teams[0], away_team=teams[1],
            scheduled_start=day_start, venue=v1,
            duration=datetime.timedelta(minutes=25),
        )
        MatchRefereeFactory(match=m_a, referee=ref)

        # stage_b 9:00 match unplaced.
        m_b = MatchFactory(
            stage=stage_b, sequence=1,
            home_team=teams[2], away_team=teams[3],
            scheduled_start=None, venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        report = scheduling.autoplace_stage(stage_b)
        m_b.refresh_from_db()

        # The match should be placed at a time != 9:00, since ref is
        # busy at that time. It should be at 9:25 (no break — ref is
        # free immediately after stage_a's match ends at 9:25, and
        # team-break doesn't apply since m_b has different teams).
        # Actually: the ref is free at 9:25 onwards. The earliest slot
        # on v1 or v2 that doesn't need this ref busy — but we have
        # only one ref, so the slot MUST be after 9:25.
        assert m_b.scheduled_start is not None
        assert m_b.scheduled_start >= day_start + datetime.timedelta(minutes=25)
```

- [ ] **Step 2: Run test**

Run: `uv run pytest soccer/tests/test_scheduling.py::TestAutoplaceCrossStageRefOccupancy -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_scheduling.py
git commit -m "test(soccer): #26 pin cross-stage ref occupancy

If a referee is already assigned to a match on stage A at time T,
the scheduler must not offer them for stage B's match at time T.
The tournament-wide ref_occupancy preload in _build_preload is what
catches this; the test confirms the data actually flows through the
eligibility filter."
```

---

## Task 16: Final test-suite sweep + lint + module docstring polish

**Files:**
- Verify only. No code changes required unless something broke.

- [ ] **Step 1: Run the full scheduling test suite**

Run: `uv run pytest soccer/tests/test_scheduling.py -v`
Expected: all tests PASS.

- [ ] **Step 2: Run the full soccer test suite for regression**

Run: `uv run pytest soccer/tests/ -v`
Expected: all tests PASS. In particular, `test_matchreferee_models.py` must still be green (we removed `_DEFAULT_EFFECTIVE_DURATION`).

- [ ] **Step 3: Run ruff**

Run: `uv run ruff check soccer/scheduling.py soccer/tests/test_scheduling.py soccer/models.py`
Expected: no violations.

- [ ] **Step 4: Run ruff format (if any changes needed, inspect and re-run)**

Run: `uv run ruff format soccer/scheduling.py soccer/tests/test_scheduling.py`
Expected: "X files left unchanged" — or formatted without surprises.

- [ ] **Step 5: Run the whole test suite once more to confirm**

Run: `uv run pytest -v`
Expected: all PASS.

- [ ] **Step 6: If anything was reformatted, commit**

Only if step 4 produced changes:

```bash
git add soccer/scheduling.py soccer/tests/test_scheduling.py
git commit -m "style(soccer): #26 ruff format auto-placement module"
```

Otherwise skip. This task is a verification gate, not a change step.

---

## Final checklist against spec

Before declaring done, confirm each spec section maps to shipped tasks:

| Spec section | Covered by task(s) |
|---|---|
| §3 public API | 2 |
| §4 preconditions | 2 |
| §5.1 reset step + AC expansion | 10 |
| §5.2 preload | 7 |
| §5.3 per-match loop + sweep | 7, 8, 9 |
| §5.4 break semantics | 9 (break respected test) |
| §6 referee selection + roles | 7, 12 |
| §6.1 bulk_create integrity | 13 |
| §6b reusable primitives | 1, 4, 5, 6 |
| §7 locking | 11 |
| §8 audit attribution | 11 |
| §9 collateral fix | 1 |
| §10 report shape | 2, 8 |
| §11 test plan | 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15 |
| §12 known limitations | Documented in spec + module docstring (task 1) |

Every AC bullet from issue #26:

- `autoplace_stage(stage, n_referees_per_match=1)` greedy in `Match.sequence` order → **task 7**
- Slot validity: venue availability + no double-book + break + no team overlap + `venue.leagues` filter → **tasks 4, 5, 7, 9**
- Referee validity: active + availability + eligibility + no team conflict + not double-booked → **task 6**
- Tie-break lowest current match count → **task 12**
- Two entry points (fill + reset) → **tasks 7, 10**
- Report object → **tasks 2, 8**
- Tests (happy path, ref conflict unplaceable, team overlap unplaceable, reset-preserves-completed, re-run idempotence) → **tasks 7, 8, 10, 14**

Plan complete.
