# Referee Models Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Translate spec §5.2's Referee family (four models) into working Django models, admin, and factories per issue #17 acceptance criteria.

**Architecture:** Four models added to `soccer/models.py` with Python-level cross-tournament validation (matches `Match._record_fk_invariants` style). DB-level guarantees: unique constraints on the M2M through tables, `ends_at > starts_at` on availability. `Referee.notes` is hidden (not read-only) for non-host admin users via `RefereeAdmin.get_fields`.

**Tech Stack:** Django 6.0, factory-boy, pytest-django. Managed by `uv`.

**Design spec:** `docs/superpowers/specs/2026-04-20-referee-models-design.md`

---

## File Structure

Files created or modified in this plan:

| Path | Action | Responsibility |
|---|---|---|
| `soccer/models.py` | Modify (append) | Add four model classes; keep module ordering consistent with existing `Match` placement |
| `soccer/admin.py` | Modify | Register four `ModelAdmin` classes; implement `notes` visibility gate on `RefereeAdmin` |
| `soccer/tests/factories.py` | Modify (append) | Four factories with defaults that satisfy cross-tournament invariants |
| `soccer/migrations/0006_referee.py` | Create | Add `Referee` table |
| `soccer/migrations/0007_refereeavailability.py` | Create | Add `RefereeAvailability` + check + index |
| `soccer/migrations/0008_refereeleagueeligibility.py` | Create | Add `RefereeLeagueEligibility` + unique |
| `soccer/migrations/0009_refereeteamconflict.py` | Create | Add `RefereeTeamConflict` + unique |
| `soccer/tests/test_referee_models.py` | Create | Unit tests for all four models (shape, clean, constraints) |
| `soccer/tests/test_admin.py` | Modify | Extend with admin smoke tests + `notes`-visibility gate tests |

One migration per model matches the existing pattern
(`0004_venueavailability`, `0005_match` are each single-model
migrations).

---

## Task 1: `Referee` model + factory + migration + tests

**Files:**
- Modify: `soccer/models.py` (append new class after `Match` and before the `auditlog.register(Match)` line)
- Modify: `soccer/tests/factories.py` (append `RefereeFactory`)
- Create: `soccer/migrations/0006_referee.py` (via `makemigrations`)
- Create: `soccer/tests/test_referee_models.py`

- [ ] **Step 1: Create the test file with failing tests for `Referee`**

Create `soccer/tests/test_referee_models.py`:

```python
"""Unit tests for the Referee family of soccer models."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import F

from core.tests.factories import TournamentFactory
from soccer.models import Referee


# ---------------------------------------------------------------------------
# Referee
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_referee_create_minimal():
    from soccer.tests.factories import RefereeFactory

    t = TournamentFactory()
    ref = RefereeFactory(tournament=t, first_name="Ada", last_name="Lovelace")
    ref.full_clean()
    ref.save()
    assert ref.pk is not None
    assert ref.active is True
    assert ref.position is None
    assert ref.notes == ""


@pytest.mark.django_db
def test_referee_str_is_last_comma_first():
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory(first_name="Ada", last_name="Lovelace")
    assert str(ref) == "Lovelace, Ada"


@pytest.mark.django_db
def test_referee_notes_max_length_1000_enforced_by_full_clean():
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory.build(notes="x" * 1001, tournament=TournamentFactory())
    with pytest.raises(ValidationError) as exc:
        ref.full_clean()
    assert "notes" in exc.value.error_dict


@pytest.mark.django_db
def test_referee_notes_max_length_1000_allows_exactly_1000():
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory.build(notes="x" * 1000, tournament=TournamentFactory())
    ref.full_clean()  # must not raise


@pytest.mark.django_db
def test_referee_position_must_be_at_least_1():
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory.build(position=0, tournament=TournamentFactory())
    with pytest.raises(ValidationError) as exc:
        ref.full_clean()
    assert "position" in exc.value.error_dict


@pytest.mark.django_db
def test_referee_default_ordering_position_nulls_last():
    """Default ordering: position ascending with NULLs last, then
    last_name, first_name, id. Tests stable cross-backend behavior via
    F().asc(nulls_last=True)."""
    from soccer.tests.factories import RefereeFactory

    t = TournamentFactory()
    a = RefereeFactory(tournament=t, position=None, last_name="Bravo", first_name="Z")
    b = RefereeFactory(tournament=t, position=1, last_name="Charlie", first_name="Y")
    c = RefereeFactory(tournament=t, position=None, last_name="Alpha", first_name="X")
    d = RefereeFactory(tournament=t, position=2, last_name="Delta", first_name="W")

    ordered = list(Referee.objects.filter(tournament=t))
    # position=1 first, then position=2, then NULLs ordered by last_name
    assert ordered == [b, d, c, a]
```

- [ ] **Step 2: Run the tests — they should fail with `ImportError` on `Referee`**

Run: `uv run pytest soccer/tests/test_referee_models.py -v`
Expected: collection error / `ImportError: cannot import name 'Referee' from 'soccer.models'`.

- [ ] **Step 3: Add the `Referee` model class to `soccer/models.py`**

Append at the bottom of `soccer/models.py`, **before** the
`from auditlog.registry import auditlog` block (that block must
remain the last thing in the file). Add `F` to the existing
`from django.db import models` import by using `models.F` — no new
import needed. Also add `MinValueValidator` — it's already imported
at the top of the file.

```python
# ---------------------------------------------------------------------------
# Referee family — spec §5.2
# ---------------------------------------------------------------------------


class Referee(models.Model):
    """A referee registered for a tournament.

    Referees are scoped to a single tournament; cross-tournament
    assignments are prohibited by design. ``notes`` is host-only
    operational free-text with a 1000-char ceiling and a PII warning
    in the help text — never exposed to editors, public views, or
    API responses (spec §14).
    """

    tournament = models.ForeignKey(
        "core.Tournament",
        on_delete=models.CASCADE,
        related_name="referees",
    )
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Seniority ranking for display ordering (ties allowed).",
    )
    notes = models.TextField(
        blank=True,
        default="",
        max_length=1000,
        help_text=(
            "Operational notes only. Do NOT store passport numbers, "
            "emergency contacts, or other sensitive personal data."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # NULLs-last ordering is pinned via F().asc(nulls_last=True) so
        # SQLite (default NULLs-first) and PostgreSQL (default NULLs-last)
        # render the changelist identically. Tie-breaks fall through to
        # last_name, first_name, id so display is deterministic.
        ordering = [
            models.F("position").asc(nulls_last=True),
            "last_name",
            "first_name",
            "id",
        ]

    def __str__(self):
        return f"{self.last_name}, {self.first_name}"
```

- [ ] **Step 4: Append `RefereeFactory` to `soccer/tests/factories.py`**

Add the import at the top (next to existing `core.tests.factories` import):

```python
from core.tests.factories import StageFactory, TeamFactory, TournamentFactory, VenueFactory
```

Then append at the bottom of the file:

```python
class RefereeFactory(factory.django.DjangoModelFactory):
    """Builds a ``Referee`` scoped to a freshly-created tournament. Override
    ``tournament=`` to pin multiple referees to the same tournament."""

    class Meta:
        model = "soccer.Referee"

    tournament = factory.SubFactory(TournamentFactory)
    first_name = factory.Sequence(lambda n: f"Ref{n}")
    last_name = factory.Sequence(lambda n: f"Surname{n}")
```

- [ ] **Step 5: Generate the migration**

Run: `uv run python manage.py makemigrations soccer --name referee`
Expected: Creates `soccer/migrations/0006_referee.py`. Inspect it;
it should contain a single `CreateModel` op for `Referee` with the
fields above and no other changes.

- [ ] **Step 6: Run the tests — they should pass**

Run: `uv run pytest soccer/tests/test_referee_models.py -v`
Expected: 6 passed.

- [ ] **Step 7: Commit**

```bash
git add soccer/models.py soccer/tests/factories.py soccer/tests/test_referee_models.py soccer/migrations/0006_referee.py
git commit -F - <<'EOF'
feat(soccer): Referee model (#17)

Adds the Referee model per spec §5.2: tournament-scoped, host-only
`notes` field (1000-char ceiling, PII warning help text), optional
seniority `position` gated at >= 1 by MinValueValidator.

- Default Meta.ordering pins NULLs-last via F().asc(nulls_last=True)
  so SQLite and PostgreSQL agree on the changelist order.
- `__str__` returns "Last, First" for admin/autocomplete readability.
- RefereeFactory ships with sequence-generated names and a fresh
  tournament subfactory; callers pin tournament explicitly when they
  need multiple referees in one event.
EOF
```

---

## Task 2: `RefereeAvailability` model + factory + migration + tests

**Files:**
- Modify: `soccer/models.py` (append after `Referee`)
- Modify: `soccer/tests/factories.py` (append `RefereeAvailabilityFactory`)
- Create: `soccer/migrations/0007_refereeavailability.py`
- Modify: `soccer/tests/test_referee_models.py` (append RefereeAvailability section)

- [ ] **Step 1: Append failing tests to `soccer/tests/test_referee_models.py`**

Append at the bottom of the file:

```python
# ---------------------------------------------------------------------------
# RefereeAvailability
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_refereeavailability_create_inside_tournament_ok():
    from soccer.tests.factories import RefereeAvailabilityFactory

    av = RefereeAvailabilityFactory()
    av.full_clean()
    av.save()
    assert av.pk is not None


@pytest.mark.django_db
def test_refereeavailability_ends_before_start_rejected_by_full_clean():
    import datetime
    from django.utils import timezone

    from soccer.tests.factories import RefereeFactory, RefereeAvailabilityFactory

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(ref.tournament.start_date, datetime.time(10, 0))
    )
    av = RefereeAvailabilityFactory.build(
        referee=ref, starts_at=start, ends_at=start - datetime.timedelta(minutes=1)
    )
    with pytest.raises(ValidationError):
        av.full_clean()


@pytest.mark.django_db
def test_refereeavailability_ends_equal_start_rejected_by_db():
    """The CheckConstraint is the DB-level backstop against bulk paths
    that bypass full_clean()."""
    import datetime
    from django.utils import timezone

    from soccer.models import RefereeAvailability
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(ref.tournament.start_date, datetime.time(10, 0))
    )
    with pytest.raises(IntegrityError):
        RefereeAvailability.objects.create(referee=ref, starts_at=start, ends_at=start)


@pytest.mark.django_db
def test_refereeavailability_window_fully_before_tournament_rejected():
    import datetime
    from django.utils import timezone

    from soccer.tests.factories import RefereeFactory, RefereeAvailabilityFactory

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(
            ref.tournament.start_date - datetime.timedelta(days=3),
            datetime.time(9, 0),
        )
    )
    av = RefereeAvailabilityFactory.build(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=2)
    )
    with pytest.raises(ValidationError) as exc:
        av.full_clean()
    assert "__all__" in exc.value.error_dict or "starts_at" in exc.value.error_dict


@pytest.mark.django_db
def test_refereeavailability_window_fully_after_tournament_rejected():
    import datetime
    from django.utils import timezone

    from soccer.tests.factories import RefereeFactory, RefereeAvailabilityFactory

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(
            ref.tournament.end_date + datetime.timedelta(days=3),
            datetime.time(9, 0),
        )
    )
    av = RefereeAvailabilityFactory.build(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=2)
    )
    with pytest.raises(ValidationError):
        av.full_clean()


@pytest.mark.django_db
def test_refereeavailability_partially_overlapping_tournament_ok():
    """A window that straddles the tournament's start boundary is fine."""
    import datetime
    from django.utils import timezone

    from soccer.tests.factories import RefereeFactory, RefereeAvailabilityFactory

    ref = RefereeFactory()
    start = timezone.make_aware(
        datetime.datetime.combine(
            ref.tournament.start_date - datetime.timedelta(hours=2),
            datetime.time(22, 0),
        )
    )
    av = RefereeAvailabilityFactory.build(
        referee=ref, starts_at=start, ends_at=start + datetime.timedelta(hours=12)
    )
    av.full_clean()  # must not raise


@pytest.mark.django_db
def test_refereeavailability_multiple_windows_per_referee_allowed():
    from soccer.tests.factories import RefereeFactory, RefereeAvailabilityFactory

    ref = RefereeFactory()
    RefereeAvailabilityFactory(referee=ref)
    RefereeAvailabilityFactory(referee=ref)
    assert ref.availability.count() == 2
```

- [ ] **Step 2: Run the new tests — they should fail at import**

Run: `uv run pytest soccer/tests/test_referee_models.py -v -k "refereeavailability"`
Expected: `ImportError: cannot import name 'RefereeAvailability'`.

- [ ] **Step 3: Append `RefereeAvailability` to `soccer/models.py`**

Append after the `Referee` class:

```python
class RefereeAvailability(models.Model):
    """One availability window for a referee (timezone-aware datetimes).

    Unlike ``VenueAvailability`` (date + naive times), referee windows
    are stored as aware datetimes because the auto-placement algorithm
    (#26) operates on absolute instants, not local wall-clock times.
    ``clean()`` rejects windows that fall fully outside the owning
    tournament's date range (interpreted in ``tournament.timezone``) —
    partial overlaps are allowed.
    """

    referee = models.ForeignKey(
        Referee,
        on_delete=models.CASCADE,
        related_name="availability",
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["referee", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_refereeavail_ends_after_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["referee", "starts_at"],
                name="soccer_refereeavail_ref_start_idx",
            ),
        ]

    def __str__(self):
        return f"{self.referee} {self.starts_at:%Y-%m-%d %H:%M}–{self.ends_at:%H:%M}"

    def clean(self):
        """Reject windows fully outside the tournament's date range.

        ``[start_date 00:00 local, end_date+1 00:00 local)`` is the
        allowed envelope — partial overlaps are fine so hosts can store
        a "night-before arrival" window that starts 22:00 the day before.
        """
        super().clean()
        if self.referee_id is None or self.starts_at is None or self.ends_at is None:
            return
        import datetime
        import zoneinfo

        t = self.referee.tournament
        tz = zoneinfo.ZoneInfo(t.timezone)
        window_start_local = datetime.datetime.combine(
            t.start_date, datetime.time(0, 0), tzinfo=tz
        )
        window_end_local = datetime.datetime.combine(
            t.end_date + datetime.timedelta(days=1), datetime.time(0, 0), tzinfo=tz
        )
        if self.ends_at <= window_start_local or self.starts_at >= window_end_local:
            raise ValidationError(
                {
                    "__all__": (
                        "Availability window is fully outside the tournament's "
                        f"date range [{t.start_date} .. {t.end_date}] "
                        f"({t.timezone})."
                    )
                }
            )
```

- [ ] **Step 4: Append `RefereeAvailabilityFactory` to `soccer/tests/factories.py`**

```python
class RefereeAvailabilityFactory(factory.django.DjangoModelFactory):
    """Builds a window inside the referee's tournament so factory-built
    rows don't trip the outside-range soft reject. Default window:
    09:00–12:00 in the tournament's timezone on ``start_date``.
    Callers that test the outside-range path should pass
    ``starts_at=`` and ``ends_at=`` explicitly."""

    class Meta:
        model = "soccer.RefereeAvailability"

    referee = factory.SubFactory(RefereeFactory)

    @factory.lazy_attribute
    def starts_at(self):
        import zoneinfo

        tz = zoneinfo.ZoneInfo(self.referee.tournament.timezone)
        return datetime.datetime.combine(
            self.referee.tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )

    @factory.lazy_attribute
    def ends_at(self):
        return self.starts_at + datetime.timedelta(hours=3)
```

- [ ] **Step 5: Generate the migration**

Run: `uv run python manage.py makemigrations soccer --name refereeavailability`
Expected: Creates `soccer/migrations/0007_refereeavailability.py`.

- [ ] **Step 6: Run all tests — availability tests pass**

Run: `uv run pytest soccer/tests/test_referee_models.py -v`
Expected: 13 passed (6 from Task 1 + 7 new).

- [ ] **Step 7: Commit**

```bash
git add soccer/models.py soccer/tests/factories.py soccer/tests/test_referee_models.py soccer/migrations/0007_refereeavailability.py
git commit -F - <<'EOF'
feat(soccer): RefereeAvailability model (#17)

Adds timezone-aware availability windows per spec §5.2. A DB
CheckConstraint enforces `ends_at > starts_at`; Python `clean()`
soft-rejects windows that fall fully outside the tournament's date
range interpreted in the tournament's own timezone.

- Multiple windows per referee are allowed (spec comment); partial
  overlaps with the tournament window are fine so hosts can model
  arrive-the-night-before scenarios.
- (referee, starts_at) gets an index to support the auto-placement
  query in #26 without a post-hoc migration.
- Factory defaults to a 09:00–12:00 tournament-timezone window on
  start_date; tests that exercise the outside-range path pass
  starts_at/ends_at explicitly.
EOF
```

---

## Task 3: `RefereeLeagueEligibility` model + factory + migration + tests

**Files:**
- Modify: `soccer/models.py` (append after `RefereeAvailability`)
- Modify: `soccer/tests/factories.py` (append `RefereeLeagueEligibilityFactory`)
- Create: `soccer/migrations/0008_refereeleagueeligibility.py`
- Modify: `soccer/tests/test_referee_models.py` (append section)

- [ ] **Step 1: Append failing tests**

Append to `soccer/tests/test_referee_models.py`:

```python
# ---------------------------------------------------------------------------
# RefereeLeagueEligibility
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_refereeleagueeligibility_create_same_tournament_ok():
    from core.tests.factories import LeagueFactory
    from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

    ref = RefereeFactory()
    league = LeagueFactory(tournament=ref.tournament)
    elig = RefereeLeagueEligibilityFactory(referee=ref, league=league)
    elig.full_clean()
    assert elig.pk is not None


@pytest.mark.django_db
def test_refereeleagueeligibility_duplicate_referee_league_rejected():
    from soccer.models import RefereeLeagueEligibility
    from soccer.tests.factories import RefereeLeagueEligibilityFactory

    e = RefereeLeagueEligibilityFactory()
    with pytest.raises(IntegrityError):
        RefereeLeagueEligibility.objects.create(referee=e.referee, league=e.league)


@pytest.mark.django_db
def test_refereeleagueeligibility_league_in_different_tournament_rejected():
    from core.tests.factories import LeagueFactory, TournamentFactory
    from soccer.models import RefereeLeagueEligibility
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory()
    other_league = LeagueFactory(tournament=TournamentFactory())
    elig = RefereeLeagueEligibility(referee=ref, league=other_league)
    with pytest.raises(ValidationError) as exc:
        elig.full_clean()
    # The error attaches to `league` for targeted admin display.
    assert "league" in exc.value.error_dict
```

- [ ] **Step 2: Run — fails at import**

Run: `uv run pytest soccer/tests/test_referee_models.py -v -k "refereeleagueeligibility"`
Expected: ImportError.

- [ ] **Step 3: Append `RefereeLeagueEligibility` to `soccer/models.py`**

```python
class RefereeLeagueEligibility(models.Model):
    """Which leagues within the referee's tournament this referee may
    officiate. Enforcement at assignment time lives in #18."""

    referee = models.ForeignKey(
        Referee,
        on_delete=models.CASCADE,
        related_name="league_eligibilities",
    )
    league = models.ForeignKey(
        "core.League",
        on_delete=models.CASCADE,
        related_name="referee_eligibilities",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["referee", "league", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["referee", "league"],
                name="soccer_refereeleagueelig_ref_league_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.referee} ↔ {self.league}"

    def clean(self):
        """Cross-tournament invariant: league must belong to referee's
        tournament. Python-only per spec design doc Q1."""
        super().clean()
        if self.referee_id is None or self.league_id is None:
            return
        if self.league.tournament_id != self.referee.tournament_id:
            raise ValidationError(
                {
                    "league": (
                        "League must belong to the referee's tournament "
                        f"(referee tournament={self.referee.tournament_id}, "
                        f"league tournament={self.league.tournament_id})."
                    )
                }
            )
```

- [ ] **Step 4: Append `RefereeLeagueEligibilityFactory` to `soccer/tests/factories.py`**

Add import at top of file (next to existing core factories import):

```python
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory, VenueFactory
```

Then append:

```python
class RefereeLeagueEligibilityFactory(factory.django.DjangoModelFactory):
    """Creates an eligibility pointing at a fresh League that's pinned
    to the referee's tournament so the cross-tournament invariant in
    clean() passes by default."""

    class Meta:
        model = "soccer.RefereeLeagueEligibility"

    referee = factory.SubFactory(RefereeFactory)
    league = factory.LazyAttribute(lambda o: LeagueFactory(tournament=o.referee.tournament))
```

- [ ] **Step 5: Generate migration**

Run: `uv run python manage.py makemigrations soccer --name refereeleagueeligibility`
Expected: Creates `soccer/migrations/0008_refereeleagueeligibility.py`.

- [ ] **Step 6: Run tests**

Run: `uv run pytest soccer/tests/test_referee_models.py -v`
Expected: 16 passed.

- [ ] **Step 7: Commit**

```bash
git add soccer/models.py soccer/tests/factories.py soccer/tests/test_referee_models.py soccer/migrations/0008_refereeleagueeligibility.py
git commit -F - <<'EOF'
feat(soccer): RefereeLeagueEligibility model (#17)

M2M through-model tying a Referee to the subset of Leagues they may
officiate within their tournament. Uniqueness is enforced at the DB
level; the cross-tournament invariant (league.tournament ==
referee.tournament) is enforced in Python `clean()` per the design
doc's Q1 decision, matching `Match._record_fk_invariants` style.

- Error attaches to `league` so the admin form highlights the right
  field rather than collapsing into __all__.
- Factory builds a League pinned to the referee's tournament so the
  default cross-tournament invariant passes without boilerplate in
  every test.
EOF
```

---

## Task 4: `RefereeTeamConflict` model + factory + migration + tests

**Files:**
- Modify: `soccer/models.py` (append after `RefereeLeagueEligibility`)
- Modify: `soccer/tests/factories.py` (append `RefereeTeamConflictFactory`)
- Create: `soccer/migrations/0009_refereeteamconflict.py`
- Modify: `soccer/tests/test_referee_models.py` (append section)

- [ ] **Step 1: Append failing tests**

Append:

```python
# ---------------------------------------------------------------------------
# RefereeTeamConflict
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_refereeteamconflict_create_same_tournament_ok():
    from core.tests.factories import LeagueFactory, TeamFactory
    from soccer.tests.factories import RefereeFactory, RefereeTeamConflictFactory

    ref = RefereeFactory()
    team = TeamFactory(league=LeagueFactory(tournament=ref.tournament))
    conflict = RefereeTeamConflictFactory(referee=ref, team=team, reason="family member")
    conflict.full_clean()
    assert conflict.pk is not None


@pytest.mark.django_db
def test_refereeteamconflict_reason_optional():
    from soccer.tests.factories import RefereeTeamConflictFactory

    c = RefereeTeamConflictFactory(reason="")
    c.full_clean()
    assert c.reason == ""


@pytest.mark.django_db
def test_refereeteamconflict_duplicate_referee_team_rejected():
    from soccer.models import RefereeTeamConflict
    from soccer.tests.factories import RefereeTeamConflictFactory

    c = RefereeTeamConflictFactory()
    with pytest.raises(IntegrityError):
        RefereeTeamConflict.objects.create(referee=c.referee, team=c.team)


@pytest.mark.django_db
def test_refereeteamconflict_team_in_different_tournament_rejected():
    from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
    from soccer.models import RefereeTeamConflict
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory()
    other_team = TeamFactory(league=LeagueFactory(tournament=TournamentFactory()))
    conflict = RefereeTeamConflict(referee=ref, team=other_team)
    with pytest.raises(ValidationError) as exc:
        conflict.full_clean()
    assert "team" in exc.value.error_dict
```

- [ ] **Step 2: Run — fails at import**

Run: `uv run pytest soccer/tests/test_referee_models.py -v -k "refereeteamconflict"`
Expected: ImportError.

- [ ] **Step 3: Append `RefereeTeamConflict` to `soccer/models.py`**

```python
class RefereeTeamConflict(models.Model):
    """Teams this referee must not officiate ("cannot host"). Reason is
    optional free text — the auto-placement algorithm (#26) reads only
    (referee, team); the reason exists for host bookkeeping."""

    referee = models.ForeignKey(
        Referee,
        on_delete=models.CASCADE,
        related_name="conflicts",
    )
    team = models.ForeignKey(
        "core.Team",
        on_delete=models.CASCADE,
        related_name="referee_conflicts",
    )
    reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["referee", "team", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["referee", "team"],
                name="soccer_refereeteamconflict_ref_team_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.referee} ✗ {self.team}"

    def clean(self):
        """Cross-tournament invariant: team must belong to a league in
        the referee's tournament."""
        super().clean()
        if self.referee_id is None or self.team_id is None:
            return
        if self.team.league.tournament_id != self.referee.tournament_id:
            raise ValidationError(
                {
                    "team": (
                        "Team must belong to a league in the referee's "
                        f"tournament (referee tournament="
                        f"{self.referee.tournament_id}, team tournament="
                        f"{self.team.league.tournament_id})."
                    )
                }
            )
```

- [ ] **Step 4: Append `RefereeTeamConflictFactory` to `soccer/tests/factories.py`**

```python
class RefereeTeamConflictFactory(factory.django.DjangoModelFactory):
    """Creates a conflict whose team lives in a fresh League in the
    referee's tournament so the cross-tournament invariant holds."""

    class Meta:
        model = "soccer.RefereeTeamConflict"

    referee = factory.SubFactory(RefereeFactory)
    team = factory.LazyAttribute(
        lambda o: TeamFactory(league=LeagueFactory(tournament=o.referee.tournament))
    )
```

- [ ] **Step 5: Generate migration**

Run: `uv run python manage.py makemigrations soccer --name refereeteamconflict`
Expected: Creates `soccer/migrations/0009_refereeteamconflict.py`.

- [ ] **Step 6: Run full soccer test suite to catch regressions**

Run: `uv run pytest soccer/ -v`
Expected: all previously passing tests still pass + 20 new ones (4 tasks × 5-ish tests).

- [ ] **Step 7: Commit**

```bash
git add soccer/models.py soccer/tests/factories.py soccer/tests/test_referee_models.py soccer/migrations/0009_refereeteamconflict.py
git commit -F - <<'EOF'
feat(soccer): RefereeTeamConflict model (#17)

"Cannot host" linkage per spec §5.2. Reason is optional free text;
uniqueness on (referee, team) is DB-enforced. Cross-tournament
invariant (team.league.tournament == referee.tournament) is enforced
in Python `clean()` and attaches to `team` for targeted admin display.

- The auto-placement algorithm (#26) reads only (referee, team); the
  reason field exists for host bookkeeping and is not exposed publicly.
- Factory pins team into a fresh League inside the referee's
  tournament so default-built rows satisfy the invariant.
EOF
```

---

## Task 5: Admin registration for all four models + smoke tests

**Files:**
- Modify: `soccer/admin.py`
- Modify: `soccer/tests/test_admin.py`

- [ ] **Step 1: Append failing smoke tests to `soccer/tests/test_admin.py`**

Append:

```python
# ---------------------------------------------------------------------------
# Referee family admin smoke tests
# ---------------------------------------------------------------------------

from soccer.tests.factories import (
    RefereeFactory,
    RefereeAvailabilityFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
)


@pytest.mark.django_db
def test_referee_changelist_loads(admin_client):
    RefereeFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_referee_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_referee_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:soccer_referee_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_referee_change_form_loads(admin_client):
    ref = RefereeFactory()
    response = admin_client.get(reverse("admin:soccer_referee_change", args=[ref.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_refereeavailability_changelist_loads(admin_client):
    RefereeAvailabilityFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_refereeavailability_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_refereeleagueeligibility_changelist_loads(admin_client):
    RefereeLeagueEligibilityFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_refereeleagueeligibility_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_refereeteamconflict_changelist_loads(admin_client):
    RefereeTeamConflictFactory.create_batch(3)
    response = admin_client.get(reverse("admin:soccer_refereeteamconflict_changelist"))
    assert response.status_code == 200
```

- [ ] **Step 2: Run tests — they should fail with `NoReverseMatch`**

Run: `uv run pytest soccer/tests/test_admin.py -v -k "referee"`
Expected: 6 failures, each `NoReverseMatch: 'admin:soccer_referee_...'`.

- [ ] **Step 3: Register the four ModelAdmins in `soccer/admin.py`**

Update imports at the top:

```python
from django.contrib import admin
from django.db import models

from soccer.models import (
    Match,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
    SoccerStageConfig,
    VenueAvailability,
)
```

Append at the end of the file:

```python
@admin.register(Referee)
class RefereeAdmin(admin.ModelAdmin):
    list_display = (
        "last_name",
        "first_name",
        "tournament",
        "position",
        "active",
    )
    list_filter = ("tournament", "active")
    list_select_related = ("tournament",)
    # `notes` intentionally excluded from search_fields — it is host-only
    # and must not be indexed into the admin search surface that editors
    # can observe via URL guessing or shared screens.
    search_fields = ("last_name", "first_name")
    autocomplete_fields = ("tournament",)
    readonly_fields = ("created_at",)
    ordering = (
        models.F("position").asc(nulls_last=True),
        "last_name",
        "first_name",
        "id",
    )


@admin.register(RefereeAvailability)
class RefereeAvailabilityAdmin(admin.ModelAdmin):
    list_display = ("referee", "starts_at", "ends_at")
    list_filter = ("referee__tournament",)
    list_select_related = ("referee", "referee__tournament")
    search_fields = ("referee__last_name", "referee__first_name")
    autocomplete_fields = ("referee",)
    readonly_fields = ("created_at",)


@admin.register(RefereeLeagueEligibility)
class RefereeLeagueEligibilityAdmin(admin.ModelAdmin):
    list_display = ("referee", "league")
    list_filter = ("league__tournament", "league")
    list_select_related = ("referee", "league", "league__tournament")
    search_fields = ("referee__last_name", "referee__first_name", "league__name")
    autocomplete_fields = ("referee", "league")
    readonly_fields = ("created_at",)


@admin.register(RefereeTeamConflict)
class RefereeTeamConflictAdmin(admin.ModelAdmin):
    list_display = ("referee", "team", "reason")
    list_filter = ("team__league__tournament",)
    list_select_related = ("referee", "team", "team__league", "team__league__tournament")
    search_fields = ("referee__last_name", "referee__first_name", "team__name")
    autocomplete_fields = ("referee", "team")
    readonly_fields = ("created_at",)
```

**Note:** `RefereeAdmin.search_fields = ("last_name", "first_name")`
is the shape `autocomplete_fields` on other admins expects. The
`autocomplete_fields=("referee",)` on the three child admins relies
on this.

- [ ] **Step 4: Run tests — they should pass**

Run: `uv run pytest soccer/tests/test_admin.py -v -k "referee"`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add soccer/admin.py soccer/tests/test_admin.py
git commit -F - <<'EOF'
feat(soccer): admin registration for Referee family (#17)

Registers all four models with autocomplete_fields on FKs and
list_select_related tuned to avoid N+1s on the changelist (mirrors the
Match/VenueAvailability admins). `notes` is not yet host-gated here —
that ships in the next commit alongside the visibility-gate tests.

- RefereeAdmin.search_fields deliberately excludes `notes` so editors
  cannot recover content via search-URL guessing even if
  get_fields()-based gating is ever misconfigured.
- ordering on the changelist uses F("position").asc(nulls_last=True) so
  the list view matches Meta.ordering and behaves the same on SQLite
  and PostgreSQL.
EOF
```

---

## Task 6: Host-only `notes` visibility gate on `RefereeAdmin`

**Files:**
- Modify: `soccer/admin.py` (add `get_fields` override + helper to `RefereeAdmin`)
- Modify: `soccer/tests/test_admin.py`

- [ ] **Step 1: Append failing gate tests to `soccer/tests/test_admin.py`**

Append at the bottom:

```python
# ---------------------------------------------------------------------------
# Referee.notes visibility gate (Q2 from design doc)
# ---------------------------------------------------------------------------

from django.contrib import admin as django_admin
from django.test import RequestFactory

from core.models import TournamentMembership
from core.tests.factories import (
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Referee


def _make_request(user):
    """Build a bare-minimum request object good enough for get_fields."""
    rf = RequestFactory()
    request = rf.get("/admin/")
    request.user = user
    return request


@pytest.mark.django_db
def test_notes_visible_to_superuser_on_change_form(admin_user):
    ref = RefereeFactory()
    ma = django_admin.site._registry[Referee]
    fields = ma.get_fields(_make_request(admin_user), ref)
    assert "notes" in fields


@pytest.mark.django_db
def test_notes_visible_to_superuser_on_add_form(admin_user):
    ma = django_admin.site._registry[Referee]
    fields = ma.get_fields(_make_request(admin_user), obj=None)
    assert "notes" in fields


@pytest.mark.django_db
def test_notes_hidden_from_editor_on_change_form():
    ref = RefereeFactory()
    editor = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=editor, tournament=ref.tournament, role=TournamentMembership.Role.EDITOR
    )
    ma = django_admin.site._registry[Referee]
    fields = ma.get_fields(_make_request(editor), ref)
    assert "notes" not in fields


@pytest.mark.django_db
def test_notes_visible_to_host_of_same_tournament_on_change_form():
    ref = RefereeFactory()
    host = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=host, tournament=ref.tournament, role=TournamentMembership.Role.HOST
    )
    ma = django_admin.site._registry[Referee]
    fields = ma.get_fields(_make_request(host), ref)
    assert "notes" in fields


@pytest.mark.django_db
def test_notes_hidden_from_host_of_other_tournament_on_change_form():
    """A host of tournament A viewing a referee from tournament B does
    NOT see notes — host privilege is per-tournament."""
    ref = RefereeFactory()
    other_tournament = TournamentFactory()
    host = UserFactory(is_staff=True)
    TournamentMembershipFactory(
        user=host, tournament=other_tournament, role=TournamentMembership.Role.HOST
    )
    ma = django_admin.site._registry[Referee]
    fields = ma.get_fields(_make_request(host), ref)
    assert "notes" not in fields


@pytest.mark.django_db
def test_notes_visible_on_add_form_to_user_with_any_host_membership():
    """On the add form we have no obj to check per-tournament host
    status against, so any existing host membership qualifies."""
    host = UserFactory(is_staff=True)
    TournamentMembershipFactory(user=host, role=TournamentMembership.Role.HOST)
    ma = django_admin.site._registry[Referee]
    fields = ma.get_fields(_make_request(host), obj=None)
    assert "notes" in fields


@pytest.mark.django_db
def test_notes_hidden_on_add_form_to_user_with_only_editor_membership():
    editor = UserFactory(is_staff=True)
    TournamentMembershipFactory(user=editor, role=TournamentMembership.Role.EDITOR)
    ma = django_admin.site._registry[Referee]
    fields = ma.get_fields(_make_request(editor), obj=None)
    assert "notes" not in fields
```

- [ ] **Step 2: Run — 5 of 7 should fail (superuser tests already pass by accident)**

Run: `uv run pytest soccer/tests/test_admin.py::test_notes_hidden_from_editor_on_change_form -v`
Expected: FAIL (`notes` still in fields).

- [ ] **Step 3: Add the `get_fields` gate to `RefereeAdmin` in `soccer/admin.py`**

Update the `RefereeAdmin` class to add the helper and override. The
full class should now read:

```python
@admin.register(Referee)
class RefereeAdmin(admin.ModelAdmin):
    list_display = (
        "last_name",
        "first_name",
        "tournament",
        "position",
        "active",
    )
    list_filter = ("tournament", "active")
    list_select_related = ("tournament",)
    search_fields = ("last_name", "first_name")
    autocomplete_fields = ("tournament",)
    readonly_fields = ("created_at",)
    ordering = (
        models.F("position").asc(nulls_last=True),
        "last_name",
        "first_name",
        "id",
    )

    def _user_can_see_notes(self, request, obj):
        """Host-only visibility gate for ``notes`` (spec §14 + design Q2).

        - Superusers always see the field.
        - On the change form (obj is set), require a host membership in
          THAT referee's tournament.
        - On the add form (obj is None), accept any host membership —
          we have no specific tournament to gate against yet.
        """
        user = request.user
        if user.is_superuser:
            return True
        # Local import: avoid a core→soccer import cycle at module load.
        from core.models import TournamentMembership

        qs = TournamentMembership.objects.filter(
            user=user, role=TournamentMembership.Role.HOST
        )
        if obj is not None:
            qs = qs.filter(tournament=obj.tournament)
        return qs.exists()

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        if not self._user_can_see_notes(request, obj):
            fields = [f for f in fields if f != "notes"]
        return fields
```

- [ ] **Step 4: Run the gate tests — all pass**

Run: `uv run pytest soccer/tests/test_admin.py -v -k "notes"`
Expected: 7 passed.

- [ ] **Step 5: Run the full test suite to guard against regressions**

Run: `uv run pytest -v`
Expected: all tests pass.

- [ ] **Step 6: Commit**

```bash
git add soccer/admin.py soccer/tests/test_admin.py
git commit -F - <<'EOF'
feat(soccer): host-only notes visibility gate on RefereeAdmin (#17)

Implements the Q2 design decision: `Referee.notes` is hidden (not
read-only) for non-host admin users via `RefereeAdmin.get_fields`.
Superusers always see it; holders of a `TournamentMembership(role=
HOST)` in the referee's tournament see it on the change form; on the
add form we accept any host membership since no obj is bound yet.

- Editors with a TournamentMembership(role=EDITOR) are blocked, as
  is a host of tournament A viewing a referee from tournament B —
  host privilege is strictly per-tournament.
- The helper uses a local import of `core.models.TournamentMembership`
  to avoid an import-time soccer→core cycle on module load.
EOF
```

---

## Self-review notes

**Spec coverage check:**
- Referee model (tournament, first_name, last_name, active, position, notes) — Task 1 ✓
- RefereeAvailability (referee, starts_at, ends_at, ends>start) — Task 2 ✓
- RefereeLeagueEligibility (unique(referee, league)) — Task 3 ✓
- RefereeTeamConflict (reason optional, unique(referee, team)) — Task 4 ✓
- All registered in admin — Task 5 ✓
- Factories for all four — Tasks 1–4 ✓
- Notes host-only visibility — Task 6 ✓

**Placeholder scan:** none found — every step has concrete code.

**Type consistency:** `Referee.tournament` FK name, `referee.availability`/`league_eligibilities`/`conflicts` related_names referenced from factories and tests match their model definitions. `TournamentMembership.Role.HOST/EDITOR` matches the enum in `core/models.py:255-257`.

**Cross-task name check:** `_user_can_see_notes` defined in Task 6 matches the reference in Task 6's `get_fields`. Factory names (`RefereeFactory`, `RefereeAvailabilityFactory`, `RefereeLeagueEligibilityFactory`, `RefereeTeamConflictFactory`) are consistent across all tasks.
