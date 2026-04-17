# Team + Venue + StageEntry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `core.Team`, `core.Venue`, and `core.StageEntry` models with admin, factories, migration, and tests per issue #7.

**Architecture:** Extend `core/models.py` with three new model classes, register each in `core/admin.py`, add factories to `core/tests/factories.py`, add a new model-test module, extend admin smoke tests, and generate one migration (`0009_team_venue_stageentry.py`).

**Tech Stack:** Django 6.0, `django-countries`, factory-boy, pytest-django, SQLite for tests (prod: Postgres).

**Parent spec:** `docs/superpowers/specs/2026-04-17-team-venue-stageentry-design.md`

---

## File Structure

| File | Role |
|---|---|
| `core/models.py` | Add `Team`, `Venue`, `StageEntry` classes (after `Stage`) |
| `core/admin.py` | Register three new model admins |
| `core/tests/factories.py` | Add `TeamFactory`, `VenueFactory`, `StageEntryFactory` |
| `core/tests/test_team_venue_stageentry_models.py` | New — model tests |
| `core/tests/test_admin.py` | Extend — admin smoke tests for the three models |
| `core/migrations/0009_team_venue_stageentry.py` | New — auto-generated, one migration for all three models |

**Commit plan:** three logically-separated commits —
1. Models + migration + factories (the schema change, reproducible alone).
2. Model tests (red→green proof of schema contract).
3. Admin registrations + admin smoke tests.

> **Note (post-review):** the initial three commits landed per this plan,
> then three review rounds produced eight additional commits that
> strengthened the code (StageEntry cross-league `clean()`, `frozen_at >=
> entered_at` CheckConstraint, total Meta.ordering, Venue admin M2M
> scoping) and removed tautological tests. See `git log
> 5047da1..HEAD` for the full history; see the companion design spec
> for the final shipped semantics.

---

## Task 1 — Add `Team`, `Venue`, `StageEntry` models + migration + factories

**Files:**
- Modify: `core/models.py` (append three classes after `Stage`)
- Modify: `core/tests/factories.py` (append three factories)
- Create: `core/migrations/0009_team_venue_stageentry.py` (auto-generated)

- [ ] **Step 1: Add the `CountryField` import if not already present**

Check the top of `core/models.py` — `from django_countries.fields import CountryField` is already imported (used by `Region`). If so, skip. If not, add it.

- [ ] **Step 2: Append `Team` model to `core/models.py`**

```python
class Team(models.Model):
    """A team registered in a league of a tournament.

    ``external_ref`` is a JSON bag for future ecosystem-sync IDs
    (rcj-slot-manager, robocup-global). Mentor and members fields
    carry PII about minors; they are member-only in the serializer
    layer (#12) and never exposed in public views.
    """

    league = models.ForeignKey(
        League, on_delete=models.CASCADE, related_name="teams"
    )
    name = models.CharField(max_length=120)
    country = CountryField(help_text="ISO-3166-1 alpha-2 country code.")
    seed = models.PositiveIntegerField(null=True, blank=True)
    start_number = models.PositiveIntegerField(null=True, blank=True)
    mentor_name = models.CharField(max_length=200, blank=True, default="")
    mentor_email = models.EmailField(blank=True, default="")
    members = models.TextField(blank=True, default="")
    external_ref = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["league", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "name"],
                name="core_team_league_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["league", "start_number"],
                condition=models.Q(start_number__isnull=False),
                name="core_team_league_start_number_uniq",
            ),
        ]

    def __str__(self):
        return self.name
```

- [ ] **Step 3: Append `Venue` model to `core/models.py`**

```python
class Venue(models.Model):
    """A physical field/pitch in the tournament.

    ``leagues`` is empty when the venue can host any league in the
    tournament. The invariant "linked leagues share the venue's
    tournament" is validated at the Venue form/serializer layer in
    #13; it is not DB-enforced here.
    """

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="venues"
    )
    name = models.CharField(max_length=120)
    short_name = models.CharField(max_length=20)
    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="venues",
        help_text="Leagues this venue may host. Empty means any league.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                name="core_venue_tournament_name_uniq",
            ),
        ]

    def __str__(self):
        return self.name
```

- [ ] **Step 4: Append `StageEntry` model to `core/models.py`**

```python
class StageEntry(models.Model):
    """Frozen stage participation — SSOT for standings and fixtures.

    Stage membership is decoupled from ``League.teams`` so mid-tournament
    edits to the league roster never retroactively corrupt a
    previously-played stage's fixtures or standings. ``frozen_at`` is
    set by fixture generation (#20); until then it is null.

    Deleting a ``Team`` is blocked while a ``StageEntry`` references it
    (``PROTECT``); use ``status=withdrawn`` to remove a team from play
    without touching matches that have already been scheduled.
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        WITHDRAWN = "withdrawn", "Withdrawn"
        ADVANCED = "advanced", "Advanced"
        ELIMINATED = "eliminated", "Eliminated"

    stage = models.ForeignKey(
        Stage, on_delete=models.CASCADE, related_name="entries"
    )
    team = models.ForeignKey(
        Team, on_delete=models.PROTECT, related_name="stage_entries"
    )
    group = models.PositiveIntegerField(null=True, blank=True)
    seed = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.ACTIVE
    )
    entered_at = models.DateTimeField(auto_now_add=True)
    frozen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["stage", "group", "seed", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "team"],
                name="core_stageentry_stage_team_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status__in=["active", "withdrawn", "advanced", "eliminated"]
                ),
                name="core_stageentry_status_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["stage", "group"],
                name="core_stageentry_group_idx",
            ),
        ]

    def __str__(self):
        return f"{self.team} @ {self.stage} ({self.get_status_display()})"
```

- [ ] **Step 5: Append factories to `core/tests/factories.py`**

```python
class TeamFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Team"

    league = factory.SubFactory(LeagueFactory)
    name = factory.Sequence(lambda n: f"Team {n}")
    country = "SK"


class VenueFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Venue"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"Field {n:02d}")
    short_name = factory.Sequence(lambda n: f"F{n:02d}")


class StageEntryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.StageEntry"

    stage = factory.SubFactory(StageFactory)
    # Pin team to the stage's league so factory-built entries are
    # semantically consistent. Callers can override: ``StageEntryFactory(
    # stage=s, team=t)``.
    team = factory.LazyAttribute(
        lambda o: TeamFactory(league=o.stage.league)
    )
```

- [ ] **Step 6: Generate the migration**

Run: `uv run python manage.py makemigrations core --name team_venue_stageentry`
Expected: creates `core/migrations/0009_team_venue_stageentry.py` containing `CreateModel` ops for all three models, the `UniqueConstraint`s, the `CheckConstraint`, and the `Index`. No prompts about data migrations.

- [ ] **Step 7: Spot-check the migration file**

Open `core/migrations/0009_team_venue_stageentry.py` and confirm:
- Three `CreateModel` operations (`Team`, `Venue`, `StageEntry`).
- `Team` has the two `UniqueConstraint`s (one plain, one with `condition=...start_number__isnull=False`).
- `Venue` has `UniqueConstraint(fields=['tournament','name'], ...)` and the M2M `leagues` relation.
- `StageEntry` has `UniqueConstraint(fields=['stage','team'], ...)`, `CheckConstraint(...)`, and the `(stage, group)` `Index`.
- `dependencies = [('core', '0008_league_stage')]`.

If any of these are missing, the model definitions are wrong — fix the model, regenerate.

- [ ] **Step 8: Run the migration against the dev database**

Run: `uv run python manage.py migrate core`
Expected: `Applying core.0009_team_venue_stageentry... OK`. No errors.

- [ ] **Step 9: Ensure the existing test suite still passes**

Run: `uv run pytest -q`
Expected: all pre-existing tests pass. No new failures from the schema change. New tests don't exist yet (task 2).

- [ ] **Step 10: Commit**

```bash
git add core/models.py core/tests/factories.py core/migrations/0009_team_venue_stageentry.py
git commit -F - <<'EOF'
feat(core): add Team, Venue, StageEntry models

Previously core held only Tournament/League/Stage with no way to
express team rosters, physical venues, or stage-scoped participation.
This commit adds the three models #7 specifies, wired via a single
migration.

- Team: league-scoped, ISO-2 country via CountryField, optional
  seed/start_number, mentor/members blank-string fields, external_ref
  JSON bag; unique(league,name); partial unique(league,start_number)
  skipping nulls
- Venue: tournament-scoped with short_name and M2M to League (empty =
  any league); unique(tournament,name)
- StageEntry: PROTECTs its Team to stop deletes while a team is in a
  stage; TextChoices + DB CheckConstraint on status; unique(stage,team)
  and (stage,group) index
- Factories: TeamFactory, VenueFactory, StageEntryFactory (LazyAttribute
  pins entry team to stage's league for consistency)
- Migration 0009 generated via makemigrations; one file for the three
  models plus the venue_leagues join table
EOF
```

---

## Task 2 — Model tests

**Files:**
- Create: `core/tests/test_team_venue_stageentry_models.py`

- [ ] **Step 1: Write the test module**

Create `core/tests/test_team_venue_stageentry_models.py` with the following content:

```python
"""Tests for core.Team, core.Venue, core.StageEntry models."""

import pytest
from django.db import IntegrityError
from django.db.models import ProtectedError

from core.models import StageEntry, Team, Venue
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    VenueFactory,
)

# ---------------------------------------------------------------------------
# Team — creation, defaults, __str__
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_created_via_factory():
    team = TeamFactory()
    assert team.pk is not None
    assert team.league is not None
    assert team.name
    assert team.created_at is not None


@pytest.mark.django_db
def test_team_defaults():
    team = TeamFactory()
    assert team.external_ref == {}
    assert team.mentor_name == ""
    assert team.mentor_email == ""
    assert team.members == ""
    assert team.seed is None
    assert team.start_number is None


@pytest.mark.django_db
def test_team_str():
    team = TeamFactory(name="Robonauts")
    assert str(team) == "Robonauts"


# ---------------------------------------------------------------------------
# Team — uniqueness (scoped to league)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_unique_league_name():
    team = TeamFactory(name="Alpha")
    with pytest.raises(IntegrityError):
        TeamFactory(league=team.league, name="Alpha")


@pytest.mark.django_db
def test_team_same_name_across_leagues_allowed():
    l1 = LeagueFactory()
    l2 = LeagueFactory()
    TeamFactory(league=l1, name="Alpha")
    TeamFactory(league=l2, name="Alpha")  # must not raise


@pytest.mark.django_db
def test_team_unique_league_start_number_when_set():
    team = TeamFactory(start_number=42)
    with pytest.raises(IntegrityError):
        TeamFactory(league=team.league, start_number=42)


@pytest.mark.django_db
def test_team_multiple_null_start_numbers_allowed_in_same_league():
    """Partial unique constraint must not conflate NULLs."""
    league = LeagueFactory()
    TeamFactory(league=league, start_number=None, name="a")
    TeamFactory(league=league, start_number=None, name="b")
    # 2 teams in the league, both start_number=None, no constraint fired.
    assert Team.objects.filter(league=league, start_number__isnull=True).count() == 2


@pytest.mark.django_db
def test_team_same_start_number_across_leagues_allowed():
    l1 = LeagueFactory()
    l2 = LeagueFactory()
    TeamFactory(league=l1, start_number=7)
    TeamFactory(league=l2, start_number=7)  # must not raise


# ---------------------------------------------------------------------------
# Venue — creation, defaults, uniqueness
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_venue_created_via_factory():
    venue = VenueFactory()
    assert venue.pk is not None
    assert venue.tournament is not None
    assert venue.name
    assert venue.short_name
    assert venue.created_at is not None


@pytest.mark.django_db
def test_venue_empty_leagues_means_any_league():
    venue = VenueFactory()
    assert venue.leagues.count() == 0


@pytest.mark.django_db
def test_venue_unique_tournament_name():
    venue = VenueFactory(name="Field 01")
    with pytest.raises(IntegrityError):
        VenueFactory(tournament=venue.tournament, name="Field 01")


@pytest.mark.django_db
def test_venue_same_name_across_tournaments_allowed():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    VenueFactory(tournament=t1, name="Field 01")
    VenueFactory(tournament=t2, name="Field 01")  # must not raise


# ---------------------------------------------------------------------------
# StageEntry — creation defaults
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stageentry_created_via_factory():
    entry = StageEntryFactory()
    assert entry.pk is not None
    assert entry.stage is not None
    assert entry.team is not None
    assert entry.entered_at is not None


@pytest.mark.django_db
def test_stageentry_status_defaults_to_active():
    entry = StageEntryFactory()
    assert entry.status == StageEntry.Status.ACTIVE


@pytest.mark.django_db
def test_stageentry_frozen_at_is_null_on_creation():
    """Acceptance criterion: frozen_at null on creation.
    Fixture generation (#20) sets this later."""
    entry = StageEntryFactory()
    assert entry.frozen_at is None


# ---------------------------------------------------------------------------
# StageEntry — uniqueness and status constraint
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stageentry_unique_stage_team():
    """Acceptance criterion: cannot add same team to a stage twice."""
    entry = StageEntryFactory()
    with pytest.raises(IntegrityError):
        StageEntryFactory(stage=entry.stage, team=entry.team)


@pytest.mark.django_db
def test_stageentry_status_check_constraint_rejects_invalid_value():
    """DB CheckConstraint must reject bogus status even via raw .update()."""
    entry = StageEntryFactory()
    with pytest.raises(IntegrityError):
        StageEntry.objects.filter(pk=entry.pk).update(status="garbage")


@pytest.mark.django_db
def test_stageentry_withdrawn_flow_persists():
    """Acceptance criterion: status=withdrawn flow validated."""
    entry = StageEntryFactory()
    entry.status = StageEntry.Status.WITHDRAWN
    entry.save()
    entry.refresh_from_db()
    assert entry.status == "withdrawn"
    # Entry still exists — withdrawal is a state, not a delete.
    assert StageEntry.objects.filter(pk=entry.pk).exists()


def test_stageentry_status_textchoices_exposes_four_values():
    values = {s.value for s in StageEntry.Status}
    assert values == {"active", "withdrawn", "advanced", "eliminated"}


def test_stageentry_stage_group_index_exists():
    index_fields = {tuple(idx.fields) for idx in StageEntry._meta.indexes}
    assert ("stage", "group") in index_fields


# ---------------------------------------------------------------------------
# Delete semantics
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_delete_protected_by_stageentry():
    """Acceptance criterion: deleting a Team is PROTECTed while
    a StageEntry references it."""
    entry = StageEntryFactory()
    with pytest.raises(ProtectedError):
        entry.team.delete()


@pytest.mark.django_db
def test_team_deletes_after_stageentry_removed():
    entry = StageEntryFactory()
    team = entry.team
    entry.delete()
    team.delete()  # must not raise
    assert not Team.objects.filter(pk=team.pk).exists()


@pytest.mark.django_db
def test_stage_delete_cascades_stageentries_but_keeps_teams():
    entry = StageEntryFactory()
    team_pk = entry.team.pk
    entry.stage.delete()
    assert not StageEntry.objects.filter(pk=entry.pk).exists()
    assert Team.objects.filter(pk=team_pk).exists()


@pytest.mark.django_db
def test_tournament_delete_cascades_to_venues():
    venue = VenueFactory()
    tournament = venue.tournament
    venue_pk = venue.pk
    tournament.delete()
    assert not Venue.objects.filter(pk=venue_pk).exists()


@pytest.mark.django_db
def test_league_delete_cascades_to_teams():
    team = TeamFactory()
    league = team.league
    team_pk = team.pk
    # No StageEntry references this team, so PROTECT doesn't trigger.
    league.delete()
    assert not Team.objects.filter(pk=team_pk).exists()


# ---------------------------------------------------------------------------
# Ordering meta
# ---------------------------------------------------------------------------


def test_team_ordering_meta():
    assert Team._meta.ordering == ["league", "name"]


def test_venue_ordering_meta():
    assert Venue._meta.ordering == ["tournament", "name"]


def test_stageentry_ordering_meta():
    assert StageEntry._meta.ordering == ["stage", "group", "seed", "id"]
```

- [ ] **Step 2: Run the new tests**

Run: `uv run pytest core/tests/test_team_venue_stageentry_models.py -v`
Expected: all tests pass. If a test fails, the model implementation (task 1) or migration is wrong — fix at the source, do not weaken the test.

- [ ] **Step 3: Run the full suite to catch cross-test fallout**

Run: `uv run pytest -q`
Expected: all tests pass, no warnings promoted to errors (`filterwarnings = ["error", …]` in pyproject).

- [ ] **Step 4: Commit**

```bash
git add core/tests/test_team_venue_stageentry_models.py
git commit -F - <<'EOF'
test(core): add model tests for Team, Venue, StageEntry

Pin the semantics of #7's three new models with DB-level assertions so
future refactors can't silently weaken the schema. Each acceptance
criterion in issue #7 maps to at least one test here.

- Team: factory creation, defaults (external_ref={}, blanks are ""),
  unique(league,name), partial unique(league,start_number) allowing
  multiple NULLs in the same league, cross-league duplication allowed
- Venue: factory creation, empty leagues = any league,
  unique(tournament,name), cross-tournament duplication allowed
- StageEntry: status defaults to active, frozen_at null on creation,
  unique(stage,team), status CheckConstraint fires on raw .update(),
  withdrawn-flow persists, TextChoices vocabulary matches spec
- Delete semantics: Team.delete() raises ProtectedError while a
  StageEntry references it; Stage delete cascades to entries but
  keeps Teams; Tournament delete cascades to Venues; League delete
  cascades to Teams (when no StageEntry references exist)
- Meta ordering for all three
EOF
```

---

## Task 3 — Admin registrations + admin smoke tests

**Files:**
- Modify: `core/admin.py` (append three `@admin.register` blocks + update import)
- Modify: `core/tests/test_admin.py` (append smoke tests)

- [ ] **Step 1: Update the import in `core/admin.py`**

The current import is:
```python
from core.models import League, Region, RegionAdmin, Stage, Tournament, TournamentMembership
```
Change it to:
```python
from core.models import (
    League,
    Region,
    RegionAdmin,
    Stage,
    StageEntry,
    Team,
    Tournament,
    TournamentMembership,
    Venue,
)
```

- [ ] **Step 2: Append three admin registrations to `core/admin.py`**

```python
@admin.register(Team)
class TeamModelAdmin(admin.ModelAdmin):
    list_display = ("name", "league", "country", "seed", "start_number")
    list_filter = ("league__tournament", "league", "country")
    list_select_related = ("league", "league__tournament")
    search_fields = ("name", "league__name", "league__tournament__name")
    autocomplete_fields = ("league",)
    ordering = ("league", "name")
    readonly_fields = ("created_at",)
    fieldsets = (
        (None, {"fields": ("league", "name", "country")}),
        ("Seeding", {"fields": ("seed", "start_number")}),
        (
            "Mentor / members (member-only)",
            {"fields": ("mentor_name", "mentor_email", "members")},
        ),
        ("Advanced", {"fields": ("external_ref",), "classes": ("collapse",)}),
        ("Timestamps", {"fields": ("created_at",)}),
    )


@admin.register(Venue)
class VenueModelAdmin(admin.ModelAdmin):
    list_display = ("name", "short_name", "tournament")
    list_filter = ("tournament",)
    list_select_related = ("tournament",)
    search_fields = ("name", "short_name", "tournament__name")
    autocomplete_fields = ("tournament",)
    filter_horizontal = ("leagues",)
    ordering = ("tournament", "name")
    readonly_fields = ("created_at",)


@admin.register(StageEntry)
class StageEntryModelAdmin(admin.ModelAdmin):
    list_display = ("team", "stage", "group", "seed", "status", "frozen_at")
    list_filter = (
        "status",
        "stage__league__tournament",
        "stage__league",
    )
    list_select_related = ("team", "stage", "stage__league")
    search_fields = (
        "team__name",
        "stage__name",
        "stage__league__name",
    )
    autocomplete_fields = ("stage", "team")
    ordering = ("stage", "group", "seed")
    readonly_fields = ("entered_at",)
```

- [ ] **Step 3: Append smoke tests to `core/tests/test_admin.py`**

Update the factories import at the top:
```python
from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
    RegionFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
    VenueFactory,
)
```

Then append:

```python
# ---------------------------------------------------------------------------
# Team admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_changelist_loads(admin_client):
    TeamFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_team_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_team_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_team_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_team_change_form_loads(admin_client):
    team = TeamFactory()
    response = admin_client.get(reverse("admin:core_team_change", args=[team.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Venue admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_venue_changelist_loads(admin_client):
    VenueFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_venue_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_venue_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_venue_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_venue_change_form_loads(admin_client):
    venue = VenueFactory()
    response = admin_client.get(reverse("admin:core_venue_change", args=[venue.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# StageEntry admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stageentry_changelist_loads(admin_client):
    StageEntryFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_stageentry_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stageentry_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_stageentry_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stageentry_change_form_loads(admin_client):
    entry = StageEntryFactory()
    response = admin_client.get(reverse("admin:core_stageentry_change", args=[entry.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stageentry_admin_team_autocomplete_returns_match(admin_client):
    """Proves StageEntryAdmin's autocomplete_fields=('stage','team') works
    end-to-end against TeamAdmin's search_fields configuration."""
    team = TeamFactory(name="Robonauts")
    url = reverse("admin:autocomplete") + (
        "?app_label=core&model_name=stageentry&field_name=team&term=Robon"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert team.pk in ids


@pytest.mark.django_db
def test_stageentry_admin_stage_autocomplete_returns_match(admin_client):
    stage = StageFactory(name="Round 1")
    url = reverse("admin:autocomplete") + (
        "?app_label=core&model_name=stageentry&field_name=stage&term=Round"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert stage.pk in ids
```

- [ ] **Step 4: Run admin tests**

Run: `uv run pytest core/tests/test_admin.py -v`
Expected: all tests pass (old + 11 new).

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest -q`
Expected: all tests pass.

- [ ] **Step 6: Lint**

Run: `uv run ruff check core/`
Run: `uv run ruff format --check core/`
Expected: no issues.

- [ ] **Step 7: Commit**

```bash
git add core/admin.py core/tests/test_admin.py
git commit -F - <<'EOF'
feat(core): register TeamAdmin, VenueAdmin, StageEntryAdmin

Previously the three new #7 models were invisible in Django admin.
This commit mirrors the existing Tournament/League/Stage admin style
so a host can manage teams, venues, and stage entries from the admin
until the dedicated CRUD UIs (#12–#14) land.

- TeamAdmin: fieldsets group mentor/members under a "member-only"
  heading to preview the public/member serializer split that comes
  with #12; autocomplete on league; filters by tournament/league/
  country
- VenueAdmin: filter_horizontal on the leagues M2M for a usable
  picker; autocomplete on tournament
- StageEntryAdmin: autocomplete on both stage and team (leans on
  StageAdmin and TeamAdmin's search_fields); filters include
  tournament drill-down via stage__league__tournament
- Smoke tests: changelist/add/change views return 200 for each model;
  stage and team autocomplete endpoints resolve through
  StageEntryAdmin.autocomplete_fields
EOF
```

---

## Self-review checklist

- Spec coverage: every acceptance criterion in issue #7 maps to a test.
  - Team fields / constraints → tasks 1–2.
  - `unique(league, start_number) when non-null` → tests
    `test_team_unique_league_start_number_when_set` and
    `test_team_multiple_null_start_numbers_allowed_in_same_league`.
  - Venue fields / unique → tasks 1–2.
  - StageEntry fields / unique / status check / index → tasks 1–2.
  - Django admin + factories for all three → task 3 + task 1.
  - Team delete PROTECT while StageEntry references it →
    `test_team_delete_protected_by_stageentry`.
  - Cannot add same team to a stage twice → `test_stageentry_unique_stage_team`.
  - `frozen_at` null on creation → `test_stageentry_frozen_at_is_null_on_creation`.
  - `status=withdrawn` flow validated → `test_stageentry_withdrawn_flow_persists`.
- Placeholder scan: none. All code blocks are complete.
- Type consistency: `StageEntry.Status` enum values used in both the
  model and the check constraint; factory class names match model names.
