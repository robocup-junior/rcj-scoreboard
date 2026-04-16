# League + Stage Models Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship issue #6 — `core.League` and `core.Stage` models (per spec §5.1) with admin registrations, factories, a full test suite, and one consolidated migration.

**Architecture:** Two new Django models in `core/`. `Stage.league_app` + `Stage.stage_type` are plain CharFields (no `choices`, no validators) so future per-league apps (rescue, onstage) can add values without a core migration. `Stage.status` is enforced both at the Python layer (`TextChoices`) and the DB layer (`CheckConstraint`). Cascades flow `Tournament → League → Stage`. One migration file `0008_league_stage.py` covers both models.

**Tech Stack:** Django 6.0.x, pytest-django, factory-boy, SQLite (dev + tests), ruff.

**Spec:** [`docs/superpowers/specs/2026-04-17-league-stage-design.md`](../specs/2026-04-17-league-stage-design.md)

---

## File Structure

Files created or modified by this plan (bold = task that creates them):

```
rcj-scoreboard/
├── core/
│   ├── admin.py                                  (Task 3 — extend)
│   ├── models.py                                 (Tasks 1, 2 — extend)
│   ├── migrations/
│   │   └── 0008_league_stage.py                  (Task 2 — auto-generated)
│   └── tests/
│       ├── factories.py                          (Tasks 1, 2 — extend)
│       ├── test_admin.py                         (Task 3 — extend)
│       └── test_league_stage_models.py           (Task 1 creates, Task 2 extends)
└── docs/superpowers/plans/
    └── 2026-04-17-league-stage.md                (this file, committed in Task 0)
```

No files are created outside `core/` or `docs/`. `Tournament`, `Region`, `User`, `TournamentMembership`, their admins, factories, and tests remain untouched.

---

## Task 0: Commit this plan

**Files:**
- Modify: existing git tree to include `docs/superpowers/plans/2026-04-17-league-stage.md`

- [ ] **Step 1: Commit the plan**

```bash
git add docs/superpowers/plans/2026-04-17-league-stage.md
git commit -F - <<'EOF'
docs: add implementation plan for League + Stage models (issue #6)

Plan decomposes issue #6 into three TDD tasks (plus final verify):
League model + factory + tests + migration, Stage model + factory +
tests + consolidated migration, and admin registrations + smoke tests.
The two models ship in one consolidated migration 0008_league_stage.py
per spec §7.
EOF
```

---

## Task 1: TDD — League model + factory + tests + migration

**Files:**
- Modify: `core/models.py` (add `League` class + `RegexValidator` import)
- Modify: `core/tests/factories.py` (add `LeagueFactory`)
- Create: `core/tests/test_league_stage_models.py`
- Create: `core/migrations/0008_league.py` (auto-generated; renamed in Task 2)

- [ ] **Step 1: Add `LeagueFactory` to `core/tests/factories.py`**

Append to `core/tests/factories.py`:

```python
class LeagueFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.League"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"League {n}")
    abbrev = factory.Sequence(lambda n: f"L{n:03d}")  # "L000", "L001", ...
    order = factory.Sequence(lambda n: n)
```

`abbrev` is already upper-case and `^[A-Z0-9]+$`-clean. `Sequence` guarantees uniqueness across the test run.

- [ ] **Step 2: Create `core/tests/test_league_stage_models.py` with League-only tests**

```python
"""Tests for core.League and core.Stage models."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import League
from core.tests.factories import LeagueFactory, TournamentFactory

# ---------------------------------------------------------------------------
# League — basic creation & Meta
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_created_via_factory():
    league = LeagueFactory()
    assert league.pk is not None
    assert league.tournament is not None
    assert league.name
    assert league.abbrev
    assert league.created_at is not None


def test_league_ordering_meta():
    assert League._meta.ordering == ["tournament", "order", "name"]


# ---------------------------------------------------------------------------
# League.abbrev — uppercase normalisation + regex validation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_abbrev_uppercased_on_save():
    league = LeagueFactory(abbrev="ir")
    league.refresh_from_db()
    assert league.abbrev == "IR"


@pytest.mark.django_db
def test_league_abbrev_regex_rejects_non_alnum():
    league = LeagueFactory.build(abbrev="I-R")
    with pytest.raises(ValidationError):
        league.full_clean()


@pytest.mark.django_db
def test_league_abbrev_regex_rejects_lowercase_pre_save():
    # `full_clean` runs the validator BEFORE save()'s uppercase
    # normalisation, so a lowercase value fails validation even
    # though save() would have fixed it. Documents the ordering.
    league = LeagueFactory.build(abbrev="ir")
    with pytest.raises(ValidationError):
        league.full_clean()


# ---------------------------------------------------------------------------
# League — unique constraints (scoped to tournament)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_unique_tournament_abbrev():
    league = LeagueFactory(abbrev="IR")
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, abbrev="IR")


@pytest.mark.django_db
def test_league_unique_tournament_name():
    league = LeagueFactory(name="Infrared")
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, name="Infrared")


@pytest.mark.django_db
def test_league_unique_tournament_order():
    league = LeagueFactory(order=1)
    with pytest.raises(IntegrityError):
        LeagueFactory(tournament=league.tournament, order=1)


@pytest.mark.django_db
def test_league_same_abbrev_across_tournaments_allowed():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    LeagueFactory(tournament=t1, abbrev="IR")
    # Must not raise:
    LeagueFactory(tournament=t2, abbrev="IR")
```

- [ ] **Step 3: Run the new tests and verify they FAIL**

Run: `uv run pytest core/tests/test_league_stage_models.py -v`

Expected: every test errors out. `LeagueFactory` resolves `"core.League"` via the app registry, and since the model doesn't exist yet, each test raises `LookupError: App 'core' doesn't have a 'League' model.`

- [ ] **Step 4: Add the `League` model to `core/models.py`**

At the top of `core/models.py`, add `RegexValidator` to the imports (merge with existing `django.core` imports):

```python
from django.core.validators import RegexValidator
```

Then append this class to the end of `core/models.py` (after `TournamentMembership`):

```python
class League(models.Model):
    """A competition category within a tournament (e.g. 'Infrared')."""

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="leagues"
    )
    name = models.CharField(max_length=100)
    abbrev = models.CharField(
        max_length=10,
        validators=[
            RegexValidator(
                r"^[A-Z0-9]+$",
                "Use uppercase letters and digits only.",
            )
        ],
        help_text="Short code used in URLs and match codes, e.g. IR, VIS, E1SK.",
    )
    order = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "order", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "abbrev"],
                name="core_league_tournament_abbrev_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "name"],
                name="core_league_tournament_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "order"],
                name="core_league_tournament_order_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.tournament})"

    def save(self, *args, **kwargs):
        if self.abbrev:
            self.abbrev = self.abbrev.upper()
        super().save(*args, **kwargs)
```

- [ ] **Step 5: Generate the migration**

Run: `uv run manage.py makemigrations core`

Expected output (exact filename may differ — that's fine; Task 2 handles the rename):

```
Migrations for 'core':
  core/migrations/0008_league.py
    + Create model League
```

Inspect the file. It should declare the `League` model with `CASCADE` on the `tournament` FK, the three `UniqueConstraint`s on `(tournament, abbrev)`, `(tournament, name)`, `(tournament, order)`, and `ordering = ["tournament", "order", "name"]`.

- [ ] **Step 6: Run the tests and verify they PASS**

Run: `uv run pytest core/tests/test_league_stage_models.py -v`

Expected: all 9 Task 1 tests pass (2 basic/Meta, 3 abbrev, 4 unique-constraint).

- [ ] **Step 7: Verify migrations still apply cleanly**

Run:

```bash
rm -f db.sqlite3
uv run manage.py migrate
rm -f db.sqlite3
```

Expected: no errors. `core_league` table is created; trailing `rm` removes the throwaway DB.

- [ ] **Step 8: Run the full test suite (regression check)**

Run: `uv run pytest -v`

Expected: all previously passing tests still pass, plus the 8 new ones.

- [ ] **Step 9: Commit**

```bash
git add core/models.py core/tests/factories.py \
        core/tests/test_league_stage_models.py \
        core/migrations/0008_league.py
git commit -F - <<'EOF'
feat(core): add League model with tournament-scoped uniqueness

Previously core had Tournament + TournamentMembership but no concept
of a league (the competition category within a tournament). This
commit adds the League model per design spec §2: tournament FK (CASCADE),
name, abbrev (uppercase alnum, save()-normalized), order, created_at,
and three tournament-scoped UniqueConstraints.

- Add `League` class with `save()` override normalising abbrev to
  uppercase before the RegexValidator fires
- Add `LeagueFactory` in core/tests/factories.py
- Add `core/tests/test_league_stage_models.py` covering creation,
  abbrev normalisation + regex rejection, three unique constraints,
  and same-abbrev-across-tournaments-allowed
- Generate initial migration (renamed to 0008_league_stage.py in the
  follow-up Stage commit)
EOF
```

---

## Task 2: TDD — Stage model + consolidated migration

**Files:**
- Modify: `core/models.py` (add `Stage` class)
- Modify: `core/tests/factories.py` (add `StageFactory`)
- Modify: `core/tests/test_league_stage_models.py` (add Stage tests + cascade tests)
- Delete: `core/migrations/0008_league.py` (regenerated below)
- Create: `core/migrations/0008_league_stage.py` (auto-generated after delete)

- [ ] **Step 1: Add `StageFactory` to `core/tests/factories.py`**

Append:

```python
class StageFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Stage"

    league = factory.SubFactory(LeagueFactory)
    name = factory.Sequence(lambda n: f"Stage {n}")
    order = factory.Sequence(lambda n: n)
    league_app = "soccer"
    stage_type = "round_robin"
```

- [ ] **Step 2: Extend `core/tests/test_league_stage_models.py` with Stage + cascade tests**

Extend the imports at the top of the file — merge the new symbols into the existing `from core.models` and `from core.tests.factories` lines:

```python
from core.models import League, Stage
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
```

Append this section to the end of the file:

```python
# ---------------------------------------------------------------------------
# Stage — basic creation, status default, Meta
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stage_created_via_factory():
    stage = StageFactory()
    assert stage.pk is not None
    assert stage.league is not None
    assert stage.name
    assert stage.created_at is not None


@pytest.mark.django_db
def test_stage_status_defaults_to_draft():
    stage = StageFactory()
    assert stage.status == "draft"


def test_stage_status_textchoices_exposes_three_values():
    values = {s.value for s in Stage.Status}
    assert values == {"draft", "open", "complete"}


def test_stage_ordering_meta():
    assert Stage._meta.ordering == ["league", "order"]


# ---------------------------------------------------------------------------
# Stage — stage_type / league_app are free-form (acceptance criterion)
# ---------------------------------------------------------------------------


def test_stage_type_has_no_choices():
    assert not Stage._meta.get_field("stage_type").choices


def test_stage_league_app_has_no_choices():
    assert not Stage._meta.get_field("league_app").choices


@pytest.mark.django_db
def test_stage_accepts_arbitrary_league_app_and_type():
    # Would-be future rescue-app type; no DB error expected.
    stage = StageFactory(league_app="rescue", stage_type="heats")
    stage.refresh_from_db()
    assert stage.league_app == "rescue"
    assert stage.stage_type == "heats"


# ---------------------------------------------------------------------------
# Stage — constraints and index
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stage_unique_league_order():
    stage = StageFactory(order=1)
    with pytest.raises(IntegrityError):
        StageFactory(league=stage.league, order=1)


@pytest.mark.django_db
def test_stage_same_order_across_leagues_allowed():
    # Each call creates its own LeagueFactory via SubFactory, so the
    # unique(league, order) constraint does not trigger.
    s1 = StageFactory(order=1)
    s2 = StageFactory(order=1)
    assert s1.pk is not None
    assert s2.pk is not None
    assert s1.league_id != s2.league_id


@pytest.mark.django_db
def test_stage_status_check_constraint_rejects_invalid_value():
    stage = StageFactory()
    with pytest.raises(IntegrityError):
        # Bypass the Python TextChoices layer to prove the DB
        # CheckConstraint is the safety net underneath.
        Stage.objects.filter(pk=stage.pk).update(status="garbage")


def test_stage_app_type_index_exists():
    index_fields = {tuple(idx.fields) for idx in Stage._meta.indexes}
    assert ("league_app", "stage_type") in index_fields


# ---------------------------------------------------------------------------
# Cascades — Tournament → League → Stage
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_tournament_delete_cascades_to_league_and_stage():
    stage = StageFactory()
    tournament = stage.league.tournament
    league_pk, stage_pk = stage.league.pk, stage.pk
    tournament.delete()
    assert not League.objects.filter(pk=league_pk).exists()
    assert not Stage.objects.filter(pk=stage_pk).exists()


@pytest.mark.django_db
def test_league_delete_cascades_to_stage():
    stage = StageFactory()
    stage_pk = stage.pk
    stage.league.delete()
    assert not Stage.objects.filter(pk=stage_pk).exists()
```

- [ ] **Step 3: Run the new tests and verify they FAIL**

Run: `uv run pytest core/tests/test_league_stage_models.py -v`

Expected: the 13 new Stage + cascade tests fail with `LookupError: App 'core' doesn't have a 'Stage' model.` The 9 League tests from Task 1 still pass.

- [ ] **Step 4: Add the `Stage` model to `core/models.py`**

Append to `core/models.py` (after `League`):

```python
class Stage(models.Model):
    """An ordered phase within a league (e.g. 'Round 1', 'Semi-Finals')."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        OPEN = "open", "Open"
        COMPLETE = "complete", "Complete"

    league = models.ForeignKey(
        League, on_delete=models.CASCADE, related_name="stages"
    )
    name = models.CharField(max_length=100)
    order = models.PositiveIntegerField()
    league_app = models.CharField(
        max_length=32,
        help_text="Which per-league app owns this stage's config (e.g. 'soccer').",
    )
    stage_type = models.CharField(
        max_length=32,
        help_text="Interpreted by league_app. Soccer: round_robin | swiss | single_elim.",
    )
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["league", "order"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "order"],
                name="core_stage_league_order_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "open", "complete"]),
                name="core_stage_status_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["league_app", "stage_type"],
                name="core_stage_app_type_idx",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.league.name})"
```

- [ ] **Step 5: Delete the Task 1 migration and regenerate as one consolidated migration**

Django's `makemigrations` groups all pending changes into one file when invoked once, so by deleting the previous (unreleased) migration first we produce a single `0008_league_stage.py`.

```bash
rm core/migrations/0008_league.py
uv run manage.py makemigrations core
```

Expected output:

```
Migrations for 'core':
  core/migrations/0008_league_stage.py
    + Create model League
    + Create model Stage
```

Verify: `ls core/migrations/0008*` should show exactly one file.

Inspect the generated file and confirm it contains:
- `CreateModel` for `League` with the three `UniqueConstraint`s.
- `CreateModel` for `Stage` with the `(league, order)` `UniqueConstraint`, the `status` `CheckConstraint`, and the `(league_app, stage_type)` `Index` (named `core_stage_app_type_idx`).
- Both models list `ordering` in their `Meta`.

- [ ] **Step 6: Run the full test suite**

Run: `uv run pytest -v`

Expected: every test passes — 8 from Task 1 plus the new Stage / free-form / constraints / cascade tests.

- [ ] **Step 7: Verify migrations apply cleanly from scratch**

```bash
rm -f db.sqlite3
uv run manage.py migrate
rm -f db.sqlite3
```

Expected: no errors on migrate.

- [ ] **Step 8: Run ruff format + check**

```bash
uv run ruff format .
uv run ruff check .
```

Expected: no findings. If format changes any files, re-stage them in the commit below.

- [ ] **Step 9: Commit**

```bash
git add core/models.py core/tests/factories.py \
        core/tests/test_league_stage_models.py \
        core/migrations/0008_league_stage.py
# Also drop the removed Task 1 migration and any ruff reformats:
git add -u
git commit -F - <<'EOF'
feat(core): add Stage model; consolidate League+Stage into one migration

Previously Task 1 generated a 0008_league.py migration for League
alone; this commit adds the Stage model per design spec §3 and
consolidates both model creations into a single 0008_league_stage.py
so issue #6 lands as one atomic schema change.

- Add `Stage` with Status TextChoices ({draft, open, complete}) and
  a CheckConstraint mirroring the enum at the DB layer
- Keep `stage_type` and `league_app` as plain CharFields (no choices,
  no validators) — decoupling intent per design spec §3 / parent
  spec §5.1 comment; enforced by tests
- Add unique(league, order), (league_app, stage_type) index, and
  cascade-on-delete from League
- Add `StageFactory`; extend test_league_stage_models.py with Stage
  basic/free-form/constraints tests plus cascade tests covering
  Tournament→League→Stage and League→Stage
- Replace Task 1's 0008_league.py with 0008_league_stage.py
EOF
```

---

## Task 3: Admin registrations + smoke tests

**Files:**
- Modify: `core/admin.py` (register `League`, `Stage`)
- Modify: `core/tests/test_admin.py` (extend with 3 smoke tests)

- [ ] **Step 1: Extend the imports in `core/tests/test_admin.py`**

The existing file already imports `pytest`, `reverse`, and some factories. Merge the new factories into the existing import line:

```python
from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
    RegionFactory,
    StageFactory,
    UserFactory,
)
```

(If any of those symbols are missing from or already present in the existing import, edit the line to match — the engineer should keep the imports alphabetised as already done.)

- [ ] **Step 2: Append the smoke tests**

Append to the end of `core/tests/test_admin.py`:

```python
# ---------------------------------------------------------------------------
# League admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_changelist_loads(admin_client):
    LeagueFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_league_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_league_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_league_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_league_change_form_loads(admin_client):
    league = LeagueFactory()
    response = admin_client.get(reverse("admin:core_league_change", args=[league.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Stage admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stage_changelist_loads(admin_client):
    StageFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_stage_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stage_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_stage_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stage_change_form_loads(admin_client):
    stage = StageFactory()
    response = admin_client.get(reverse("admin:core_stage_change", args=[stage.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stage_admin_league_autocomplete_returns_match(admin_client):
    """Proves StageAdmin's autocomplete_fields=('league',) works end-to-end."""
    league = LeagueFactory(name="Infrared")
    url = reverse("admin:autocomplete") + (
        "?app_label=core&model_name=stage&field_name=league&term=Infra"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert league.pk in ids
```

- [ ] **Step 3: Run the new tests and verify they FAIL**

Run: `uv run pytest core/tests/test_admin.py -v -k "league or stage"`

Expected: every new test raises `NoReverseMatch` for `admin:core_league_changelist` (and friends) because neither model is registered yet. The autocomplete test similarly fails (no admin URL for an unregistered model).

- [ ] **Step 4: Register the two admins in `core/admin.py`**

Add `League` and `Stage` to the existing `from core.models import ...` line (merge alphabetically):

```python
from core.models import League, Region, RegionAdmin, Stage, Tournament, TournamentMembership
```

Append at the end of `core/admin.py`:

```python
@admin.register(League)
class LeagueModelAdmin(admin.ModelAdmin):
    list_display = ("name", "abbrev", "tournament", "order")
    list_filter = ("tournament",)
    list_select_related = ("tournament",)
    search_fields = ("name", "abbrev", "tournament__name")
    autocomplete_fields = ("tournament",)
    ordering = ("tournament", "order")
    readonly_fields = ("created_at",)


@admin.register(Stage)
class StageModelAdmin(admin.ModelAdmin):
    list_display = ("name", "league", "order", "league_app", "stage_type", "status")
    list_filter = ("status", "league_app", "stage_type", "league__tournament")
    list_select_related = ("league", "league__tournament")
    search_fields = ("name", "league__name", "league__tournament__name")
    autocomplete_fields = ("league",)
    ordering = ("league", "order")
    readonly_fields = ("created_at",)
```

- [ ] **Step 5: Run the tests and verify they PASS**

Run: `uv run pytest core/tests/test_admin.py -v -k "league or stage"`

Expected: all 7 new tests pass.

- [ ] **Step 6: Run the full test suite (regression)**

Run: `uv run pytest -v`

Expected: every test passes.

- [ ] **Step 7: Run ruff**

```bash
uv run ruff format .
uv run ruff check .
```

Expected: no findings.

- [ ] **Step 8: Commit**

```bash
git add core/admin.py core/tests/test_admin.py
git add -u
git commit -F - <<'EOF'
feat(core): register LeagueAdmin and StageAdmin

Previously League and Stage had no admin presence; this commit
registers both per design spec §4, mirroring the existing
TournamentModelAdmin pattern (autocomplete_fields for FKs,
list_select_related to avoid N+1 on the changelist, list_filter
on categorical columns).

- Register `LeagueModelAdmin` with list_display (name, abbrev,
  tournament, order), tournament autocomplete, readonly created_at
- Register `StageModelAdmin` with list_display showing league,
  order, league_app, stage_type, status; list_filter on status and
  league_app/stage_type; league autocomplete; deep list_select_related
  (`league__tournament`) for the status changelist
- Extend test_admin.py with changelist / add / change smoke tests for
  both admins plus an autocomplete endpoint test proving the
  StageAdmin → LeagueAdmin lookup actually works
EOF
```

---

## Task 4: Final verification

**Files:** (no new files — verification only)

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest -v`

Expected: 100% pass, including the previously existing suite plus the new League/Stage/admin tests.

- [ ] **Step 2: Run the full local CI equivalent**

```bash
uv run ruff check .
uv run ruff format --check .
```

Expected: both exit 0 with no findings.

- [ ] **Step 3: Migration dry-run**

```bash
rm -f db.sqlite3
uv run manage.py migrate
uv run manage.py makemigrations --check --dry-run
rm -f db.sqlite3
```

Expected:
- `migrate` applies cleanly.
- `makemigrations --check --dry-run` reports "No changes detected" (exits 0). If it proposes a new migration, your model and the generated `0008_league_stage.py` have drifted — investigate before closing.

- [ ] **Step 4: Inspect the generated migration one last time**

Run: `cat core/migrations/0008_league_stage.py`

Verify by eye:
- `operations` contains exactly two `CreateModel`s (League then Stage).
- League has three `UniqueConstraint`s.
- Stage has one `UniqueConstraint` (`league`, `order`), one `CheckConstraint` (status), and one `Index` (`league_app`, `stage_type`).
- Both FK fields use `on_delete=django.db.models.deletion.CASCADE`.
- No unexpected fields or operations.

- [ ] **Step 5: Tick off issue-#6 acceptance criteria**

From the GitHub issue body, confirm each box is satisfiable from the current tree:

- [x] `League`: `tournament` FK, `name`, `abbrev`, `order`; `unique(tournament, abbrev)`, `unique(tournament, name)`. — Task 1.
- [x] `Stage`: `league` FK, `name`, `order`, `league_app` (CharField), `stage_type` (CharField), `status` (enum with default `draft`), `created_at`; `unique(league, order)`; index on `(league_app, stage_type)`. — Task 2.
- [x] Both registered in admin; factories exist. — Tasks 1, 2 (factories), Task 3 (admin).
- [x] Tests: stage ordering; `stage_type` is free-form string (not a Django choices enum). — `TestStageFreeFormFields` in Task 2.

- [ ] **Step 6: Final commit (if any stragglers) and decide next step**

If verification surfaced any leftover cleanup (accidental `__pycache__`, stray file), commit it:

```bash
git status
git add <any missed files>
git commit -F - <<'EOF'
chore: final tidy-up before closing #6

Verification run surfaced <brief description>. Nothing functional.
EOF
```

If nothing needs fixing, skip. Then consider `superpowers:finishing-a-development-branch` to pick between merge-direct / PR / cleanup.

---

## Rollback plan

- **Before committing a task:** `git restore .` undoes working-tree changes since the last commit.
- **After committing a broken task:** `git reset --hard HEAD~1` rewinds one commit.
- **Bad migration state:** `rm -f core/migrations/0008*.py && rm -f db.sqlite3 && uv run manage.py makemigrations core` regenerates from the model definitions currently in `core/models.py`.
- **Tests fail unexpectedly after migration regeneration:** diff the regenerated `0008_league_stage.py` against the committed version; constraint and index names are stable so unexpected differences usually indicate drift in `core/models.py`.
