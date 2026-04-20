# ScheduleTemplate (#19) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a per-tournament `ScheduleTemplate` model that is auto-created for every `core.Tournament` and carries the default match duration, break-between-matches, and auto-place toggle.

**Architecture:** OneToOne row on `core.Tournament` plus a `post_save` receiver on `Tournament` that `get_or_create`s the template for newly created tournaments. Defaults expressed as module-level `timedelta` constants so downstream resolvers (#41, #26) can share one source of truth. Model + signal live in `soccer/models.py` next to the referee family; admin in `soccer/admin.py`; factory in `soccer/tests/factories.py`. One migration creates the table and back-fills templates for existing tournaments.

**Tech Stack:** Django 5, pytest-django, factory-boy, Python 3.12.

Spec: `docs/superpowers/specs/2026-04-20-schedule-template-design.md`.

---

## File Structure

- **Modify** `soccer/models.py` — add module-level constants `_DEFAULT_MATCH_DURATION` / `_DEFAULT_BREAK`, `ScheduleTemplate` class, and the `post_save` receiver. Insert above the audit-log registration block (currently lines 1527–1532).
- **Modify** `soccer/admin.py` — register `ScheduleTemplateAdmin`.
- **Modify** `soccer/tests/factories.py` — add `ScheduleTemplateFactory` with `django_get_or_create = ("tournament",)`.
- **Create** `soccer/migrations/0013_scheduletemplate.py` — `CreateModel` + `RunPython` back-fill.
- **Create** `soccer/tests/test_schedule_template_models.py` — model + signal tests.
- **Modify** `soccer/tests/test_admin.py` — add admin smoke test (follow existing test style).

---

## Task 1: Write failing model + signal test

**Files:**
- Create: `soccer/tests/test_schedule_template_models.py`

- [ ] **Step 1: Write the failing tests**

```python
"""Tests for ScheduleTemplate model and auto-creation signal (#19)."""

import datetime

import pytest
from django.db import IntegrityError

from core.tests.factories import TournamentFactory
from soccer.models import (
    _DEFAULT_BREAK,
    _DEFAULT_MATCH_DURATION,
    ScheduleTemplate,
)


@pytest.mark.django_db
class TestScheduleTemplateAutoCreate:
    def test_tournament_creation_auto_creates_template(self):
        t = TournamentFactory()
        tmpl = t.schedule_template
        assert tmpl.default_match_duration == datetime.timedelta(minutes=25)
        assert tmpl.break_between_matches == datetime.timedelta(minutes=5)
        assert tmpl.autoplace_enabled is True

    def test_defaults_match_module_constants(self):
        t = TournamentFactory()
        tmpl = t.schedule_template
        assert tmpl.default_match_duration == _DEFAULT_MATCH_DURATION
        assert tmpl.break_between_matches == _DEFAULT_BREAK

    def test_resaving_tournament_does_not_create_second_template(self):
        t = TournamentFactory()
        t.name = f"{t.name} (renamed)"
        t.save()
        assert ScheduleTemplate.objects.filter(tournament=t).count() == 1

    def test_onetoone_uniqueness(self):
        t = TournamentFactory()
        with pytest.raises(IntegrityError):
            ScheduleTemplate.objects.create(tournament=t)

    def test_cascade_delete(self):
        t = TournamentFactory()
        tmpl_pk = t.schedule_template.pk
        t.delete()
        assert not ScheduleTemplate.objects.filter(pk=tmpl_pk).exists()


@pytest.mark.django_db
class TestScheduleTemplateFactory:
    def test_factory_returns_existing_template(self):
        from soccer.tests.factories import ScheduleTemplateFactory

        t = TournamentFactory()
        existing_pk = t.schedule_template.pk
        tmpl = ScheduleTemplateFactory(tournament=t)
        assert tmpl.pk == existing_pk
        assert ScheduleTemplate.objects.filter(tournament=t).count() == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest soccer/tests/test_schedule_template_models.py -v`

Expected: every test ERRORs with `ImportError: cannot import name '_DEFAULT_BREAK' ...` (module-level symbols don't exist yet). That is acceptable as a "red" state — they will turn green after Task 2/3/4.

---

## Task 2: Add ScheduleTemplate model + signal

**Files:**
- Modify: `soccer/models.py` (insert before the audit-log block at line 1527)

- [ ] **Step 1: Add the model, constants, and signal**

Insert this block in `soccer/models.py` immediately above the line `# Audit-log registration — placed at module bottom so the import happens`:

```python
# ---------------------------------------------------------------------------
# ScheduleTemplate (#19) — per-tournament scheduling defaults.
#
# One row per Tournament. Auto-created by the post_save receiver below so
# no caller has to remember to materialise it. Defaults are pinned to
# module-level timedelta constants so future resolvers (#41 league
# overrides, #26 auto-placement) share one source of truth and so the
# 25-minute value in MatchReferee._DEFAULT_EFFECTIVE_DURATION has a
# documented twin here (spec §5.2).
# ---------------------------------------------------------------------------

_DEFAULT_MATCH_DURATION = datetime.timedelta(minutes=25)
_DEFAULT_BREAK = datetime.timedelta(minutes=5)


class ScheduleTemplate(models.Model):
    """Per-tournament scheduling defaults.

    Holds the fallback match duration and break used by the schedule grid
    when neither the match nor (future) league override specifies one,
    plus the tournament-wide toggle that gates auto-placement (#26).

    The row is created automatically on ``Tournament`` creation by the
    ``_ensure_schedule_template`` signal below — callers should treat
    ``tournament.schedule_template`` as always present.
    """

    tournament = models.OneToOneField(
        "core.Tournament",
        on_delete=models.CASCADE,
        related_name="schedule_template",
    )
    default_match_duration = models.DurationField(default=_DEFAULT_MATCH_DURATION)
    break_between_matches = models.DurationField(default=_DEFAULT_BREAK)
    autoplace_enabled = models.BooleanField(default=True)

    class Meta:
        verbose_name = "schedule template"
        verbose_name_plural = "schedule templates"

    def __str__(self) -> str:
        return f"ScheduleTemplate({self.tournament})"


# post_save receiver lives at module level so it registers on app load.
# Imports are deferred to the bottom-of-file style used by the
# MatchReferee m2m_changed receiver above.
from django.db.models.signals import post_save  # noqa: E402

from core.models import Tournament  # noqa: E402


@receiver(
    post_save,
    sender=Tournament,
    dispatch_uid="soccer.create_schedule_template",
)
def _ensure_schedule_template(sender, instance, created, **kwargs):
    """Materialise the Tournament's ``ScheduleTemplate`` on creation.

    ``created`` guards against re-saves churning the table.
    ``get_or_create`` keeps the signal idempotent when a fixture or the
    back-fill data migration has already created the row, avoiding a
    spurious ``IntegrityError`` on the OneToOne unique constraint.
    ``dispatch_uid`` prevents double-registration if the module is
    re-imported (tests that force reload).
    """
    if created:
        ScheduleTemplate.objects.get_or_create(tournament=instance)
```

Note: `Tournament` is already imported transitively via other modules but not directly in `soccer/models.py`. Add the `from core.models import Tournament` line *inside* the signal block as shown — it mirrors the existing bottom-of-file import pattern for `m2m_changed`/`receiver` at lines 1494–1495 and keeps it off the top-of-file import list (which would cause a `NameError` because `Tournament` is not currently used at module top).

- [ ] **Step 2: Regenerate migrations**

Run: `uv run python manage.py makemigrations soccer --dry-run`

Expected: Django reports one new model `ScheduleTemplate` in a migration numbered `0013`.

- [ ] **Step 3: Create the migration for real**

Run: `uv run python manage.py makemigrations soccer -n scheduletemplate`

Expected: `soccer/migrations/0013_scheduletemplate.py` created.

---

## Task 3: Add data back-fill to the migration

**Files:**
- Modify: `soccer/migrations/0013_scheduletemplate.py`

- [ ] **Step 1: Inspect the generated migration**

Run: `cat soccer/migrations/0013_scheduletemplate.py`

Expected: a single `CreateModel("ScheduleTemplate", ...)` operation with the three fields plus `tournament` OneToOne.

- [ ] **Step 2: Append the back-fill `RunPython` operation**

Edit the migration so its `operations` list becomes:

```python
def _backfill_schedule_templates(apps, schema_editor):
    Tournament = apps.get_model("core", "Tournament")
    ScheduleTemplate = apps.get_model("soccer", "ScheduleTemplate")
    for t in Tournament.objects.all():
        ScheduleTemplate.objects.get_or_create(tournament=t)


class Migration(migrations.Migration):

    dependencies = [
        # keep whatever makemigrations generated
    ]

    operations = [
        # ...existing CreateModel...
        migrations.RunPython(
            _backfill_schedule_templates,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
```

Keep `_backfill_schedule_templates` at module level so `RunPython` can pickle the reference. Reverse is a no-op — the `DeleteModel` on unapply already drops the rows.

- [ ] **Step 3: Apply the migration**

Run: `uv run python manage.py migrate soccer`

Expected: `Applying soccer.0013_scheduletemplate... OK`.

- [ ] **Step 4: Run the model tests**

Run: `uv run pytest soccer/tests/test_schedule_template_models.py -v`

Expected: `TestScheduleTemplateAutoCreate` class — all five tests PASS. `TestScheduleTemplateFactory::test_factory_returns_existing_template` still FAILs with `ImportError: cannot import name 'ScheduleTemplateFactory'` — that's expected; Task 4 adds the factory.

---

## Task 4: Add factory

**Files:**
- Modify: `soccer/tests/factories.py`

- [ ] **Step 1: Add `ScheduleTemplate` to the model imports near the top**

Edit the import block (lines 14–21) so `ScheduleTemplate` is included:

```python
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    RefereeAvailability,
    RefereeLeagueEligibility,
    ScheduleTemplate,
)
```

- [ ] **Step 2: Append the factory at the end of the file**

```python
class ScheduleTemplateFactory(factory.django.DjangoModelFactory):
    """Returns the ``ScheduleTemplate`` that ``TournamentFactory``'s
    ``post_save`` signal already created, instead of tripping the
    OneToOne unique constraint with a second insert.
    """

    class Meta:
        model = ScheduleTemplate
        django_get_or_create = ("tournament",)

    tournament = factory.SubFactory(TournamentFactory)
```

- [ ] **Step 3: Run the factory test**

Run: `uv run pytest soccer/tests/test_schedule_template_models.py::TestScheduleTemplateFactory -v`

Expected: PASS.

- [ ] **Step 4: Run the full new test module**

Run: `uv run pytest soccer/tests/test_schedule_template_models.py -v`

Expected: 6 tests PASS.

---

## Task 5: Add admin

**Files:**
- Modify: `soccer/admin.py`

- [ ] **Step 1: Import `ScheduleTemplate`**

Add `ScheduleTemplate` to whatever import line brings in soccer models at the top of `soccer/admin.py` (match the existing import style).

- [ ] **Step 2: Register the admin**

Append to `soccer/admin.py`:

```python
@admin.register(ScheduleTemplate)
class ScheduleTemplateAdmin(admin.ModelAdmin):
    list_display = (
        "tournament",
        "default_match_duration",
        "break_between_matches",
        "autoplace_enabled",
    )
    list_filter = ("autoplace_enabled",)
    list_select_related = ("tournament",)
    search_fields = ("tournament__name",)
    autocomplete_fields = ("tournament",)

    def get_readonly_fields(self, request, obj=None):
        """Freeze ``tournament`` once set.

        The row is owned by the ``post_save`` signal on
        ``Tournament``; mutating the FK from the admin either collides
        with an existing template (IntegrityError on the OneToOne) or
        strands the old tournament without one until a second save
        re-fires the signal. Mirrors ``SoccerStageConfigAdmin``'s
        freeze on ``stage``.
        """
        base = list(super().get_readonly_fields(request, obj))
        if obj is not None and "tournament" not in base:
            base.append("tournament")
        return tuple(base)
```

- [ ] **Step 3: Verify Django's system checks pass**

Run: `uv run python manage.py check`

Expected: `System check identified no issues (0 silenced).`

Note: `autocomplete_fields = ("tournament",)` requires `TournamentAdmin` to define `search_fields`. Verify with:

Run: `grep -n "search_fields" core/admin.py`

Expected: a `search_fields` line under `TournamentAdmin`. If absent, replace `autocomplete_fields` with `raw_id_fields = ("tournament",)` in the admin block above.

---

## Task 6: Admin smoke test

**Files:**
- Modify: `soccer/tests/test_admin.py`

- [ ] **Step 1: Read the file's existing style**

Run: `head -40 soccer/tests/test_admin.py`

Find the pattern used for loading admin changelist/change pages (likely `client.get(reverse("admin:<app>_<model>_changelist"))` with a staff-user fixture).

- [ ] **Step 2: Add a smoke test matching that style**

Example skeleton (adapt to the actual file conventions):

```python
@pytest.mark.django_db
def test_schedule_template_admin_changelist_loads(admin_client):
    from core.tests.factories import TournamentFactory

    TournamentFactory()  # signal auto-creates the template
    url = reverse("admin:soccer_scheduletemplate_changelist")
    resp = admin_client.get(url)
    assert resp.status_code == 200
```

If the existing file uses a different fixture (`staff_client`, custom `Client` setup), mirror it.

- [ ] **Step 3: Run the admin tests**

Run: `uv run pytest soccer/tests/test_admin.py -v`

Expected: all tests pass, including the new one.

---

## Task 7: Full test + lint pass

- [ ] **Step 1: Run the full soccer test suite**

Run: `uv run pytest soccer/ -v`

Expected: 0 failures.

- [ ] **Step 2: Run the full project test suite (catches core regressions from the new signal)**

Run: `uv run pytest`

Expected: 0 failures. If an existing test creates a `Tournament` and then asserts related-object counts, the new template may tip a count; investigate and fix rather than suppress.

- [ ] **Step 3: Run ruff**

Run: `uv run ruff check . && uv run ruff format --check .`

Expected: clean.

- [ ] **Step 4: Run Django system checks including migrations**

Run: `uv run python manage.py makemigrations --check --dry-run`

Expected: `No changes detected`.

---

## Task 8: Commit as logically separated commits

- [ ] **Step 1: Stage and commit the model + migration**

```bash
git add soccer/models.py soccer/migrations/0013_scheduletemplate.py
git commit -F - <<'EOF'
feat(soccer): ScheduleTemplate model + auto-create signal (#19)

Per-tournament scheduling defaults (default match duration, break,
autoplace toggle) with a post_save receiver on Tournament that
materialises the OneToOne row on creation. Defaults pinned to
module-level timedelta constants so #41 and #26 share one source of
truth with the 25-minute fallback already hard-coded in MatchReferee.

- Add ScheduleTemplate with 25min / 5min / autoplace=True defaults
- Register post_save receiver with dispatch_uid for idempotency
- Back-fill existing tournaments in the migration via RunPython
EOF
```

- [ ] **Step 2: Stage and commit the factory**

```bash
git add soccer/tests/factories.py
git commit -F - <<'EOF'
test(soccer): ScheduleTemplateFactory with get_or_create (#19)

The post_save signal already creates a template for every tournament,
so the factory must use django_get_or_create to return the existing
row instead of tripping the OneToOne unique constraint.
EOF
```

- [ ] **Step 3: Stage and commit the model tests**

```bash
git add soccer/tests/test_schedule_template_models.py
git commit -F - <<'EOF'
test(soccer): cover ScheduleTemplate auto-create + factory (#19)

Pin the spec defaults (25min / 5min / autoplace=True), the signal
idempotency on re-save, OneToOne uniqueness, cascade delete, and
the factory's get_or_create behaviour.
EOF
```

- [ ] **Step 4: Stage and commit the admin + admin test**

```bash
git add soccer/admin.py soccer/tests/test_admin.py
git commit -F - <<'EOF'
feat(soccer): ScheduleTemplateAdmin with frozen tournament FK (#19)

Standalone admin (core cannot import from soccer, so an inline on
TournamentAdmin is not possible — mirrors SoccerStageConfigAdmin).
Tournament FK is frozen once set to avoid the same foot-gun that
SoccerStageConfigAdmin's stage freeze guards against.

- Register ScheduleTemplateAdmin with list_select_related + search
- Freeze tournament FK on the change form via get_readonly_fields
- Admin smoke test loads the changelist for a staff user
EOF
```

---

## Self-Review Notes

- **Spec coverage:** Every acceptance criterion in issue #19 maps to a task: model (T2), signal (T2), admin (T5), factory (T4), tests (T1+T3+T6). Explicit non-goal (MatchReferee wiring) is deliberately absent — matches the "A" scope decision locked in during brainstorming.
- **Placeholder scan:** No TBDs, no "add appropriate error handling". The one conditional (`autocomplete_fields` vs `raw_id_fields`) is resolved by an explicit verification step with a concrete fallback.
- **Type consistency:** `_DEFAULT_MATCH_DURATION` / `_DEFAULT_BREAK` are referenced identically in T1 (test imports) and T2 (module definition). `django_get_or_create = ("tournament",)` matches between factory code (T4) and the test that depends on it (T1).
- **Import placement:** The plan matches the existing deferred-import pattern at `soccer/models.py:1494–1495` — reviewers won't think this is weirder than the surrounding code.
