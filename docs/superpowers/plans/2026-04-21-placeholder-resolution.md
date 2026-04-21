# Placeholder Resolution Service Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement `soccer.fixtures.resolve.resolve_downstream_placeholders(match, *, actor=None)` — a narrow service that propagates a terminal feeder's winner/loser into scheduled dependent matches in the same tournament, keyed by the `"Winner of <code>"` / `"Runner-up of <code>"` placeholder grammar emitted by the #23 single-elim generator. Unblocks #35.

**Architecture:** One new module `soccer/fixtures/resolve.py` exporting the resolver. Two module-private helpers (`_winner_loser`, `_set_if_changed`) plus two module-private grammar constants. One model change: reject draws in completed single-elim matches inside `Match._record_completed_errors`. Cascading invalidation of downstream results is explicitly out of scope — the resolver raises when asked to change a non-scheduled dependent, pushing that responsibility to the future reopen endpoint (#29).

**Tech Stack:** Django 6.x ORM, pytest + pytest-django, factory-boy, `auditlog.context.set_actor`, Python 3.14.

**Spec reference:** `docs/superpowers/specs/2026-04-21-placeholder-resolution-design.md`

---

## File structure

- **Create** `soccer/fixtures/resolve.py` — the resolver module.
- **Modify** `soccer/fixtures/__init__.py` — re-export the new public function.
- **Modify** `soccer/models.py` — add SE draw check inside `Match._record_completed_errors`.
- **Create** `soccer/tests/test_fixtures_resolve.py` — unit tests for helpers + integration tests.
- **Modify** `soccer/tests/test_match_models.py` — SE / RR / Swiss draw validation tests.

No migrations. No changes to `soccer/fixtures/common.py`, `soccer/fixtures/single_elim.py`, or other generators.

---

## Task 1: SE draw validation in `_record_completed_errors`

Foundational: everything downstream assumes completed SE matches cannot be tied.

**Files:**
- Modify: `soccer/models.py` (around line 812)
- Modify: `soccer/tests/test_match_models.py`

- [ ] **Step 1: Write the failing tests**

Add to `soccer/tests/test_match_models.py`. The file already imports `pytest`, `datetime`, `ValidationError`, `StageFactory`, and `UserFactory`; only add the Swiss / SE imports if they are not already in the module header:

```python
# top of file, in the existing import block:
from core.tests.factories import StageRoundFactory   # if not already imported
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)                                                    # if not already imported
from soccer.tests.factories import MatchFactory      # if not already imported
```

Then append the test class:

```python
@pytest.mark.django_db
class TestSEDrawValidation:
    """Completed single-elim matches must have a winner (§3.1)."""

    _REPORTED_AT = datetime.datetime(2026, 4, 21, 10, 0, tzinfo=datetime.timezone.utc)

    def _apply_completed_result(self, match, reporter, home_goals, away_goals):
        match.home_goals = home_goals
        match.away_goals = away_goals
        match.status = Match.Status.COMPLETED
        match.reported_by = reporter
        match.reported_at = self._REPORTED_AT

    def test_se_draw_rejected(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        user = UserFactory()
        match = MatchFactory(stage=stage)
        self._apply_completed_result(match, user, 2, 2)
        with pytest.raises(ValidationError) as excinfo:
            match.save()
        assert "must have a winner" in str(excinfo.value)

    def test_rr_draw_allowed(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        user = UserFactory()
        match = MatchFactory(stage=stage)
        self._apply_completed_result(match, user, 2, 2)
        match.save()   # no raise
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED

    def test_swiss_draw_allowed(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
        rnd = StageRoundFactory(stage=stage, index=1)
        user = UserFactory()
        match = MatchFactory(stage=stage, stage_round=rnd)
        self._apply_completed_result(match, user, 2, 2)
        match.save()
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_match_models.py::TestSEDrawValidation -v`
Expected: `test_se_draw_rejected` FAILS (no SE draw rule; save succeeds). Other two should PASS.

- [ ] **Step 3: Add the validation**

In `soccer/models.py` inside `Match._record_completed_errors` (line ~812), after the existing reporter-field checks, add:

```python
if (
    self._has_stage()
    and self.stage.stage_type == STAGE_TYPE_SINGLE_ELIM
    and self.home_goals is not None
    and self.away_goals is not None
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

`STAGE_TYPE_SINGLE_ELIM` is already imported at the top of the module.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_match_models.py::TestSEDrawValidation -v`
Expected: all three PASS.

- [ ] **Step 5: Run the full match-model suite to confirm no regression**

Run: `uv run pytest soccer/tests/test_match_models.py -v`
Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/models.py soccer/tests/test_match_models.py
git commit -F - <<'EOF'
feat(soccer): reject draws in completed single-elim matches (#24)

Single-elim bracket semantics require a winner; a completed SE
match with tied goals leaves any downstream "Winner of {code}"
placeholder unresolvable. Enforce the invariant at the data layer
inside Match._record_completed_errors, keyed on
stage.stage_type==single_elim so round-robin and Swiss continue to
allow draws.

This is the first of two layers guarding the resolver (#24). The
resolver itself retains a defensive (None, None) fallback for
bulk-update paths that skip validation.
EOF
```

---

## Task 2: Scaffold resolver module + public re-export

Creates the empty module and the public import point so later tasks can be TDD'd against the real symbol path.

**Files:**
- Create: `soccer/fixtures/resolve.py`
- Modify: `soccer/fixtures/__init__.py`

- [ ] **Step 1: Write the failing import test**

Create `soccer/tests/test_fixtures_resolve.py` with:

```python
"""Tests for the placeholder resolution service (#24)."""

import pytest


class TestResolverPublicSurface:
    def test_importable_from_soccer_fixtures(self):
        from soccer.fixtures import resolve_downstream_placeholders  # noqa: F401

    def test_is_callable(self):
        from soccer.fixtures import resolve_downstream_placeholders
        assert callable(resolve_downstream_placeholders)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py -v`
Expected: ImportError — `cannot import name 'resolve_downstream_placeholders' from 'soccer.fixtures'`.

- [ ] **Step 3: Create the skeleton module**

Create `soccer/fixtures/resolve.py`:

```python
"""Placeholder resolution service — spec §10.5, issue #24.

Propagates a terminal feeder match's winner / loser into scheduled
dependent matches in the same tournament whose ``home_placeholder``
/ ``away_placeholder`` references the feeder's code. Called inside
the caller's transaction (result-submission #35, reopen endpoint
#29). Not a post_save signal.

See docs/superpowers/specs/2026-04-21-placeholder-resolution-design.md.
"""

from __future__ import annotations

import logging


logger = logging.getLogger(__name__)


# Module-private grammar constants. Must stay in sync with the
# literals emitted by soccer/fixtures/single_elim.py
# (_winner_placeholder + the bronze-match builder). v1 has no non-SE
# extension planned; promote to a shared helper if a third consumer
# or non-SE variant lands.
_WINNER_PREFIX = "Winner of "
_RUNNERUP_PREFIX = "Runner-up of "


def resolve_downstream_placeholders(match, *, actor=None):
    """Propagate ``match``'s state to every scheduled dependent in
    the same tournament whose placeholder references ``match.code``.

    See the design doc for the full contract. TODO: implement.
    """
    return 0
```

(The `TODO: implement` line is a plan-level marker for the next task; Task 3 replaces the body.)

- [ ] **Step 4: Wire the public re-export**

Modify `soccer/fixtures/__init__.py`:

```python
"""Fixture generators — soccer.

Public surface:

- ``generate_round_robin`` (spec §7.1, issue #20)
- ``generate_swiss_round`` (spec §7.2, issue #22)
- ``generate_single_elim`` (spec §7.3, issue #23)
- ``resolve_downstream_placeholders`` (spec §10.5, issue #24)
- ``FixtureGenerationError`` (shared base)
"""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.resolve import resolve_downstream_placeholders
from soccer.fixtures.round_robin import generate_round_robin
from soccer.fixtures.single_elim import generate_single_elim
from soccer.fixtures.swiss import generate_swiss_round

__all__ = [
    "FixtureGenerationError",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss_round",
    "resolve_downstream_placeholders",
]
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py -v`
Expected: both PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/fixtures/resolve.py soccer/fixtures/__init__.py soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
feat(soccer): scaffold placeholder resolution module (#24)

Add soccer.fixtures.resolve with a stub
resolve_downstream_placeholders that returns 0. Wire it into the
soccer.fixtures public surface so subsequent TDD steps can import
the real symbol path.

Grammar constants (_WINNER_PREFIX, _RUNNERUP_PREFIX) are
duplicated with the literals emitted by the single-elim generator
— see comment in resolve.py. A shared helper is deferred until a
third consumer or a non-SE grammar variant lands.
EOF
```

---

## Task 3: `_winner_loser` helper + unit tests

TDD the pure helper that the main resolver loop will call. Tests cover every row in the spec §9.1 table.

**Files:**
- Modify: `soccer/fixtures/resolve.py`
- Modify: `soccer/tests/test_fixtures_resolve.py`

- [ ] **Step 1: Write the failing unit tests**

Append to `soccer/tests/test_fixtures_resolve.py`:

```python
import datetime

from core.tests.factories import StageFactory, TeamFactory
from soccer.fixtures.resolve import _winner_loser
from soccer.models import Match
from soccer.tests.factories import MatchFactory


def _make_match(status, *, home_goals=None, away_goals=None,
                home_points=None, away_points=None, is_bye=False,
                stage=None, reporter=None):
    """Build a Match row in the requested terminal shape without
    tripping save() validation. Uses .objects.create() + raw .update()
    for the result fields so we can land inputs that the resolver
    needs to stress-test (e.g., bulk-path-filled shapes)."""
    stage = stage or StageFactory()
    match = MatchFactory(stage=stage)
    if is_bye:
        match.is_bye = True
        match.away_team = None
        match.home_goals = 10
        match.away_goals = 0
        match.status = Match.Status.COMPLETED
        match.save()
        return match
    if status == Match.Status.SCHEDULED:
        return match
    # Force the result shape via a bulk update, bypassing save()'s
    # invariant checks; the helper is what we're testing.
    Match.objects.filter(pk=match.pk).update(
        status=status,
        home_goals=home_goals,
        away_goals=away_goals,
        home_points=home_points,
        away_points=away_points,
    )
    match.refresh_from_db()
    return match


@pytest.mark.django_db
class TestWinnerLoser:
    """Pure helper; see spec §9.1 table."""

    def test_scheduled_returns_none_none(self):
        m = _make_match(Match.Status.SCHEDULED)
        assert _winner_loser(m) == (None, None)

    def test_cancelled_returns_none_none(self):
        m = _make_match(Match.Status.CANCELLED)
        assert _winner_loser(m) == (None, None)

    def test_completed_home_wins(self):
        m = _make_match(
            Match.Status.COMPLETED,
            home_goals=3, away_goals=1, home_points=3, away_points=0,
        )
        w, l = _winner_loser(m)
        assert (w, l) == (m.home_team, m.away_team)

    def test_completed_away_wins(self):
        m = _make_match(
            Match.Status.COMPLETED,
            home_goals=1, away_goals=3, home_points=0, away_points=3,
        )
        w, l = _winner_loser(m)
        assert (w, l) == (m.away_team, m.home_team)

    def test_completed_draw_returns_none_none_defensively(self):
        m = _make_match(
            Match.Status.COMPLETED,
            home_goals=2, away_goals=2, home_points=1, away_points=1,
        )
        assert _winner_loser(m) == (None, None)

    def test_forfeited_home_awarded(self):
        m = _make_match(
            Match.Status.FORFEITED,
            home_goals=None, away_goals=None,
            home_points=3, away_points=0,
        )
        w, l = _winner_loser(m)
        assert (w, l) == (m.home_team, m.away_team)

    def test_forfeited_away_awarded(self):
        m = _make_match(
            Match.Status.FORFEITED,
            home_goals=None, away_goals=None,
            home_points=0, away_points=3,
        )
        w, l = _winner_loser(m)
        assert (w, l) == (m.away_team, m.home_team)

    def test_withdrawn_forfeit_home_present(self):
        m = _make_match(
            Match.Status.WITHDRAWN_FORFEIT,
            home_goals=0, away_goals=0,
            home_points=3, away_points=0,
        )
        w, l = _winner_loser(m)
        assert (w, l) == (m.home_team, m.away_team)

    def test_bye_returns_home_and_none(self):
        m = _make_match(None, is_bye=True)
        w, l = _winner_loser(m)
        assert (w, l) == (m.home_team, None)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestWinnerLoser -v`
Expected: ImportError — `_winner_loser` does not exist.

- [ ] **Step 3: Implement `_winner_loser`**

Replace the body of `resolve_downstream_placeholders` in `soccer/fixtures/resolve.py` by adding the helper (keep the stub returning 0 for now; Task 4 replaces the public function):

```python
from soccer.models import Match


def _winner_loser(match):
    """Return ``(winner, loser)`` for a terminal feeder.

    ``(None, None)`` for:
      - scheduled matches (reopen path — downstream slots clear)
      - cancelled matches (no result)
      - completed matches with tied goals (validator should have
        blocked them; defensive branch for bulk-update paths)

    Goals-first for ``completed`` (match-result policy). Points-first
    for ``forfeited`` / ``withdrawn_forfeit`` (canonical
    ``(points_win, 0)`` pair identifies the awarded side).

    ``is_bye=True`` rows are not produced as SE feeders by the #23
    generator (byes pre-fill real teams into the next round), but
    the helper returns ``(home_team, None)`` defensively so a
    manual/data-import path that produces such a row does not crash.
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
        return None, None

    if match.status in (
        Match.Status.FORFEITED,
        Match.Status.WITHDRAWN_FORFEIT,
    ):
        hp = match.home_points or 0
        ap = match.away_points or 0
        if hp > ap:
            return match.home_team, match.away_team
        return match.away_team, match.home_team

    return None, None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestWinnerLoser -v`
Expected: all nine PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/fixtures/resolve.py soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
feat(soccer): _winner_loser helper for placeholder resolution (#24)

Pure helper that maps a terminal feeder match to its (winner,
loser) Team pair, used by resolve_downstream_placeholders.
Goals-first for completed matches so host-overridden points do not
decide SE advancement; points-first for forfeit and withdrawn
forfeit because no goals are recorded in the traditional sense
there.

Returns (None, None) for scheduled, cancelled, and (defensively)
completed-with-tied-goals rows so the resolver can clear
downstream slots without branching on status at the call site.
EOF
```

---

## Task 4: Core resolver — 4-team SE happy path

Write one integration test that drives the whole core loop end-to-end, then implement. Later tasks add coverage for variants; this task lands the production implementation in one shot so the TDD red/green cycle is real.

**Files:**
- Modify: `soccer/fixtures/resolve.py`
- Modify: `soccer/tests/test_fixtures_resolve.py`

- [ ] **Step 1: Write the failing integration test**

Append to `soccer/tests/test_fixtures_resolve.py`:

```python
from core.models import StageEntry
from core.tests.factories import StageEntryFactory, TournamentFactory, LeagueFactory
from soccer.fixtures import generate_single_elim, resolve_downstream_placeholders
from soccer.tests.factories import SoccerStageConfigFactory


def _se_stage(bracket_size, team_count, *, has_third_place_match=True):
    """Set up a fresh SE stage with ``team_count`` active entries,
    bracket size ``bracket_size``, and generate fixtures. Returns
    ``(stage, matches_by_code)``.
    """
    tournament = TournamentFactory(has_third_place_match=has_third_place_match)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(
        league=league,
        stage_type=STAGE_TYPE_SINGLE_ELIM,
    )
    SoccerStageConfigFactory(stage=stage, se_bracket_size=bracket_size)
    for seed in range(1, team_count + 1):
        StageEntryFactory(stage=stage, seed=seed)
    matches = generate_single_elim(stage)
    return stage, {m.code.rsplit(":", 1)[-1]: m for m in matches}


def _complete(match, home_goals, away_goals, user):
    match.home_goals = home_goals
    match.away_goals = away_goals
    match.status = Match.Status.COMPLETED
    match.reported_by = user
    match.reported_at = datetime.datetime(
        2026, 4, 21, 10, 0, tzinfo=datetime.timezone.utc,
    )
    match.save()
    match.refresh_from_db()
    return match


@pytest.mark.django_db
class TestResolve4TeamSE:
    """Spec §9.3.1."""

    def test_completing_sf1_fills_final_home(self, django_user_model):
        user = django_user_model.objects.create_user("host")
        stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, sf2, final, third = m["SF1"], m["SF2"], m["F"], m["3RD"]
        assert final.home_team is None
        assert final.away_team is None

        _complete(sf1, 3, 1, user)
        written = resolve_downstream_placeholders(sf1)

        assert written == 2          # F home + 3RD home
        final.refresh_from_db()
        third.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id
        assert third.home_team_id == sf1.away_team_id   # bronze gets loser
        assert final.away_team is None                   # SF2 not done
        assert third.away_team is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestResolve4TeamSE -v`
Expected: FAIL — resolver returns 0, dependents unchanged.

- [ ] **Step 3: Implement the core resolver**

Replace the stub body in `soccer/fixtures/resolve.py` with the full implementation. Final file content:

```python
"""Placeholder resolution service — spec §10.5, issue #24.

Propagates a terminal feeder match's winner / loser into scheduled
dependent matches in the same tournament whose ``home_placeholder``
/ ``away_placeholder`` references the feeder's code. Called inside
the caller's transaction (result-submission #35, reopen endpoint
#29). Not a post_save signal.

See docs/superpowers/specs/2026-04-21-placeholder-resolution-design.md.
"""

from __future__ import annotations

import logging

from django.db.models import Q

from soccer.fixtures.common import actor_context
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import Match

logger = logging.getLogger(__name__)


# Module-private grammar constants. Must stay in sync with the
# literals emitted by soccer/fixtures/single_elim.py
# (_winner_placeholder + the bronze-match builder). v1 has no non-SE
# extension planned; promote to a shared helper if a third consumer
# or non-SE variant lands.
_WINNER_PREFIX = "Winner of "
_RUNNERUP_PREFIX = "Runner-up of "


def resolve_downstream_placeholders(match, *, actor=None):
    """Propagate ``match``'s state to every scheduled dependent in
    the same tournament whose placeholder references ``match.code``.

    Called inside the caller's ``transaction.atomic()`` block. Not
    a post_save signal — spec §10.5 rejects implicit ordering.

    Args:
      match: the Match whose status just changed.
      actor: optional User for auditlog attribution on dependent
             writes. Defaults to None (system-initiated).

    Returns: number of dependent rows written (useful for logging /
      tests).

    Raises:
      FixtureGenerationError when a dependent slot must change but
      the dependent is not in ``scheduled`` status. The caller (the
      reopen endpoint, #29) is responsible for reopening dependents
      in leaf-to-root order before re-invoking the resolver.
    """
    tournament_id = match.stage.league.tournament_id
    winner_tok = f"{_WINNER_PREFIX}{match.code}"
    runnerup_tok = f"{_RUNNERUP_PREFIX}{match.code}"

    winner, loser = _winner_loser(match)

    with actor_context(actor):
        deps = (
            Match.objects.select_for_update()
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

            if dep.home_placeholder == winner_tok:
                changed |= _set_if_changed(dep, "home_team", winner)
            elif dep.home_placeholder == runnerup_tok:
                changed |= _set_if_changed(dep, "home_team", loser)

            if dep.away_placeholder == winner_tok:
                changed |= _set_if_changed(dep, "away_team", winner)
            elif dep.away_placeholder == runnerup_tok:
                changed |= _set_if_changed(dep, "away_team", loser)

            if not changed:
                continue

            if dep.status != Match.Status.SCHEDULED:
                raise FixtureGenerationError(
                    f"Cannot change {dep.code} team slot: dependent "
                    f"is {dep.status!r}; reopen it first."
                )

            dep.save()
            written += 1

        logger.info(
            "Placeholder resolution: feeder=%s status=%s deps=%d actor=%s",
            match.code,
            match.status,
            written,
            getattr(actor, "username", None),
        )
        return written


def _winner_loser(match):
    """Return ``(winner, loser)`` for a terminal feeder.

    ``(None, None)`` for:
      - scheduled matches (reopen path — downstream slots clear)
      - cancelled matches (no result)
      - completed matches with tied goals (validator should have
        blocked them; defensive branch for bulk-update paths)

    Goals-first for ``completed`` (match-result policy). Points-first
    for ``forfeited`` / ``withdrawn_forfeit`` (canonical
    ``(points_win, 0)`` pair identifies the awarded side).

    ``is_bye=True`` rows are not produced as SE feeders by the #23
    generator (byes pre-fill real teams into the next round), but
    the helper returns ``(home_team, None)`` defensively so a
    manual/data-import path that produces such a row does not crash.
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
        return None, None

    if match.status in (
        Match.Status.FORFEITED,
        Match.Status.WITHDRAWN_FORFEIT,
    ):
        hp = match.home_points or 0
        ap = match.away_points or 0
        if hp > ap:
            return match.home_team, match.away_team
        return match.away_team, match.home_team

    return None, None


def _set_if_changed(dep, attr, want):
    """Set ``dep.<attr>`` to ``want`` (a Team or None) iff it differs
    from the current value. Returns True iff a change was made."""
    current_id = getattr(dep, f"{attr}_id")
    want_id = want.id if want is not None else None
    if current_id == want_id:
        return False
    setattr(dep, attr, want)
    return True
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py -v`
Expected: all existing + new tests PASS.

- [ ] **Step 5: Wrap test call in a transaction**

Django test fixtures auto-wrap in a transaction when `@pytest.mark.django_db` is used with `transaction=False` (the default). This is sufficient for `select_for_update` to not raise — Django treats the test transaction as the atomic block. If the test fails with `TransactionManagementError`, wrap the resolver call in `transaction.atomic()`. Re-run.

- [ ] **Step 6: Commit**

```bash
git add soccer/fixtures/resolve.py soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
feat(soccer): implement resolve_downstream_placeholders core (#24)

Service function that propagates a terminal feeder match's winner
and loser into scheduled dependent matches in the same tournament
via the "Winner of {code}" / "Runner-up of {code}" placeholder
grammar that the #23 generator emits.

- Tournament-scoped lookup with select_for_update so two feeders
  resolving into the same F serialise on the dependent row.
- Idempotent: _set_if_changed skips writes when the slot already
  has the desired team.
- Narrow: raises FixtureGenerationError when a dependent needs a
  slot change but is not scheduled (caller must reopen first; that
  is #29's responsibility, not this service's).
- actor_context opens an auditlog scope for dependent writes so
  cascading saves attribute to the submitting host.

Integration-tested against a 4-team SE bracket (SF1 completion
fills F and 3RD home slots correctly); further coverage follows
in subsequent tasks.
EOF
```

---

## Task 5: Idempotency test

AC requires explicit idempotency check.

**Files:**
- Modify: `soccer/tests/test_fixtures_resolve.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_fixtures_resolve.py` inside `TestResolve4TeamSE`:

```python
    def test_second_call_is_noop(self, django_user_model):
        user = django_user_model.objects.create_user("host")
        stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1 = m["SF1"]

        _complete(sf1, 3, 1, user)
        first = resolve_downstream_placeholders(sf1)
        final_before = m["F"]
        final_before.refresh_from_db()
        version_before = final_before.version

        second = resolve_downstream_placeholders(sf1)
        final_after = m["F"]
        final_after.refresh_from_db()

        assert first == 2
        assert second == 0
        assert final_after.version == version_before
```

- [ ] **Step 2: Run test**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestResolve4TeamSE::test_second_call_is_noop -v`
Expected: PASS (Task 4's `_set_if_changed` already handles this — the test is the gate, not a new implementation).

If it FAILS, inspect: common failure is a `.save()` firing on an unchanged row because some field outside `home_team`/`away_team` was mutated. Trace `_set_if_changed` return values.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
test(soccer): pin resolver idempotency (#24)

Spec AC requires the resolver to be a no-op on repeated calls over
the same feeder state. Pin it: second call returns 0 and does not
bump the dependent's version counter.
EOF
```

---

## Task 6: Third-place routing + no-bronze variant

Covers spec §9.3.3.

**Files:**
- Modify: `soccer/tests/test_fixtures_resolve.py`

- [ ] **Step 1: Write the failing tests**

Append to `soccer/tests/test_fixtures_resolve.py`:

```python
@pytest.mark.django_db
class TestBronzeMatchRouting:
    """Spec §9.3.3."""

    def test_bronze_receives_sf_losers_not_winners(self, django_user_model):
        user = django_user_model.objects.create_user("host")
        stage, m = _se_stage(bracket_size=4, team_count=4,
                             has_third_place_match=True)
        sf1, sf2, final, third = m["SF1"], m["SF2"], m["F"], m["3RD"]

        _complete(sf1, 3, 1, user)
        _complete(sf2, 0, 2, user)
        resolve_downstream_placeholders(sf1)
        resolve_downstream_placeholders(sf2)

        final.refresh_from_db()
        third.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id
        assert final.away_team_id == sf2.away_team_id
        assert third.home_team_id == sf1.away_team_id   # SF1 loser
        assert third.away_team_id == sf2.home_team_id   # SF2 loser

    def test_no_bronze_when_feature_off(self, django_user_model):
        user = django_user_model.objects.create_user("host")
        stage, m = _se_stage(bracket_size=4, team_count=4,
                             has_third_place_match=False)
        assert "3RD" not in m
        sf1 = m["SF1"]
        _complete(sf1, 3, 1, user)
        # Resolver must not crash when no bronze row exists.
        written = resolve_downstream_placeholders(sf1)
        # Only F's home slot is written.
        assert written == 1
```

- [ ] **Step 2: Run tests**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestBronzeMatchRouting -v`
Expected: both PASS (Task 4's runner-up handling covers it).

If a test fails, check that `generate_single_elim` honors `has_third_place_match=False` (no :3RD match produced).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
test(soccer): resolver routes bronze match to SF losers (#24)

Pin two behaviours:

- With has_third_place_match=True, a 4-team SE completes both SFs
  and the bronze match receives SF LOSERS (not winners) via the
  "Runner-up of" placeholder grammar.
- With has_third_place_match=False, no :3RD row is generated and
  the resolver does not crash when filling the final only.
EOF
```

---

## Task 7: Raises on non-scheduled dependent

Covers spec §9.3.6 — the narrow-scope contract with #29.

**Files:**
- Modify: `soccer/tests/test_fixtures_resolve.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_fixtures_resolve.py`:

```python
@pytest.mark.django_db
class TestReopenRaisesOnCompletedDep:
    """Spec §9.3.6. Caller (#29) must reopen dependents before
    re-invoking the resolver on a reopened feeder."""

    def test_raises_when_dep_is_completed(self, django_user_model):
        user = django_user_model.objects.create_user("host")
        stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, sf2, final = m["SF1"], m["SF2"], m["F"]

        _complete(sf1, 3, 1, user)
        _complete(sf2, 2, 0, user)
        resolve_downstream_placeholders(sf1)
        resolve_downstream_placeholders(sf2)
        final.refresh_from_db()
        _complete(final, 1, 0, user)

        # Simulate the reopen endpoint (#29) dropping SF1 back to
        # scheduled WITHOUT reopening F first. Bulk .update() is the
        # only way past the _ALLOWED_NEXT_STATUS guard.
        Match.objects.filter(pk=sf1.pk).update(
            status=Match.Status.SCHEDULED,
            home_goals=None, away_goals=None,
            home_points=None, away_points=None,
            reported_by=None, reported_at=None,
        )
        sf1.refresh_from_db()

        with pytest.raises(FixtureGenerationError, match=r"reopen it first"):
            resolve_downstream_placeholders(sf1)
```

The imports needed at the top of the test file (if not already there):

```python
from soccer.fixtures import FixtureGenerationError
```

- [ ] **Step 2: Run test**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestReopenRaisesOnCompletedDep -v`
Expected: PASS (Task 4's raise branch covers it).

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
test(soccer): resolver raises when dep is non-scheduled (#24)

Pin the narrow-scope contract: when an invalidated feeder forces a
slot change on a dependent that is no longer scheduled, the
resolver raises FixtureGenerationError rather than silently
corrupting the bracket (team set, but dep's result still points at
the old team). The reopen endpoint (#29) owns leaf-to-root
cascade; the resolver's job is to fail loud so that contract
cannot be violated by accident.
EOF
```

---

## Task 8: Re-open clears scheduled dep

Covers spec §9.3.5 — the other half of the AC "re-opening a feeder clears dependents".

**Files:**
- Modify: `soccer/tests/test_fixtures_resolve.py`

- [ ] **Step 1: Write the failing test**

Append:

```python
@pytest.mark.django_db
class TestReopenClearsScheduledDep:
    """Spec §9.3.5. When a feeder is reopened and the downstream dep
    is still scheduled, the resolver clears the dep's team slot."""

    def test_reopen_clears_final_home(self, django_user_model):
        user = django_user_model.objects.create_user("host")
        stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, final = m["SF1"], m["F"]

        _complete(sf1, 3, 1, user)
        resolve_downstream_placeholders(sf1)
        final.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id

        # Simulate #29 reopening SF1. F is still scheduled.
        Match.objects.filter(pk=sf1.pk).update(
            status=Match.Status.SCHEDULED,
            home_goals=None, away_goals=None,
            home_points=None, away_points=None,
            reported_by=None, reported_at=None,
        )
        sf1.refresh_from_db()

        written = resolve_downstream_placeholders(sf1)
        final.refresh_from_db()

        assert written == 2            # F home + 3RD home cleared
        assert final.home_team is None
```

- [ ] **Step 2: Run test**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestReopenClearsScheduledDep -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
test(soccer): resolver clears scheduled deps on feeder reopen (#24)

Pin the "re-opening a feeder clears dependents" acceptance
criterion for the common case: the reopened feeder returns
(None, None) via _winner_loser and the dep is still scheduled, so
its team slot is cleared without raising. Completes the re-open
behaviour pair with the raise path covered in the prior task.
EOF
```

---

## Task 9: 8-team SE multi-round propagation

Covers spec §9.3.2.

**Files:**
- Modify: `soccer/tests/test_fixtures_resolve.py`

- [ ] **Step 1: Write the failing test**

Append:

```python
@pytest.mark.django_db
class TestResolve8TeamSE:
    """Spec §9.3.2: multi-round propagation."""

    def test_qf_completions_fill_sfs_not_final(self, django_user_model):
        user = django_user_model.objects.create_user("host")
        stage, m = _se_stage(bracket_size=8, team_count=8)
        qf1, qf2, qf3, qf4 = m["QF1"], m["QF2"], m["QF3"], m["QF4"]
        sf1, sf2, final = m["SF1"], m["SF2"], m["F"]

        _complete(qf1, 2, 0, user)
        resolve_downstream_placeholders(qf1)
        sf1.refresh_from_db()
        assert sf1.home_team_id == qf1.home_team_id
        assert sf1.away_team is None
        final.refresh_from_db()
        assert final.home_team is None

        _complete(qf2, 1, 2, user)
        resolve_downstream_placeholders(qf2)
        sf1.refresh_from_db()
        assert sf1.away_team_id == qf2.away_team_id   # QF2 winner

        _complete(qf3, 3, 0, user)
        _complete(qf4, 0, 1, user)
        resolve_downstream_placeholders(qf3)
        resolve_downstream_placeholders(qf4)
        sf2.refresh_from_db()
        assert sf2.home_team_id == qf3.home_team_id
        assert sf2.away_team_id == qf4.away_team_id
        final.refresh_from_db()
        assert final.home_team is None                 # SFs not done
```

- [ ] **Step 2: Run test**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestResolve8TeamSE -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
test(soccer): resolver handles multi-round SE propagation (#24)

Pin spec §9.3.2: on an 8-team SE bracket, completing each QF fills
only the corresponding SF slot and leaves the final unresolved
until both SFs finalise. Verifies the resolver does not propagate
across round boundaries in a single call — each submission round
handles its own immediate dependents.
EOF
```

---

## Task 10: Forfeit feeder routing

Covers spec §9.3.7 (renumbered from 9.3.8 after dropping cancelled feeder test).

**Files:**
- Modify: `soccer/tests/test_fixtures_resolve.py`

- [ ] **Step 1: Write the failing test**

Append:

```python
@pytest.mark.django_db
class TestForfeitFeeder:
    """Spec §9.3.7."""

    def test_forfeit_home_awarded_routes_correctly(self, django_user_model):
        user = django_user_model.objects.create_user("host")
        stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, final, third = m["SF1"], m["F"], m["3RD"]

        t = stage.league.tournament
        # SF1 forfeited with home awarded. Goals stay null for
        # forfeit; points pair identifies the awarded side.
        sf1.status = Match.Status.FORFEITED
        sf1.home_points = t.points_win
        sf1.away_points = 0
        sf1.reported_by = user
        sf1.reported_at = datetime.datetime(
            2026, 4, 21, 10, 0, tzinfo=datetime.timezone.utc,
        )
        sf1.save()

        resolve_downstream_placeholders(sf1)

        final.refresh_from_db()
        third.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id      # winner
        assert third.home_team_id == sf1.away_team_id      # loser
```

- [ ] **Step 2: Run test**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestForfeitFeeder -v`
Expected: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
test(soccer): resolver routes forfeit feeders correctly (#24)

Pin points-first winner/loser rule for forfeit feeders: no goals
are recorded, so _winner_loser must rely on the canonical
(points_win, 0) pair. Verifies the awarded team advances into the
final and the forfeiting team drops to the bronze slot.
EOF
```

---

## Task 11: Concurrent resolution smoke test (PostgreSQL-only)

Covers spec §9.3.8. Optional for SQLite runs; marked `skipif`.

**Files:**
- Modify: `soccer/tests/test_fixtures_resolve.py`

- [ ] **Step 1: Write the failing test**

Append:

```python
import threading

from django.db import connection, transaction


@pytest.mark.django_db(transaction=True)
class TestConcurrentResolution:
    """Spec §9.3.8. Two feeders resolving into the same F must
    serialise on the dependent row."""

    @pytest.mark.skipif(
        connection.vendor != "postgresql",
        reason="select_for_update is a documented no-op on SQLite.",
    )
    def test_both_sfs_resolve_into_final(self, django_user_model):
        user = django_user_model.objects.create_user("host")
        stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, sf2, final = m["SF1"], m["SF2"], m["F"]
        _complete(sf1, 3, 1, user)
        _complete(sf2, 2, 0, user)

        errors = []

        def resolve(pk):
            try:
                with transaction.atomic():
                    feeder = Match.objects.select_for_update().get(pk=pk)
                    resolve_downstream_placeholders(feeder)
            except Exception as exc:  # pragma: no cover — debug aid
                errors.append(exc)

        t1 = threading.Thread(target=resolve, args=(sf1.pk,))
        t2 = threading.Thread(target=resolve, args=(sf2.pk,))
        t1.start(); t2.start()
        t1.join();  t2.join()

        assert not errors, errors
        final.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id
        assert final.away_team_id == sf2.home_team_id  # SF2 home won
```

- [ ] **Step 2: Run test**

Run: `uv run pytest soccer/tests/test_fixtures_resolve.py::TestConcurrentResolution -v`
Expected on SQLite: SKIP. Expected on PostgreSQL: PASS.

- [ ] **Step 3: Commit**

```bash
git add soccer/tests/test_fixtures_resolve.py
git commit -F - <<'EOF'
test(soccer): resolver concurrent smoke test (PostgreSQL-only) (#24)

Pin spec §9.3.8: two threads each finalise a different feeder that
resolves into the same F. select_for_update on the dependent row
serialises the two writers so both slots end up correct. Skipped
on SQLite where SELECT FOR UPDATE is a documented no-op.
EOF
```

---

## Task 12: Full-suite regression sweep

Confirm nothing upstream broke.

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest -x`
Expected: all tests PASS. If any unrelated failures surface, diagnose and fix in a follow-up task (do not squash unrelated changes into #24's commits).

- [ ] **Step 2: Confirm issue AC is covered**

Map each AC bullet to a committed task:

- Function signature + transactional context: Task 4.
- Tournament-wide placeholder query: Task 4.
- Winner/loser team set + version bump: Tasks 4, 9, 10.
- Idempotent: Task 5.
- 4-team SE bracket: Task 4.
- 8-team SE bracket: Task 9.
- Third-place match resolution: Task 6.
- Re-opening feeder clears dependents: Task 8 (clear scheduled dep) + Task 7 (raise on completed dep).

If any AC is not pinned, open a plan addendum task before closing the PR.

---

## Self-review (run before PR)

- **Spec coverage:** every §3–§9 requirement in `docs/superpowers/specs/2026-04-21-placeholder-resolution-design.md` has a test or task above (Task 12 §2 maps the AC bullets explicitly).
- **Placeholders:** no "TBD" / "TODO" markers; Task 2's transient `# TODO: implement` is replaced by Task 3's implementation in the same branch (not a shipped marker).
- **Type consistency:** `_winner_loser` signature is consistent across Tasks 3 and 4; `_set_if_changed(dep, attr, want) -> bool` is consistent across Tasks 4 onward; `resolve_downstream_placeholders(match, *, actor=None) -> int` is consistent everywhere.
- **Grammar constants:** `_WINNER_PREFIX` / `_RUNNERUP_PREFIX` land in Task 2 and are used unchanged in Task 4; the literals match `soccer/fixtures/single_elim.py` (`"Winner of "` and `"Runner-up of "`).
