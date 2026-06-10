# Soccer Robot Inspection Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add daily per-robot inspection recording, a robot photo gallery, and a MAC-address module registry to the `soccer` app, scoped to Vision and Infrared leagues.

**Architecture:** Everything lives in the existing `soccer` app following its module-per-concern convention. New models go in `soccer/models.py`; rule-derived criteria templates in `soccer/inspection_criteria.py`; domain helpers in `soccer/inspection.py`; views in `soccer/inspection_views.py`; forms in `soccer/inspection_forms.py`. Views reuse the existing `core/mixins.py` permission/scope mixins. A per-league `LeagueInspectionProfile` (Host-managed) marks a league inspectable, selects its template, and declares robots-per-team.

**Tech Stack:** Django 6.0, Python 3.14, PostgreSQL/SQLite, pytest + pytest-django + factory-boy, django-auditlog, Pillow (new, for `ImageField`), uv for packaging.

**Spec:** `docs/superpowers/specs/2026-06-10-soccer-robot-inspection-design.md`

---

## File Structure

**New files:**
- `soccer/inspection_criteria.py` — `Criterion` dataclass + per-category templates (pure data + evaluation).
- `soccer/inspection.py` — domain helpers: `ensure_robots`, `tournament_today`, `suggest_result`, `team_inspection_status`, `normalize_mac`.
- `soccer/inspection_forms.py` — `LeagueInspectionProfileForm`, `ModuleForm`, `RobotPhotoForm`.
- `soccer/inspection_views.py` — all inspection CBVs.
- `soccer/templates/inspection/*.html` — dashboard, robot page, module registry, profile form.
- `soccer/tests/test_inspection_*.py` — one test module per concern.

**Modified files:**
- `soccer/models.py` — new models + auditlog registration.
- `soccer/tests/factories.py` — new factories.
- `soccer/urls.py` — new URL patterns.
- `soccer/views.py` (or schedule/results views) — match-flag badge wiring.
- `rcj_scoreboard/settings.py` — `MEDIA_ROOT` / `MEDIA_URL`.
- `rcj_scoreboard/urls.py` — dev media serving.
- `pyproject.toml` — Pillow dependency (via `uv add`).
- `.gitignore` — ignore `media/`.

---

## Phase 0 — Dependencies & media settings

### Task 0.1: Add Pillow dependency

**Files:**
- Modify: `pyproject.toml` (via uv)

- [ ] **Step 1: Add Pillow as a runtime dependency**

`ImageField` validates uploads with Pillow at runtime, so it belongs in the main dependency list, not dev.

Run:
```bash
uv add pillow
```
Expected: `pyproject.toml` `[project].dependencies` now includes a `pillow` entry; `uv.lock` updated; install succeeds.

- [ ] **Step 2: Verify Pillow imports**

Run:
```bash
uv run python -c "import PIL; print(PIL.__version__)"
```
Expected: prints a version string (e.g. `11.x.x`), no ImportError.

- [ ] **Step 3: Commit**

```bash
git add pyproject.toml uv.lock
git commit -F - <<'EOF'
build: add Pillow for robot photo ImageField

The inspection feature stores robot photos via ImageField, which requires
Pillow at runtime for image validation and processing.

- Add pillow to project dependencies via uv
EOF
```

### Task 0.2: Configure media storage

**Files:**
- Modify: `rcj_scoreboard/settings.py:128-143`
- Modify: `rcj_scoreboard/urls.py`
- Modify: `.gitignore`

- [ ] **Step 1: Add MEDIA settings**

In `rcj_scoreboard/settings.py`, directly after the static files block (after `STATICFILES_DIRS = [BASE_DIR / "static"]`), add:

```python
# User-uploaded media (robot inspection photos). Served by Django only in
# DEBUG (see rcj_scoreboard/urls.py); production needs a real media route
# (WhiteNoise serves static only) — tracked as a deployment concern.
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
```

The existing `STORAGES["default"]` already uses `FileSystemStorage`, which honours `MEDIA_ROOT` — no change needed there.

- [ ] **Step 2: Serve media in DEBUG**

In `rcj_scoreboard/urls.py`, add imports at the top and append a dev-only static route at the bottom:

```python
"""Root URL configuration for rcj_scoreboard."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include(([], "api_v1"))),
    path("accounts/", include("core.auth_urls")),
    path("t/<slug:slug>/", include("core.tournament_urls")),
    path("t/<slug:slug>/", include("soccer.urls")),
    path("", include("core.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
```

- [ ] **Step 3: Ignore the media directory**

Append to `.gitignore`:
```
# User-uploaded media (robot photos)
/media/
```

- [ ] **Step 4: Verify Django still boots**

Run:
```bash
uv run python manage.py check
```
Expected: `System check identified no issues`.

- [ ] **Step 5: Commit**

```bash
git add rcj_scoreboard/settings.py rcj_scoreboard/urls.py .gitignore
git commit -F - <<'EOF'
feat: configure media storage for uploaded files

The inspection feature needs user-uploaded robot photos, but the project
had no MEDIA_ROOT/MEDIA_URL configured. This adds filesystem media storage
and a DEBUG-only serving route.

- Add MEDIA_URL/MEDIA_ROOT pointing at BASE_DIR/media
- Serve media via static() only when DEBUG (prod route is a deploy concern)
- Gitignore the media/ directory
EOF
```

---

## Phase 1 — Models

All models are added to `soccer/models.py`. First update the imports.

### Task 1.1: Extend soccer/models.py imports

**Files:**
- Modify: `soccer/models.py:1-13`

- [ ] **Step 1: Add the imports the new models need**

Change the import block at the top of `soccer/models.py` to add `RegexValidator`, `Upper`, and `League`:

```python
"""Per-stage configuration for soccer leagues."""

import datetime
import zoneinfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import (
    MaxLengthValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models
from django.db.models.functions import Upper
from django.db.models.signals import m2m_changed, post_save
from django.dispatch import receiver

from core.models import League, Stage, StageEntry, Team, Tournament, Venue
```

- [ ] **Step 2: Verify imports load**

Run:
```bash
uv run python -c "import soccer.models"
```
Expected: no error.

- [ ] **Step 3: Commit**

```bash
git add soccer/models.py
git commit -m "chore(soccer): add imports for inspection models"
```

### Task 1.2: LeagueInspectionProfile model

**Files:**
- Modify: `soccer/models.py` (append model, before the auditlog block)
- Test: `soccer/tests/test_inspection_models.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_models.py`:

```python
import pytest

from core.tests.factories import LeagueFactory
from soccer.models import LeagueInspectionProfile

pytestmark = pytest.mark.django_db


def test_profile_defaults_to_two_robots():
    league = LeagueFactory()
    profile = LeagueInspectionProfile.objects.create(
        league=league,
        category=LeagueInspectionProfile.Category.INFRARED,
    )
    assert profile.robots_per_team == 2


def test_profile_is_one_to_one_with_league():
    league = LeagueFactory()
    LeagueInspectionProfile.objects.create(
        league=league,
        category=LeagueInspectionProfile.Category.VISION,
    )
    with pytest.raises(Exception):
        LeagueInspectionProfile.objects.create(
            league=league,
            category=LeagueInspectionProfile.Category.INFRARED,
        )
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_models.py -v`
Expected: FAIL — `ImportError: cannot import name 'LeagueInspectionProfile'`.

- [ ] **Step 3: Implement the model**

In `soccer/models.py`, append after the last model class and **before** the auditlog registration block at the bottom:

```python
class LeagueInspectionProfile(models.Model):
    """Per-league inspection config. Marks a soccer league inspectable.

    Resolves the fact that ``core.League`` has no machine-readable type:
    a Host picks the ``category`` (which selects the criteria template)
    and declares how many robots each team fields.
    """

    class Category(models.TextChoices):
        VISION = "vision", "Soccer Vision"
        INFRARED = "infrared", "Soccer Infrared"

    league = models.OneToOneField(
        League,
        on_delete=models.CASCADE,
        related_name="inspection_profile",
    )
    category = models.CharField(max_length=16, choices=Category.choices)
    robots_per_team = models.PositiveSmallIntegerField(
        default=2,
        validators=[MinValueValidator(1)],
        help_text="Robots auto-created per team. Lowering never deletes.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Inspection profile for {self.league.name}"
```

- [ ] **Step 4: Make the migration**

Run:
```bash
uv run python manage.py makemigrations soccer
```
Expected: a new migration creating `LeagueInspectionProfile`.

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_models.py -v`
Expected: PASS (2 tests).

- [ ] **Step 6: Commit**

```bash
git add soccer/models.py soccer/migrations/ soccer/tests/test_inspection_models.py
git commit -F - <<'EOF'
feat(soccer): add LeagueInspectionProfile model

core.League has no category field, so nothing can select the right
inspection template. This per-league profile (Vision/Infrared) marks a
league inspectable, selects the template, and declares robots-per-team.

- OneToOne with core.League, category TextChoices, robots_per_team default 2
- Add migration and model tests
EOF
```

### Task 1.3: Robot model

**Files:**
- Modify: `soccer/models.py`
- Test: `soccer/tests/test_inspection_models.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_models.py`:

```python
from core.tests.factories import TeamFactory
from soccer.models import Robot


def test_robot_number_unique_per_team():
    team = TeamFactory()
    Robot.objects.create(team=team, number=1)
    with pytest.raises(Exception):
        Robot.objects.create(team=team, number=1)


def test_same_number_allowed_across_teams():
    team_a = TeamFactory()
    team_b = TeamFactory()
    Robot.objects.create(team=team_a, number=1)
    Robot.objects.create(team=team_b, number=1)  # must not raise
    assert Robot.objects.filter(number=1).count() == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k robot -v`
Expected: FAIL — `cannot import name 'Robot'`.

- [ ] **Step 3: Implement the model**

In `soccer/models.py`, append after `LeagueInspectionProfile`:

```python
class Robot(models.Model):
    """A single robot fielded by a team. Auto-created from the league
    profile's ``robots_per_team`` (see soccer.inspection.ensure_robots)."""

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="robots")
    number = models.PositiveSmallIntegerField(help_text="1-based index within the team.")
    name = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["team", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["team", "number"],
                name="soccer_robot_team_number_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.team.name} — robot {self.number}"
```

- [ ] **Step 4: Make the migration**

Run: `uv run python manage.py makemigrations soccer`
Expected: migration creating `Robot`.

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k robot -v`
Expected: PASS (2 tests).

- [ ] **Step 6: Commit**

```bash
git add soccer/models.py soccer/migrations/ soccer/tests/test_inspection_models.py
git commit -m "feat(soccer): add Robot model (unique number per team)"
```

### Task 1.4: Module model (MAC registry)

**Files:**
- Modify: `soccer/models.py`
- Create: `soccer/inspection.py` (only `normalize_mac` for now)
- Test: `soccer/tests/test_inspection_models.py`

- [ ] **Step 1: Write the failing test for MAC normalization**

Create `soccer/tests/test_inspection_mac.py`:

```python
from soccer.inspection import normalize_mac


def test_normalize_mac_colon_lowercase():
    assert normalize_mac("a1:b2:c3:d4:e5:f6") == "A1:B2:C3:D4:E5:F6"


def test_normalize_mac_no_separators():
    assert normalize_mac("a1b2c3d4e5f6") == "A1:B2:C3:D4:E5:F6"


def test_normalize_mac_dash_separators():
    assert normalize_mac("A1-B2-C3-D4-E5-F6") == "A1:B2:C3:D4:E5:F6"


def test_normalize_mac_leaves_garbage_for_validator():
    # Not 12 hex digits — return stripped/upper so the field validator rejects.
    assert normalize_mac("not-a-mac") == "NOT-A-MAC"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_mac.py -v`
Expected: FAIL — `No module named 'soccer.inspection'`.

- [ ] **Step 3: Create `soccer/inspection.py` with `normalize_mac`**

```python
"""Domain helpers for soccer robot inspection."""

import re

_MAC_HEX_RE = re.compile(r"[0-9A-Fa-f]")
MAC_PATTERN = r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$"


def normalize_mac(raw: str) -> str:
    """Normalise a MAC to uppercase colon-separated form.

    Accepts colon/dash/dot/space/no separators. If the input does not
    contain exactly 12 hex digits, returns the stripped uppercase string
    unchanged so the field-level validator (MAC_PATTERN) rejects it.
    """
    hex_only = "".join(_MAC_HEX_RE.findall(raw)).upper()
    if len(hex_only) == 12:
        return ":".join(hex_only[i : i + 2] for i in range(0, 12, 2))
    return raw.strip().upper()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_mac.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Write the failing test for the Module model**

Append to `soccer/tests/test_inspection_models.py`:

```python
from core.tests.factories import TournamentFactory
from soccer.models import Module


def test_module_mac_normalized_on_save():
    tournament = TournamentFactory()
    module = Module.objects.create(tournament=tournament, mac_address="a1b2c3d4e5f6")
    assert module.mac_address == "A1:B2:C3:D4:E5:F6"


def test_module_mac_unique_per_tournament():
    tournament = TournamentFactory()
    Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    with pytest.raises(Exception):
        # Same MAC, different input casing/format, same tournament.
        Module.objects.create(tournament=tournament, mac_address="a1-b2-c3-d4-e5-f6")


def test_same_mac_allowed_across_tournaments():
    t1 = TournamentFactory()
    t2 = TournamentFactory()
    Module.objects.create(tournament=t1, mac_address="A1:B2:C3:D4:E5:F6")
    Module.objects.create(tournament=t2, mac_address="A1:B2:C3:D4:E5:F6")  # no raise
    assert Module.objects.count() == 2
```

- [ ] **Step 6: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k module -v`
Expected: FAIL — `cannot import name 'Module'`.

- [ ] **Step 7: Implement the Module model**

In `soccer/models.py`, append after `Robot`. Add the import of `normalize_mac`/`MAC_PATTERN` at the top of the file is **not** done (avoid a models→inspection import cycle in the wrong direction); instead inline the regex via `RegexValidator` and import `normalize_mac` lazily inside `save`:

```python
class Module(models.Model):
    """A hardware module (e.g. communication module) identified by MAC.

    Tournament-scoped: the same physical MAC may recur across tournaments.
    Assigned to at most one robot; a robot may hold several modules.
    """

    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="inspection_modules",
    )
    mac_address = models.CharField(
        max_length=17,
        validators=[
            RegexValidator(
                r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$",
                "Enter a valid MAC address (e.g. A1:B2:C3:D4:E5:F6).",
            )
        ],
    )
    label = models.CharField(max_length=100, blank=True)
    module_type = models.CharField(max_length=32, default="comm")
    robot = models.ForeignKey(
        Robot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="modules",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tournament", "mac_address"]
        constraints = [
            models.UniqueConstraint(
                "tournament",
                Upper("mac_address"),
                name="soccer_module_tournament_mac_ci_uniq",
            ),
        ]

    def save(self, *args, **kwargs):
        from soccer.inspection import normalize_mac

        if self.mac_address:
            self.mac_address = normalize_mac(self.mac_address)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.mac_address} ({self.module_type})"
```

- [ ] **Step 8: Make the migration**

Run: `uv run python manage.py makemigrations soccer`
Expected: migration creating `Module`.

- [ ] **Step 9: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k module soccer/tests/test_inspection_mac.py -v`
Expected: PASS.

- [ ] **Step 10: Commit**

```bash
git add soccer/models.py soccer/inspection.py soccer/migrations/ soccer/tests/test_inspection_models.py soccer/tests/test_inspection_mac.py
git commit -F - <<'EOF'
feat(soccer): add Module MAC registry model

Inspectors need to associate a module's MAC address with a robot. Modules
are tournament-scoped (the same physical MAC can recur across tournaments)
and assigned to at most one robot.

- Add Module model with case-insensitive MAC uniqueness per tournament
- Normalise MAC to uppercase colon form on save via soccer.inspection
- Add normalize_mac helper and tests
EOF
```

### Task 1.5: Inspection + InspectionMeasurement models

**Files:**
- Modify: `soccer/models.py`
- Test: `soccer/tests/test_inspection_models.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_models.py`:

```python
import datetime

from soccer.models import Inspection, InspectionMeasurement


def _robot():
    return Robot.objects.create(team=TeamFactory(), number=1)


def test_one_inspection_per_robot_per_day():
    robot = _robot()
    day = datetime.date(2026, 6, 10)
    Inspection.objects.create(robot=robot, inspection_date=day, result=Inspection.Result.PASS)
    with pytest.raises(Exception):
        Inspection.objects.create(robot=robot, inspection_date=day, result=Inspection.Result.FAIL)


def test_measurement_unique_per_criterion():
    robot = _robot()
    insp = Inspection.objects.create(
        robot=robot, inspection_date=datetime.date(2026, 6, 10), result=Inspection.Result.PASS
    )
    InspectionMeasurement.objects.create(inspection=insp, criterion_key="diameter_cm", value_number=17)
    with pytest.raises(Exception):
        InspectionMeasurement.objects.create(inspection=insp, criterion_key="diameter_cm", value_number=18)


def test_ok_results_constant():
    assert Inspection.Result.PASS in Inspection.OK_RESULTS
    assert Inspection.Result.CONDITIONAL in Inspection.OK_RESULTS
    assert Inspection.Result.FAIL not in Inspection.OK_RESULTS
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k "inspection or measurement or ok_results" -v`
Expected: FAIL — `cannot import name 'Inspection'`.

- [ ] **Step 3: Implement the models**

In `soccer/models.py`, append after `Module`:

```python
class Inspection(models.Model):
    """One daily inspection record per robot (latest edit wins)."""

    class Result(models.TextChoices):
        PASS = "pass", "Pass"
        FAIL = "fail", "Fail"
        CONDITIONAL = "conditional", "Conditional"

    #: Results that count as "cleared" for the soft match-flag warning.
    OK_RESULTS = frozenset({Result.PASS, Result.CONDITIONAL})

    robot = models.ForeignKey(Robot, on_delete=models.CASCADE, related_name="inspections")
    inspection_date = models.DateField()
    result = models.CharField(max_length=12, choices=Result.choices)
    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-inspection_date", "robot"]
        constraints = [
            models.UniqueConstraint(
                fields=["robot", "inspection_date"],
                name="soccer_inspection_robot_date_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.robot} on {self.inspection_date}: {self.result}"


class InspectionMeasurement(models.Model):
    """One recorded value per inspection criterion (see inspection_criteria)."""

    inspection = models.ForeignKey(
        Inspection, on_delete=models.CASCADE, related_name="measurements"
    )
    criterion_key = models.CharField(max_length=40)
    value_number = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    value_bool = models.BooleanField(null=True, blank=True)
    value_text = models.CharField(max_length=200, blank=True)
    passed = models.BooleanField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["inspection", "criterion_key"],
                name="soccer_measurement_inspection_key_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.criterion_key} = {self.value_number or self.value_bool}"
```

- [ ] **Step 4: Make the migration**

Run: `uv run python manage.py makemigrations soccer`
Expected: migration creating `Inspection` and `InspectionMeasurement`.

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k "inspection or measurement or ok_results" -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/models.py soccer/migrations/ soccer/tests/test_inspection_models.py
git commit -F - <<'EOF'
feat(soccer): add Inspection and InspectionMeasurement models

Robots are inspected and certified daily; the rules' measured values are
captured per criterion. One inspection per robot per day (re-inspection
edits in place); CONDITIONAL/PASS count as OK for downstream flags.

- Inspection: unique(robot, inspection_date), Result choices + OK_RESULTS
- InspectionMeasurement: one row per criterion_key, number/bool/text + passed
- Add migration and model tests
EOF
```

### Task 1.6: RobotPhoto model

**Files:**
- Modify: `soccer/models.py`
- Test: `soccer/tests/test_inspection_models.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_models.py`:

```python
from soccer.models import RobotPhoto, robot_photo_path


def test_robot_photo_path_groups_by_tournament_and_team():
    robot = _robot()
    photo = RobotPhoto(robot=robot)
    path = robot_photo_path(photo, "front.jpg")
    tournament_id = robot.team.league.tournament_id
    assert path == f"robots/{tournament_id}/{robot.team.pk}/front.jpg"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k robot_photo -v`
Expected: FAIL — `cannot import name 'RobotPhoto'`.

- [ ] **Step 3: Implement the model**

In `soccer/models.py`, append after `InspectionMeasurement`:

```python
def robot_photo_path(instance, filename):
    """media/robots/<tournament_id>/<team_id>/<filename>."""
    team = instance.robot.team
    return f"robots/{team.league.tournament_id}/{team.pk}/{filename}"


class RobotPhoto(models.Model):
    """A photo in a robot's gallery, optionally tagged to a day's inspection."""

    robot = models.ForeignKey(Robot, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to=robot_photo_path)
    caption = models.CharField(max_length=200, blank=True)
    inspection = models.ForeignKey(
        Inspection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="photos",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["robot", "-created_at"]

    def __str__(self):
        return f"Photo of {self.robot}"
```

- [ ] **Step 4: Make the migration**

Run: `uv run python manage.py makemigrations soccer`
Expected: migration creating `RobotPhoto`.

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k robot_photo -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/models.py soccer/migrations/ soccer/tests/test_inspection_models.py
git commit -m "feat(soccer): add RobotPhoto gallery model"
```

### Task 1.7: Register inspection models with auditlog

**Files:**
- Modify: `soccer/models.py` (auditlog block at bottom)
- Test: `soccer/tests/test_inspection_models.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_models.py`:

```python
from auditlog.registry import auditlog as _auditlog


def test_inspection_models_are_audited():
    registered = _auditlog.get_models()
    assert LeagueInspectionProfile in registered
    assert Robot in registered
    assert Module in registered
    assert Inspection in registered
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k audited -v`
Expected: FAIL — the new models are not registered.

- [ ] **Step 3: Add registrations**

In the auditlog block at the bottom of `soccer/models.py`, add after the existing `auditlog.register(...)` calls:

```python
# Inspection feature — config and per-robot records must be traceable for
# the "who certified this robot / changed this MAC?" forensic path.
auditlog.register(LeagueInspectionProfile)
auditlog.register(Robot)
auditlog.register(Module)
auditlog.register(Inspection)
auditlog.register(InspectionMeasurement)
auditlog.register(RobotPhoto)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_models.py -k audited -v`
Expected: PASS.

- [ ] **Step 5: Run the full inspection model suite**

Run: `uv run pytest soccer/tests/test_inspection_models.py soccer/tests/test_inspection_mac.py -v`
Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/models.py soccer/tests/test_inspection_models.py
git commit -m "feat(soccer): register inspection models with auditlog"
```

### Task 1.8: Test factories for inspection models

**Files:**
- Modify: `soccer/tests/factories.py`
- Test: `soccer/tests/test_inspection_factories.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_factories.py`:

```python
import pytest

from soccer.tests.factories import (
    InspectionFactory,
    LeagueInspectionProfileFactory,
    ModuleFactory,
    RobotFactory,
)

pytestmark = pytest.mark.django_db


def test_factories_build_valid_objects():
    profile = LeagueInspectionProfileFactory()
    assert profile.pk and profile.robots_per_team >= 1

    robot = RobotFactory()
    assert robot.pk and robot.number >= 1

    module = ModuleFactory()
    assert module.pk and module.mac_address

    inspection = InspectionFactory()
    assert inspection.pk and inspection.result
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_factories.py -v`
Expected: FAIL — `cannot import name 'RobotFactory'`.

- [ ] **Step 3: Add the factories**

Append to `soccer/tests/factories.py` (note the existing file already imports `factory`, `TeamFactory`, `StageFactory`; add a `TournamentFactory` import if not present — check the top of the file and reuse existing imports):

```python
import datetime

from core.tests.factories import TeamFactory, TournamentFactory
from soccer.models import (
    Inspection,
    LeagueInspectionProfile,
    Module,
    Robot,
)


class LeagueInspectionProfileFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.LeagueInspectionProfile"

    league = factory.SubFactory("core.tests.factories.LeagueFactory")
    category = LeagueInspectionProfile.Category.INFRARED
    robots_per_team = 2


class RobotFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.Robot"

    team = factory.SubFactory(TeamFactory)
    number = factory.Sequence(lambda n: n + 1)


class ModuleFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.Module"

    tournament = factory.SubFactory(TournamentFactory)
    mac_address = factory.Sequence(lambda n: f"A1:B2:C3:D4:E5:{n % 100:02X}")
    module_type = "comm"


class InspectionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.Inspection"

    robot = factory.SubFactory(RobotFactory)
    inspection_date = factory.LazyFunction(datetime.date.today)
    result = Inspection.Result.PASS
```

> Note: if `soccer/tests/factories.py` already imports `factory` at the top, do not duplicate the import. Place the new `import datetime` / `from core...` lines with the existing imports at the top of the file, and the factory classes at the bottom.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_factories.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/tests/factories.py soccer/tests/test_inspection_factories.py
git commit -m "test(soccer): add factories for inspection models"
```

---

## Phase 2 — Criteria templates

### Task 2.1: Criterion dataclass + evaluation

**Files:**
- Create: `soccer/inspection_criteria.py`
- Test: `soccer/tests/test_inspection_criteria.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_criteria.py`:

```python
from soccer.inspection_criteria import BOOL, NUMBER, Criterion


def test_number_criterion_passes_at_or_below_limit():
    c = Criterion("diameter_cm", "Diameter", NUMBER, "cm", limit=18.0)
    assert c.evaluate(value_number=18.0) is True
    assert c.evaluate(value_number=17.5) is True
    assert c.evaluate(value_number=18.1) is False


def test_number_criterion_none_value_is_unknown():
    c = Criterion("diameter_cm", "Diameter", NUMBER, "cm", limit=18.0)
    assert c.evaluate(value_number=None) is None


def test_bool_criterion_matches_expected():
    c = Criterion("top_marker", "Top marker", BOOL)
    assert c.evaluate(value_bool=True) is True
    assert c.evaluate(value_bool=False) is False
    assert c.evaluate(value_bool=None) is None


def test_number_criterion_no_limit_always_passes_when_present():
    c = Criterion("weight_g", "Weight", NUMBER, "g", limit=None)
    assert c.evaluate(value_number=9999) is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_criteria.py -v`
Expected: FAIL — `No module named 'soccer.inspection_criteria'`.

- [ ] **Step 3: Implement the dataclass**

Create `soccer/inspection_criteria.py`:

```python
"""Built-in, rules-derived inspection criteria templates (soccer)."""

from dataclasses import dataclass

NUMBER = "number"
BOOL = "bool"


@dataclass(frozen=True)
class Criterion:
    """One inspectable property.

    NUMBER criteria record a measured value and pass when value <= limit
    (or always, if limit is None). BOOL criteria record a checkbox and pass
    when value == expected.
    """

    key: str
    label: str
    kind: str
    unit: str = ""
    limit: float | None = None
    expected: bool = True

    def evaluate(self, *, value_number=None, value_bool=None):
        """Return True/False, or None when the value is missing (unknown)."""
        if self.kind == NUMBER:
            if value_number is None:
                return None
            if self.limit is None:
                return True
            return float(value_number) <= self.limit
        if self.kind == BOOL:
            if value_bool is None:
                return None
            return value_bool == self.expected
        return None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_criteria.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/inspection_criteria.py soccer/tests/test_inspection_criteria.py
git commit -m "feat(soccer): add Criterion dataclass with evaluation"
```

### Task 2.2: Per-category templates

**Files:**
- Modify: `soccer/inspection_criteria.py`
- Test: `soccer/tests/test_inspection_criteria.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_criteria.py`:

```python
from soccer.inspection_criteria import template_for


def test_vision_template_has_no_weight_and_18cm_diameter():
    crits = {c.key: c for c in template_for("vision")}
    assert "weight_g" not in crits
    assert crits["diameter_cm"].limit == 18.0
    assert crits["ball_zone_cm"].limit == 1.5
    # Shared checks present
    assert "voltage_v" in crits and "top_marker" in crits


def test_infrared_template_has_weight_and_22cm_and_ir_check():
    crits = {c.key: c for c in template_for("infrared")}
    assert crits["weight_g"].limit == 1500.0
    assert crits["diameter_cm"].limit == 22.0
    assert "no_ir_emission" in crits


def test_unknown_category_raises():
    import pytest

    with pytest.raises(KeyError):
        template_for("entry")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_criteria.py -k template -v`
Expected: FAIL — `cannot import name 'template_for'`.

- [ ] **Step 3: Implement the templates**

Append to `soccer/inspection_criteria.py`:

```python
# Shared across both categories (rules 6.1.x safety, 3.5 marker, 3.4 handle,
# 6.2.3 kicker, 3.1 colours/lights).
_SHARED = (
    Criterion("voltage_v", "Voltage (max)", NUMBER, "V", limit=48.0),
    Criterion("top_marker", "Top marker present", BOOL),
    Criterion("handle", "Handle present", BOOL),
    Criterion("kicker_compliant", "Kicker compliant", BOOL),
    Criterion("colors_ok", "No interfering colours/lights", BOOL),
)

# Rule 6.2.1 dimensions differ by category.
TEMPLATES = {
    "vision": (
        Criterion("diameter_cm", "Diameter (max)", NUMBER, "cm", limit=18.0),
        Criterion("height_cm", "Height (max)", NUMBER, "cm", limit=18.0),
        Criterion("ball_zone_cm", "Ball-capturing zone (max)", NUMBER, "cm", limit=1.5),
        *_SHARED,
    ),
    "infrared": (
        Criterion("diameter_cm", "Diameter (max)", NUMBER, "cm", limit=22.0),
        Criterion("height_cm", "Height (max)", NUMBER, "cm", limit=22.0),
        Criterion("weight_g", "Weight (max)", NUMBER, "g", limit=1500.0),
        Criterion("ball_zone_cm", "Ball-capturing zone (max)", NUMBER, "cm", limit=1.5),
        Criterion("no_ir_emission", "No IR-emitting components", BOOL),
        *_SHARED,
    ),
}


def template_for(category: str) -> tuple[Criterion, ...]:
    """Ordered criteria for a category. Raises KeyError on unknown category."""
    return TEMPLATES[category]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_criteria.py -k template -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/inspection_criteria.py soccer/tests/test_inspection_criteria.py
git commit -F - <<'EOF'
feat(soccer): add Vision/Infrared inspection criteria templates

Encodes the rule 6.2.1 dimension limits and shared safety checks as
built-in templates keyed by league category. Vision has no weight limit and
18cm bounds; Infrared adds weight (1500g), 22cm bounds, and the IR-emission
ban (6.2.2).
EOF
```

---

## Phase 3 — Domain helpers

### Task 3.1: `ensure_robots`

**Files:**
- Modify: `soccer/inspection.py`
- Test: `soccer/tests/test_inspection_helpers.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_helpers.py`:

```python
import pytest

from core.tests.factories import TeamFactory
from soccer.inspection import ensure_robots
from soccer.models import Robot
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def test_ensure_robots_creates_count_from_profile():
    profile = LeagueInspectionProfileFactory(robots_per_team=2)
    team = TeamFactory(league=profile.league)
    robots = ensure_robots(team)
    assert [r.number for r in robots] == [1, 2]


def test_ensure_robots_is_idempotent():
    profile = LeagueInspectionProfileFactory(robots_per_team=2)
    team = TeamFactory(league=profile.league)
    ensure_robots(team)
    ensure_robots(team)
    assert Robot.objects.filter(team=team).count() == 2


def test_ensure_robots_no_profile_returns_empty():
    team = TeamFactory()  # league has no profile
    assert list(ensure_robots(team)) == []


def test_lowering_count_never_deletes():
    profile = LeagueInspectionProfileFactory(robots_per_team=3)
    team = TeamFactory(league=profile.league)
    ensure_robots(team)
    assert Robot.objects.filter(team=team).count() == 3
    profile.robots_per_team = 1
    profile.save()
    ensure_robots(team)  # must not delete robots 2 and 3
    assert Robot.objects.filter(team=team).count() == 3
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_helpers.py -k ensure_robots -v`
Expected: FAIL — `cannot import name 'ensure_robots'`.

- [ ] **Step 3: Implement `ensure_robots`**

Append to `soccer/inspection.py`:

```python
def ensure_robots(team):
    """Create Robot rows 1..robots_per_team for ``team``, idempotently.

    Returns the team's robots ordered by number. If the team's league has no
    inspection profile, creates nothing and returns an empty queryset.
    Never deletes — lowering robots_per_team leaves surplus robots in place.
    """
    from soccer.models import Robot

    profile = getattr(team.league, "inspection_profile", None)
    if profile is None:
        return Robot.objects.none()
    for number in range(1, profile.robots_per_team + 1):
        Robot.objects.get_or_create(team=team, number=number)
    return team.robots.order_by("number")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_helpers.py -k ensure_robots -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/inspection.py soccer/tests/test_inspection_helpers.py
git commit -m "feat(soccer): add ensure_robots helper (idempotent, never deletes)"
```

### Task 3.2: `tournament_today`

**Files:**
- Modify: `soccer/inspection.py`
- Test: `soccer/tests/test_inspection_helpers.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_helpers.py`:

```python
import datetime

from django.utils import timezone

from core.tests.factories import TournamentFactory
from soccer.inspection import tournament_today


def test_tournament_today_uses_tournament_tz():
    # Kiribati (UTC+14) vs Honolulu (UTC-10): pick a UTC instant where the
    # local date differs across the two zones, then assert per-zone date.
    fixed = datetime.datetime(2026, 6, 10, 23, 0, tzinfo=datetime.UTC)
    t_east = TournamentFactory(timezone="Pacific/Kiritimati")  # UTC+14 -> 11 Jun
    t_west = TournamentFactory(timezone="Pacific/Honolulu")    # UTC-10 -> 10 Jun

    class _Fixed:
        @staticmethod
        def now():
            return fixed

    # Patch timezone.now used inside the helper.
    import soccer.inspection as mod

    orig = mod.timezone.now
    mod.timezone.now = _Fixed.now
    try:
        assert tournament_today(t_east) == datetime.date(2026, 6, 11)
        assert tournament_today(t_west) == datetime.date(2026, 6, 10)
    finally:
        mod.timezone.now = orig


def test_tournament_today_invalid_tz_falls_back_to_utc():
    t = TournamentFactory(timezone="Not/AZone")
    # Should not raise; returns a date.
    assert isinstance(tournament_today(t), datetime.date)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_helpers.py -k tournament_today -v`
Expected: FAIL — `cannot import name 'tournament_today'`.

- [ ] **Step 3: Implement `tournament_today`**

Add imports at the top of `soccer/inspection.py` (below the existing `import re`):

```python
import zoneinfo

from django.utils import timezone
```

Then append:

```python
def tournament_today(tournament) -> "datetime.date":
    """Current date in the tournament's IANA timezone (UTC fallback)."""
    try:
        tz = zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError:
        tz = zoneinfo.ZoneInfo("UTC")
    return timezone.now().astimezone(tz).date()
```

Also add `import datetime` to the top of the file for the type hint to resolve at runtime is unnecessary (it's a string annotation), but add it anyway for clarity:

```python
import datetime  # noqa: F401  (used in annotations / callers)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_helpers.py -k tournament_today -v`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/inspection.py soccer/tests/test_inspection_helpers.py
git commit -m "feat(soccer): add tournament_today helper (tz-aware, UTC fallback)"
```

### Task 3.3: `suggest_result`

**Files:**
- Modify: `soccer/inspection.py`
- Test: `soccer/tests/test_inspection_helpers.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_helpers.py`:

```python
from soccer.inspection import suggest_result
from soccer.models import Inspection


def test_suggest_result_all_pass():
    assert suggest_result([True, True, True]) == Inspection.Result.PASS


def test_suggest_result_any_fail():
    assert suggest_result([True, False, True]) == Inspection.Result.FAIL


def test_suggest_result_unknown_values_ignored_for_pass():
    # None = not yet measured; treated as not-failing for the suggestion.
    assert suggest_result([True, None, True]) == Inspection.Result.PASS
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_helpers.py -k suggest_result -v`
Expected: FAIL — `cannot import name 'suggest_result'`.

- [ ] **Step 3: Implement `suggest_result`**

Append to `soccer/inspection.py`:

```python
def suggest_result(passed_values):
    """Suggest an overall Result from per-criterion pass flags.

    Any explicit False -> FAIL; otherwise PASS. None (unmeasured) does not
    fail the suggestion. The inspector may override to CONDITIONAL in the UI.
    """
    from soccer.models import Inspection

    if any(p is False for p in passed_values):
        return Inspection.Result.FAIL
    return Inspection.Result.PASS
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_helpers.py -k suggest_result -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/inspection.py soccer/tests/test_inspection_helpers.py
git commit -m "feat(soccer): add suggest_result helper"
```

### Task 3.4: `team_inspection_status`

**Files:**
- Modify: `soccer/inspection.py`
- Test: `soccer/tests/test_inspection_helpers.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_helpers.py`:

```python
from soccer.inspection import team_inspection_status
from soccer.models import Inspection
from soccer.tests.factories import InspectionFactory, RobotFactory


def test_status_missing_when_no_robots():
    team = TeamFactory()
    assert team_inspection_status(team, datetime.date(2026, 6, 10)) == "missing"


def test_status_missing_when_a_robot_has_no_record():
    team = TeamFactory()
    RobotFactory(team=team, number=1)
    RobotFactory(team=team, number=2)
    day = datetime.date(2026, 6, 10)
    InspectionFactory(robot=team.robots.get(number=1), inspection_date=day, result=Inspection.Result.PASS)
    assert team_inspection_status(team, day) == "missing"


def test_status_failed_when_any_robot_failed():
    team = TeamFactory()
    r1 = RobotFactory(team=team, number=1)
    r2 = RobotFactory(team=team, number=2)
    day = datetime.date(2026, 6, 10)
    InspectionFactory(robot=r1, inspection_date=day, result=Inspection.Result.PASS)
    InspectionFactory(robot=r2, inspection_date=day, result=Inspection.Result.FAIL)
    assert team_inspection_status(team, day) == "failed"


def test_status_ok_when_pass_or_conditional():
    team = TeamFactory()
    r1 = RobotFactory(team=team, number=1)
    r2 = RobotFactory(team=team, number=2)
    day = datetime.date(2026, 6, 10)
    InspectionFactory(robot=r1, inspection_date=day, result=Inspection.Result.PASS)
    InspectionFactory(robot=r2, inspection_date=day, result=Inspection.Result.CONDITIONAL)
    assert team_inspection_status(team, day) == "ok"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_helpers.py -k status -v`
Expected: FAIL — `cannot import name 'team_inspection_status'`.

- [ ] **Step 3: Implement `team_inspection_status`**

Append to `soccer/inspection.py`:

```python
def team_inspection_status(team, date) -> str:
    """Soft inspection status for all of a team's robots on ``date``.

    Returns:
      "missing" — team has no robots, or any robot lacks a record that day
      "failed"  — all robots have records but at least one is FAIL
      "ok"      — every robot has a PASS or CONDITIONAL record that day
    """
    from soccer.models import Inspection

    robots = list(team.robots.all())
    if not robots:
        return "missing"
    results = []
    for robot in robots:
        insp = robot.inspections.filter(inspection_date=date).first()
        if insp is None:
            return "missing"
        results.append(insp.result)
    if any(r == Inspection.Result.FAIL for r in results):
        return "failed"
    return "ok"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_helpers.py -k status -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Run the full helpers suite**

Run: `uv run pytest soccer/tests/test_inspection_helpers.py -v`
Expected: all PASS.

- [ ] **Step 6: Commit**

```bash
git add soccer/inspection.py soccer/tests/test_inspection_helpers.py
git commit -m "feat(soccer): add team_inspection_status helper"
```

---

## Phase 4 — Profile setup view (Host-only)

### Task 4.1: LeagueInspectionProfileForm

**Files:**
- Create: `soccer/inspection_forms.py`
- Test: `soccer/tests/test_inspection_forms.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_forms.py`:

```python
import pytest

from soccer.inspection_forms import LeagueInspectionProfileForm
from soccer.models import LeagueInspectionProfile

pytestmark = pytest.mark.django_db


def test_profile_form_valid():
    form = LeagueInspectionProfileForm(
        data={"category": LeagueInspectionProfile.Category.VISION, "robots_per_team": 2}
    )
    assert form.is_valid(), form.errors


def test_profile_form_rejects_zero_robots():
    form = LeagueInspectionProfileForm(
        data={"category": LeagueInspectionProfile.Category.VISION, "robots_per_team": 0}
    )
    assert not form.is_valid()
    assert "robots_per_team" in form.errors
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_forms.py -k profile -v`
Expected: FAIL — `No module named 'soccer.inspection_forms'`.

- [ ] **Step 3: Implement the form**

Create `soccer/inspection_forms.py`:

```python
"""Forms for the soccer inspection feature."""

from django import forms

from soccer.models import LeagueInspectionProfile, Module, RobotPhoto


class LeagueInspectionProfileForm(forms.ModelForm):
    class Meta:
        model = LeagueInspectionProfile
        fields = ["category", "robots_per_team"]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_forms.py -k profile -v`
Expected: PASS (2 tests). (`robots_per_team=0` is rejected by the model's `MinValueValidator(1)` surfaced through the ModelForm.)

- [ ] **Step 5: Commit**

```bash
git add soccer/inspection_forms.py soccer/tests/test_inspection_forms.py
git commit -m "feat(soccer): add LeagueInspectionProfileForm"
```

### Task 4.2: Profile view + URL (Host-only)

**Files:**
- Create: `soccer/inspection_views.py`
- Create: `soccer/templates/inspection/profile_form.html`
- Modify: `soccer/urls.py`
- Test: `soccer/tests/test_inspection_profile_view.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_profile_view.py`:

```python
import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import LeagueInspectionProfile

pytestmark = pytest.mark.django_db


def _host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    return user


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _url(league):
    return reverse(
        "soccer:inspection_profile",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def test_host_can_create_profile(client):
    league = LeagueFactory()
    client.force_login(_host(league.tournament))
    resp = client.post(
        _url(league),
        {"category": LeagueInspectionProfile.Category.VISION, "robots_per_team": 2},
    )
    assert resp.status_code in (302, 303)
    assert LeagueInspectionProfile.objects.filter(league=league).exists()


def test_editor_forbidden(client):
    league = LeagueFactory()
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league))
    assert resp.status_code == 403


def test_anonymous_redirected(client):
    league = LeagueFactory()
    resp = client.get(_url(league))
    assert resp.status_code in (301, 302)
    assert "/accounts/login" in resp["Location"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_profile_view.py -v`
Expected: FAIL — `NoReverseMatch` / module missing.

- [ ] **Step 3: Implement the view**

Create `soccer/inspection_views.py`:

```python
"""Views for the soccer robot inspection feature."""

from django.contrib import messages
from django.urls import reverse
from django.views.generic import FormView

from core.mixins import EditorRequiredMixin, HostRequiredMixin, _LeagueScopedMixin
from soccer.inspection_forms import LeagueInspectionProfileForm
from soccer.models import LeagueInspectionProfile


class LeagueInspectionProfileView(HostRequiredMixin, _LeagueScopedMixin, FormView):
    """Create or edit a league's inspection profile. Host-only (config)."""

    template_name = "inspection/profile_form.html"
    form_class = LeagueInspectionProfileForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["instance"] = LeagueInspectionProfile.objects.filter(
            league=self.get_league()
        ).first()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        return ctx

    def form_valid(self, form):
        profile = form.save(commit=False)
        profile.league = self.get_league()
        profile.save()
        messages.success(self.request, "Inspection profile saved.")
        return super().form_valid(form)

    def get_success_url(self):
        return reverse(
            "soccer:inspection_dashboard",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )
```

> Note: `self.tournament` is set by `_TournamentScopedMixin.get_tournament()`. The `_LeagueScopedMixin` resolves the league from the `abbrev` kwarg. `HostRequiredMixin` runs the visibility→auth→authz checks before dispatch.

- [ ] **Step 4: Create the template**

Create `soccer/templates/inspection/profile_form.html`:

```html
{% extends "base.html" %}
{% block content %}
<h1>Inspection profile — {{ league.name }}</h1>
<form method="post">
  {% csrf_token %}
  {{ form.as_p }}
  <button type="submit">Save</button>
</form>
{% endblock %}
```

> If the project's base template is not `base.html`, match whatever existing soccer templates extend (check `soccer/templates/` — e.g. `stage_entry/list.html`). Use the same `{% extends %}` target and `{% block %}` name.

- [ ] **Step 5: Wire the URL**

In `soccer/urls.py`, add `inspection_views` to the imports and append a pattern. Change the import line:

```python
from soccer import (
    advance_views,
    inspection_views,
    progress_views,
    standings_views,
    views,
)
```

Add to `urlpatterns`:

```python
    path(
        "leagues/<str:abbrev>/inspection/profile/",
        inspection_views.LeagueInspectionProfileView.as_view(),
        name="inspection_profile",
    ),
```

- [ ] **Step 6: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_profile_view.py -v`
Expected: PASS (3 tests).

- [ ] **Step 7: Commit**

```bash
git add soccer/inspection_views.py soccer/templates/inspection/profile_form.html soccer/urls.py soccer/tests/test_inspection_profile_view.py
git commit -F - <<'EOF'
feat(soccer): add Host-only league inspection profile view

Hosts set a league's inspection category (Vision/Infrared) and
robots-per-team. This is the gate that makes a league inspectable.

- HostRequiredMixin + _LeagueScopedMixin FormView, create-or-edit
- Wire soccer:inspection_profile URL and template
- Tests cover host create, editor 403, anonymous redirect
EOF
```

---

## Phase 5 — Inspection dashboard + recording

### Task 5.1: League inspection dashboard

**Files:**
- Modify: `soccer/inspection_views.py`
- Create: `soccer/templates/inspection/dashboard.html`
- Modify: `soccer/urls.py`
- Test: `soccer/tests/test_inspection_dashboard.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_dashboard.py`:

```python
import pytest
from django.urls import reverse

from core.tests.factories import (
    TeamFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _url(league):
    return reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def test_dashboard_lists_teams_and_creates_robots(client):
    profile = LeagueInspectionProfileFactory(robots_per_team=2)
    league = profile.league
    team = TeamFactory(league=league)
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league))
    assert resp.status_code == 200
    assert team.name.encode() in resp.content
    # Visiting the dashboard ensures robots exist for the team.
    assert team.robots.count() == 2


def test_dashboard_anonymous_redirected(client):
    profile = LeagueInspectionProfileFactory()
    resp = client.get(_url(profile.league))
    assert resp.status_code in (301, 302)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_dashboard.py -v`
Expected: FAIL — `NoReverseMatch`.

- [ ] **Step 3: Implement the dashboard view**

Append to `soccer/inspection_views.py` (add the needed imports at the top):

```python
from django.views.generic import TemplateView

from soccer.inspection import ensure_robots, team_inspection_status, tournament_today
```

Then:

```python
class LeagueInspectionDashboardView(EditorRequiredMixin, _LeagueScopedMixin, TemplateView):
    """Teams in a league with each team's robots and today's status."""

    template_name = "inspection/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        league = self.get_league()
        today = tournament_today(self.tournament)

        rows = []
        for team in league.teams.order_by("name"):
            robots = list(ensure_robots(team))
            rows.append(
                {
                    "team": team,
                    "robots": robots,
                    "status": team_inspection_status(team, today),
                }
            )

        ctx["tournament"] = self.tournament
        ctx["league"] = league
        ctx["today"] = today
        ctx["rows"] = rows
        ctx["has_profile"] = hasattr(league, "inspection_profile")
        return ctx
```

> `league.teams` is the reverse accessor of `core.Team.league` (related_name defaults to `teams` per the Team model; if the related_name differs, check `core/models.py` Team.league and use the correct accessor).

- [ ] **Step 4: Create the template**

Create `soccer/templates/inspection/dashboard.html`:

```html
{% extends "base.html" %}
{% block content %}
<h1>Inspection — {{ league.name }} ({{ today }})</h1>
{% if not has_profile %}
  <p>No inspection profile configured for this league.</p>
{% endif %}
<table>
  <thead><tr><th>Team</th><th>Status</th><th>Robots</th></tr></thead>
  <tbody>
  {% for row in rows %}
    <tr>
      <td>{{ row.team.name }}</td>
      <td>{{ row.status }}</td>
      <td>
        {% for robot in row.robots %}
          <a href="{% url 'soccer:robot_inspection' slug=tournament.slug abbrev=league.abbrev team_pk=row.team.pk number=robot.number %}">Robot {{ robot.number }}</a>
        {% endfor %}
      </td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% endblock %}
```

> The `robot_inspection` URL is added in Task 5.2. Until then this template's `{% url %}` will fail to reverse — the dashboard test only checks team listing and robot creation, but if it renders the `{% url %}` it needs the route. **Implement Task 5.2's URL first, or** temporarily render robot numbers as plain text and replace with the link in 5.2. To keep tasks independently green, add the `robot_inspection` URL pattern in this task's Step 5 as well (the view comes in 5.2).

- [ ] **Step 5: Wire URLs**

In `soccer/urls.py`, append:

```python
    path(
        "leagues/<str:abbrev>/inspection/",
        inspection_views.LeagueInspectionDashboardView.as_view(),
        name="inspection_dashboard",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/",
        inspection_views.RobotInspectionView.as_view(),
        name="robot_inspection",
    ),
```

> `RobotInspectionView` is implemented in Task 5.2. To keep this task runnable in isolation, implement 5.2 immediately after, or stub the class. **Recommended:** treat 5.1 + 5.2 as a paired commit if executing inline; under subagent-driven development, the orchestrator should run them back-to-back.

- [ ] **Step 6: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_dashboard.py -v`
Expected: PASS once Task 5.2 provides `RobotInspectionView`. If running 5.1 alone, temporarily comment the `robot_inspection` path and render robot numbers as text; restore in 5.2.

- [ ] **Step 7: Commit**

```bash
git add soccer/inspection_views.py soccer/templates/inspection/dashboard.html soccer/urls.py soccer/tests/test_inspection_dashboard.py
git commit -m "feat(soccer): add league inspection dashboard (auto-creates robots)"
```

### Task 5.2: Robot inspection recording form

**Files:**
- Modify: `soccer/inspection_forms.py`
- Test: `soccer/tests/test_inspection_record_form.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_record_form.py`:

```python
import pytest

from soccer.inspection_forms import build_inspection_form_class

pytestmark = pytest.mark.django_db


def test_form_has_a_field_per_criterion_for_infrared():
    FormClass = build_inspection_form_class("infrared")
    form = FormClass()
    # Numeric + bool criterion fields are present, plus result + notes.
    assert "crit_diameter_cm" in form.fields
    assert "crit_weight_g" in form.fields
    assert "crit_no_ir_emission" in form.fields
    assert "crit_top_marker" in form.fields
    assert "result" in form.fields
    assert "notes" in form.fields


def test_vision_form_has_no_weight_field():
    FormClass = build_inspection_form_class("vision")
    form = FormClass()
    assert "crit_weight_g" not in form.fields
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_record_form.py -v`
Expected: FAIL — `cannot import name 'build_inspection_form_class'`.

- [ ] **Step 3: Implement the dynamic form builder**

Append to `soccer/inspection_forms.py` (add imports at top):

```python
from soccer.inspection_criteria import BOOL, NUMBER, template_for
from soccer.models import Inspection


def build_inspection_form_class(category: str):
    """Build a Form class with one field per criterion for ``category``.

    Numeric criteria -> optional DecimalField named ``crit_<key>``.
    Bool criteria    -> optional NullBooleanField named ``crit_<key>``.
    Plus an overall ``result`` ChoiceField and a ``notes`` field.
    """
    fields = {}
    for crit in template_for(category):
        name = f"crit_{crit.key}"
        if crit.kind == NUMBER:
            label = f"{crit.label} ({crit.unit})" if crit.unit else crit.label
            fields[name] = forms.DecimalField(
                label=label, required=False, max_digits=7, decimal_places=2
            )
        elif crit.kind == BOOL:
            fields[name] = forms.NullBooleanField(label=crit.label, required=False)

    fields["result"] = forms.ChoiceField(choices=Inspection.Result.choices)
    fields["notes"] = forms.CharField(required=False, widget=forms.Textarea)

    return type("InspectionRecordForm", (forms.Form,), fields)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_record_form.py -v`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add soccer/inspection_forms.py soccer/tests/test_inspection_record_form.py
git commit -m "feat(soccer): add dynamic per-category inspection record form"
```

### Task 5.3: Robot inspection view (record + persist measurements)

**Files:**
- Modify: `soccer/inspection_views.py`
- Create: `soccer/templates/inspection/robot.html`
- Test: `soccer/tests/test_inspection_record_view.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_record_view.py`:

```python
import pytest
from django.urls import reverse

from core.tests.factories import (
    TeamFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Inspection, InspectionMeasurement
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _setup():
    profile = LeagueInspectionProfileFactory(category="infrared", robots_per_team=1)
    team = TeamFactory(league=profile.league)
    return profile.league, team


def _url(league, team, number=1):
    return reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": number,
        },
    )


def test_get_renders_form(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league, team))
    assert resp.status_code == 200
    assert b"crit_diameter_cm" in resp.content


def test_post_creates_inspection_and_measurements(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.post(
        _url(league, team),
        {
            "crit_diameter_cm": "21.5",
            "crit_height_cm": "20.0",
            "crit_weight_g": "1490",
            "crit_ball_zone_cm": "1.4",
            "crit_no_ir_emission": "true",
            "crit_voltage_v": "12",
            "crit_top_marker": "true",
            "crit_handle": "true",
            "crit_kicker_compliant": "true",
            "crit_colors_ok": "true",
            "result": Inspection.Result.PASS,
            "notes": "",
        },
    )
    assert resp.status_code in (302, 303)
    robot = team.robots.get(number=1)
    insp = Inspection.objects.get(robot=robot)
    assert insp.result == Inspection.Result.PASS
    assert insp.inspected_by is not None
    diameter = InspectionMeasurement.objects.get(inspection=insp, criterion_key="diameter_cm")
    assert float(diameter.value_number) == 21.5
    assert diameter.passed is True  # 21.5 <= 22.0


def test_post_records_failing_measurement(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(
        _url(league, team),
        {
            "crit_diameter_cm": "23.0",  # over the 22cm limit
            "crit_no_ir_emission": "true",
            "result": Inspection.Result.FAIL,
        },
    )
    robot = team.robots.get(number=1)
    insp = Inspection.objects.get(robot=robot)
    diameter = InspectionMeasurement.objects.get(inspection=insp, criterion_key="diameter_cm")
    assert diameter.passed is False


def test_reinspection_edits_same_record(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    url = _url(league, team)
    client.post(url, {"crit_diameter_cm": "21", "result": Inspection.Result.PASS})
    client.post(url, {"crit_diameter_cm": "20", "result": Inspection.Result.CONDITIONAL})
    robot = team.robots.get(number=1)
    assert Inspection.objects.filter(robot=robot).count() == 1
    insp = Inspection.objects.get(robot=robot)
    assert insp.result == Inspection.Result.CONDITIONAL
    diameter = InspectionMeasurement.objects.get(inspection=insp, criterion_key="diameter_cm")
    assert float(diameter.value_number) == 20


def test_editor_cannot_inspect_in_other_tournament(client):
    league, team = _setup()
    other_team = TeamFactory()  # different tournament
    client.force_login(_editor(league.tournament))
    resp = client.get(_url(league, other_team))
    assert resp.status_code == 404
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_record_view.py -v`
Expected: FAIL — `RobotInspectionView` not defined.

- [ ] **Step 3: Implement the view**

Append to `soccer/inspection_views.py` (add imports at top):

```python
from django.http import Http404
from django.shortcuts import get_object_or_404, render

from soccer.inspection import suggest_result  # noqa: F401 (available for future use)
from soccer.inspection_criteria import BOOL, NUMBER, template_for
from soccer.inspection_forms import build_inspection_form_class
from soccer.models import Inspection, InspectionMeasurement, Robot
```

Then:

```python
class RobotInspectionView(EditorRequiredMixin, _LeagueScopedMixin, TemplateView):
    """Record today's inspection for one robot. Host+Editor."""

    template_name = "inspection/robot.html"

    def _get_profile(self):
        league = self.get_league()
        profile = getattr(league, "inspection_profile", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return profile

    def _get_robot(self):
        # Scope the team to this league/tournament to prevent cross-tournament access.
        from core.models import Team

        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.get_league())
        robot, _ = Robot.objects.get_or_create(team=team, number=self.kwargs["number"])
        return robot

    def get(self, request, *args, **kwargs):
        profile = self._get_profile()
        robot = self._get_robot()
        form_class = build_inspection_form_class(profile.category)
        form = form_class(initial=self._initial_from_existing(robot))
        return self._render(request, profile, robot, form)

    def post(self, request, *args, **kwargs):
        from soccer.inspection import tournament_today

        profile = self._get_profile()
        robot = self._get_robot()
        form_class = build_inspection_form_class(profile.category)
        form = form_class(request.POST)
        if not form.is_valid():
            return self._render(request, profile, robot, form)

        today = tournament_today(self.tournament)
        inspection, _ = Inspection.objects.update_or_create(
            robot=robot,
            inspection_date=today,
            defaults={
                "result": form.cleaned_data["result"],
                "notes": form.cleaned_data.get("notes", ""),
                "inspected_by": request.user,
            },
        )
        self._save_measurements(inspection, profile, form)
        messages.success(request, f"Inspection saved for robot {robot.number}.")
        from django.shortcuts import redirect

        return redirect(
            "soccer:inspection_dashboard",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )

    def _save_measurements(self, inspection, profile, form):
        for crit in template_for(profile.category):
            raw = form.cleaned_data.get(f"crit_{crit.key}")
            value_number = raw if crit.kind == NUMBER else None
            value_bool = raw if crit.kind == BOOL else None
            passed = crit.evaluate(value_number=value_number, value_bool=value_bool)
            InspectionMeasurement.objects.update_or_create(
                inspection=inspection,
                criterion_key=crit.key,
                defaults={
                    "value_number": value_number,
                    "value_bool": value_bool,
                    "passed": passed,
                },
            )

    def _initial_from_existing(self, robot):
        from soccer.inspection import tournament_today

        today = tournament_today(self.tournament)
        inspection = robot.inspections.filter(inspection_date=today).first()
        if inspection is None:
            return {}
        initial = {"result": inspection.result, "notes": inspection.notes}
        for m in inspection.measurements.all():
            if m.value_number is not None:
                initial[f"crit_{m.criterion_key}"] = m.value_number
            elif m.value_bool is not None:
                initial[f"crit_{m.criterion_key}"] = m.value_bool
        return initial

    def _render(self, request, profile, robot, form):
        from soccer.inspection import tournament_today

        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": self.get_league(),
                "robot": robot,
                "team": robot.team,
                "form": form,
                "today": tournament_today(self.tournament),
                "photos": robot.photos.all(),
            },
        )
```

> `tournament_today` is imported inside the method to avoid any import-time cycle between views and `soccer.inspection`; a module-top import is equally fine if no cycle exists.

- [ ] **Step 4: Create the template**

Create `soccer/templates/inspection/robot.html`:

```html
{% extends "base.html" %}
{% block content %}
<h1>{{ team.name }} — Robot {{ robot.number }} ({{ today }})</h1>
<form method="post">
  {% csrf_token %}
  {{ form.as_p }}
  <button type="submit">Save inspection</button>
</form>

<h2>Photos</h2>
<form method="post" enctype="multipart/form-data"
      action="{% url 'soccer:robot_photo_upload' slug=tournament.slug abbrev=league.abbrev team_pk=team.pk number=robot.number %}">
  {% csrf_token %}
  <input type="file" name="image" accept="image/*" capture="environment">
  <input type="text" name="caption" placeholder="Caption (optional)">
  <button type="submit">Upload photo</button>
</form>
<ul>
  {% for photo in photos %}
    <li>
      <img src="{{ photo.image.url }}" alt="" width="160">
      {{ photo.caption }}
      <a href="{% url 'soccer:robot_photo_delete' slug=tournament.slug abbrev=league.abbrev team_pk=team.pk number=robot.number photo_pk=photo.pk %}">delete</a>
    </li>
  {% endfor %}
</ul>
{% endblock %}
```

> The photo upload/delete URLs are added in Phase 6. To keep this task green in isolation, the record-view tests do not exercise the photo form; but the template references those `{% url %}` names, which must resolve at render time. **Add the Phase 6 photo URL patterns (Task 6.2 Step 5) before running the record-view GET test, or** temporarily remove the Photos block and restore it in Phase 6. Under subagent-driven execution, the orchestrator should sequence Phase 6 URL wiring immediately, or split the template so the form renders without the photo URLs first.

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_record_view.py -v`
Expected: PASS (6 tests), assuming photo URLs exist (see note). If isolating, strip the Photos block first.

- [ ] **Step 6: Commit**

```bash
git add soccer/inspection_views.py soccer/templates/inspection/robot.html soccer/tests/test_inspection_record_view.py
git commit -F - <<'EOF'
feat(soccer): record per-robot daily inspections

Editors record today's inspection for a robot: a dynamic per-category form
captures each criterion, the view persists an Inspection (one per robot per
day, edited in place) plus per-criterion InspectionMeasurement rows with
computed pass/fail.

- RobotInspectionView (EditorRequiredMixin) GET renders, POST upserts
- update_or_create enforces re-inspection-edits-in-place
- Cross-tournament team access returns 404
EOF
```

---

## Phase 6 — Photos

### Task 6.1: RobotPhotoForm

**Files:**
- Modify: `soccer/inspection_forms.py`
- Test: `soccer/tests/test_inspection_forms.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_forms.py`:

```python
from soccer.inspection_forms import RobotPhotoForm


def test_photo_form_requires_image():
    form = RobotPhotoForm(data={"caption": "front"}, files={})
    assert not form.is_valid()
    assert "image" in form.errors
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_forms.py -k photo -v`
Expected: FAIL — `cannot import name 'RobotPhotoForm'`.

- [ ] **Step 3: Implement the form**

Append to `soccer/inspection_forms.py`:

```python
class RobotPhotoForm(forms.ModelForm):
    class Meta:
        model = RobotPhoto
        fields = ["image", "caption"]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_forms.py -k photo -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/inspection_forms.py soccer/tests/test_inspection_forms.py
git commit -m "feat(soccer): add RobotPhotoForm"
```

### Task 6.2: Photo upload + delete views

**Files:**
- Modify: `soccer/inspection_views.py`
- Modify: `soccer/urls.py`
- Test: `soccer/tests/test_inspection_photos.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_photos.py`:

```python
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.tests.factories import (
    TeamFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import RobotPhoto
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _png_upload():
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, format="PNG")
    buf.seek(0)
    return SimpleUploadedFile("robot.png", buf.read(), content_type="image/png")


def _setup():
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    team = TeamFactory(league=profile.league)
    return profile.league, team


def _upload_url(league, team, number=1):
    return reverse(
        "soccer:robot_photo_upload",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": number,
        },
    )


def test_editor_can_upload_photo(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    resp = client.post(_upload_url(league, team), {"image": _png_upload(), "caption": "front"})
    assert resp.status_code in (302, 303)
    robot = team.robots.get(number=1)
    assert RobotPhoto.objects.filter(robot=robot).count() == 1


def test_editor_can_delete_photo(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    league, team = _setup()
    client.force_login(_editor(league.tournament))
    client.post(_upload_url(league, team), {"image": _png_upload()})
    robot = team.robots.get(number=1)
    photo = RobotPhoto.objects.get(robot=robot)
    del_url = reverse(
        "soccer:robot_photo_delete",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": team.pk,
            "number": 1,
            "photo_pk": photo.pk,
        },
    )
    resp = client.post(del_url)
    assert resp.status_code in (302, 303)
    assert not RobotPhoto.objects.filter(pk=photo.pk).exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_photos.py -v`
Expected: FAIL — `NoReverseMatch`.

- [ ] **Step 3: Implement the views**

Append to `soccer/inspection_views.py` (reuse the existing imports; add `View` and `RobotPhoto`):

```python
from django.views.generic import View

from soccer.inspection_forms import RobotPhotoForm
from soccer.models import RobotPhoto


class _RobotScopedMixin(EditorRequiredMixin, _LeagueScopedMixin):
    """Resolve a robot scoped to the league/tournament; reject cross-scope."""

    def get_robot(self):
        from core.models import Team

        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.get_league())
        return get_object_or_404(Robot, team=team, number=self.kwargs["number"])

    def _redirect_to_robot(self):
        from django.shortcuts import redirect

        return redirect(
            "soccer:robot_inspection",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            team_pk=self.kwargs["team_pk"],
            number=self.kwargs["number"],
        )


class RobotPhotoUploadView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        robot = self.get_robot()
        form = RobotPhotoForm(request.POST, request.FILES)
        if form.is_valid():
            from soccer.inspection import tournament_today

            photo = form.save(commit=False)
            photo.robot = robot
            photo.uploaded_by = request.user
            photo.inspection = robot.inspections.filter(
                inspection_date=tournament_today(self.tournament)
            ).first()
            photo.save()
            messages.success(request, "Photo uploaded.")
        else:
            messages.error(request, "Could not upload photo (an image is required).")
        return self._redirect_to_robot()


class RobotPhotoDeleteView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        robot = self.get_robot()
        photo = get_object_or_404(RobotPhoto, pk=self.kwargs["photo_pk"], robot=robot)
        photo.delete()
        messages.success(request, "Photo deleted.")
        return self._redirect_to_robot()
```

- [ ] **Step 4: Wire URLs**

In `soccer/urls.py`, append:

```python
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/photos/",
        inspection_views.RobotPhotoUploadView.as_view(),
        name="robot_photo_upload",
    ),
    path(
        "leagues/<str:abbrev>/inspection/teams/<int:team_pk>/robots/<int:number>/photos/<int:photo_pk>/delete/",
        inspection_views.RobotPhotoDeleteView.as_view(),
        name="robot_photo_delete",
    ),
```

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_photos.py -v`
Expected: PASS (2 tests).

- [ ] **Step 6: Commit**

```bash
git add soccer/inspection_views.py soccer/urls.py soccer/tests/test_inspection_photos.py
git commit -F - <<'EOF'
feat(soccer): add robot photo upload and delete

Inspectors can capture a gallery of photos per robot (mobile camera via the
template's capture input). Photos are optional and auto-tagged to today's
inspection when one exists.

- RobotPhotoUploadView / RobotPhotoDeleteView (EditorRequiredMixin)
- _RobotScopedMixin enforces league/tournament scoping
- Tests upload and delete a real PNG into a tmp MEDIA_ROOT
EOF
```

---

## Phase 7 — Module registry

### Task 7.1: ModuleForm

**Files:**
- Modify: `soccer/inspection_forms.py`
- Test: `soccer/tests/test_inspection_forms.py`

- [ ] **Step 1: Write the failing test**

Append to `soccer/tests/test_inspection_forms.py`:

```python
from soccer.inspection_forms import ModuleForm


def test_module_form_accepts_unseparated_mac():
    form = ModuleForm(data={"mac_address": "a1b2c3d4e5f6", "label": "", "module_type": "comm"})
    # Normalisation happens on model save; the form-level field allows up to
    # 17 chars and the model validator runs on save. The raw 12-char input is
    # accepted by the form (no separators), then normalised on save.
    assert form.is_valid(), form.errors
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_forms.py -k module_form -v`
Expected: FAIL — `cannot import name 'ModuleForm'`.

- [ ] **Step 3: Implement the form**

Append to `soccer/inspection_forms.py`:

```python
class ModuleForm(forms.ModelForm):
    class Meta:
        model = Module
        fields = ["mac_address", "label", "module_type", "robot"]

    def clean_mac_address(self):
        from soccer.inspection import normalize_mac

        return normalize_mac(self.cleaned_data["mac_address"])
```

> `clean_mac_address` normalises before the ModelForm's uniqueness/validator checks so duplicate-MAC detection works regardless of input format. The model's `save()` normalises again (idempotent) for non-form writes.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_forms.py -k module_form -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/inspection_forms.py soccer/tests/test_inspection_forms.py
git commit -m "feat(soccer): add ModuleForm with MAC normalization"
```

### Task 7.2: Module registry views (list/create/assign/delete)

**Files:**
- Modify: `soccer/inspection_views.py`
- Create: `soccer/templates/inspection/modules.html`
- Modify: `soccer/urls.py`
- Test: `soccer/tests/test_inspection_modules.py`

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_modules.py`:

```python
import pytest
from django.urls import reverse

from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Module
from soccer.tests.factories import LeagueInspectionProfileFactory, RobotFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _url(tournament):
    return reverse("soccer:inspection_modules", kwargs={"slug": tournament.slug})


def test_editor_creates_and_assigns_module(client):
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    tournament = profile.league.tournament
    team = TeamFactory(league=profile.league)
    robot = RobotFactory(team=team, number=1)
    client.force_login(_editor(tournament))
    resp = client.post(
        _url(tournament),
        {"mac_address": "a1b2c3d4e5f6", "label": "comm-1", "module_type": "comm", "robot": robot.pk},
    )
    assert resp.status_code in (302, 303)
    module = Module.objects.get(tournament=tournament)
    assert module.mac_address == "A1:B2:C3:D4:E5:F6"
    assert module.robot == robot


def test_duplicate_mac_rejected_same_tournament(client):
    tournament = TournamentFactory()
    Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(tournament))
    resp = client.post(
        _url(tournament),
        {"mac_address": "a1-b2-c3-d4-e5-f6", "label": "", "module_type": "comm"},
    )
    # Re-render with an error, no new row.
    assert Module.objects.filter(tournament=tournament).count() == 1


def test_anonymous_redirected(client):
    tournament = TournamentFactory()
    resp = client.get(_url(tournament))
    assert resp.status_code in (301, 302)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_modules.py -v`
Expected: FAIL — `NoReverseMatch`.

- [ ] **Step 3: Implement the views**

Append to `soccer/inspection_views.py` (add `_TournamentScopedMixin`, `ModuleForm`, `Module` to imports):

```python
from core.mixins import _TournamentScopedMixin
from soccer.inspection_forms import ModuleForm
from soccer.models import Module


class ModuleRegistryView(EditorRequiredMixin, _TournamentScopedMixin, View):
    """List + create modules for a tournament; assign to robots."""

    template_name = "inspection/modules.html"

    def _scoped_robots(self):
        # Robots whose team belongs to a league in this tournament.
        return Robot.objects.filter(team__league__tournament=self.tournament).select_related(
            "team"
        )

    def _form(self, data=None):
        form = ModuleForm(data=data)
        form.fields["robot"].queryset = self._scoped_robots()
        return form

    def _render(self, request, form):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "form": form,
                "modules": Module.objects.filter(tournament=self.tournament).select_related(
                    "robot", "robot__team"
                ),
            },
        )

    def get(self, request, *args, **kwargs):
        return self._render(request, self._form())

    def post(self, request, *args, **kwargs):
        from django.db import IntegrityError, transaction
        from django.shortcuts import redirect

        form = self._form(data=request.POST)
        if not form.is_valid():
            return self._render(request, form)

        module = form.save(commit=False)
        module.tournament = self.tournament
        try:
            with transaction.atomic():
                module.save()
        except IntegrityError:
            # Catches the Upper("mac_address") functional unique constraint,
            # which full_clean cannot see.
            form.add_error("mac_address", "This MAC is already registered for this tournament.")
            return self._render(request, form)
        messages.success(request, "Module saved.")
        return redirect("soccer:inspection_modules", slug=self.tournament.slug)


class ModuleDeleteView(EditorRequiredMixin, _TournamentScopedMixin, View):
    def post(self, request, *args, **kwargs):
        module = get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament)
        module.delete()
        messages.success(request, "Module deleted.")
        from django.shortcuts import redirect

        return redirect("soccer:inspection_modules", slug=self.tournament.slug)
```

- [ ] **Step 4: Create the template**

Create `soccer/templates/inspection/modules.html`:

```html
{% extends "base.html" %}
{% block content %}
<h1>Modules — {{ tournament.name }}</h1>
<form method="post">
  {% csrf_token %}
  {{ form.as_p }}
  <button type="submit">Add / save module</button>
</form>
<table>
  <thead><tr><th>MAC</th><th>Type</th><th>Robot</th><th></th></tr></thead>
  <tbody>
  {% for module in modules %}
    <tr>
      <td>{{ module.mac_address }}</td>
      <td>{{ module.module_type }}</td>
      <td>{% if module.robot %}{{ module.robot.team.name }} #{{ module.robot.number }}{% else %}—{% endif %}</td>
      <td>
        <form method="post" action="{% url 'soccer:inspection_module_delete' slug=tournament.slug pk=module.pk %}">
          {% csrf_token %}<button type="submit">delete</button>
        </form>
      </td>
    </tr>
  {% endfor %}
  </tbody>
</table>
{% endblock %}
```

- [ ] **Step 5: Wire URLs**

In `soccer/urls.py`, append:

```python
    path(
        "inspection/modules/",
        inspection_views.ModuleRegistryView.as_view(),
        name="inspection_modules",
    ),
    path(
        "inspection/modules/<int:pk>/delete/",
        inspection_views.ModuleDeleteView.as_view(),
        name="inspection_module_delete",
    ),
```

- [ ] **Step 6: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_modules.py -v`
Expected: PASS (3 tests).

- [ ] **Step 7: Commit**

```bash
git add soccer/inspection_views.py soccer/templates/inspection/modules.html soccer/urls.py soccer/tests/test_inspection_modules.py
git commit -F - <<'EOF'
feat(soccer): add tournament module (MAC) registry

Editors register communication modules by MAC and assign each to a robot.
MACs are normalised and unique per tournament; duplicate entry re-renders
with an error. Robot choices are scoped to the tournament.

- ModuleRegistryView (list+create+assign) and ModuleDeleteView
- IntegrityError on the functional unique constraint surfaces as a form error
- Tournament-scoped via _TournamentScopedMixin
EOF
```

---

## Phase 8 — Match-flag wiring

### Task 8.1: Surface inspection status on the results-entry grid

**Files:**
- Modify: `soccer/views.py` (the results-entry view's `get_context_data`, around the per-match row build, lines ~580-637)
- Test: `soccer/tests/test_inspection_match_flag.py`

> This task wires the soft warning into the existing soccer results/schedule UI. The exact view is `MatchResultsEntryView` in `soccer/views.py`. Confirm the row-building loop and attach a status to each row. If a different view renders the schedule grid the team primarily uses, mirror the same attachment there.

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_inspection_match_flag.py`:

```python
import datetime

import pytest

from soccer.inspection import team_inspection_status
from soccer.models import Inspection
from soccer.tests.factories import InspectionFactory, RobotFactory
from core.tests.factories import TeamFactory

pytestmark = pytest.mark.django_db


def test_flag_helper_used_for_match_date():
    """A match's two teams resolve to inspection statuses for the match day."""
    day = datetime.date(2026, 6, 10)
    home = TeamFactory()
    away = TeamFactory()
    r_home = RobotFactory(team=home, number=1)
    InspectionFactory(robot=r_home, inspection_date=day, result=Inspection.Result.PASS)
    # away has a robot but no inspection -> missing
    RobotFactory(team=away, number=1)

    assert team_inspection_status(home, day) == "ok"
    assert team_inspection_status(away, day) == "missing"
```

> This test pins the helper contract the view relies on. The view-level wiring is asserted by a render test below.

- [ ] **Step 2: Run test to verify it passes (helper already exists)**

Run: `uv run pytest soccer/tests/test_inspection_match_flag.py -v`
Expected: PASS — confirms the contract before wiring the view.

- [ ] **Step 3: Write the failing view-render test**

Append to `soccer/tests/test_inspection_match_flag.py`:

```python
from django.urls import reverse

from core.tests.factories import TournamentMembershipFactory, UserFactory
from soccer.tests.factories import MatchFactory


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def test_results_entry_marks_uninspected_team(client):
    match = MatchFactory()
    tournament = match.stage.league.tournament
    # Give the match a scheduled date so it has a match-day.
    import zoneinfo

    from django.utils import timezone

    tz = zoneinfo.ZoneInfo(tournament.timezone)
    match.scheduled_start = timezone.make_aware(
        datetime.datetime(2026, 6, 10, 9, 0), tz
    )
    match.save(update_fields=["scheduled_start"])

    client.force_login(_editor(tournament))
    url = reverse("soccer:results_entry", kwargs={"slug": tournament.slug})
    resp = client.get(url + "?date=2026-06-10")
    assert resp.status_code == 200
    # The page exposes an inspection status per row; uninspected -> "missing".
    assert b"inspection-missing" in resp.content
```

> Adjust the asserted marker (`inspection-missing`) to match the CSS class / data attribute you add in the template. If the results-entry template path differs, render whichever template lists the day's matches.

- [ ] **Step 4: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_match_flag.py -k results_entry -v`
Expected: FAIL — the marker is not in the response.

- [ ] **Step 5: Wire the status into the row build**

In `soccer/views.py`, inside `MatchResultsEntryView.get_context_data` where each match row is assembled (near `m.time_label = ...`), add the home/away inspection statuses for the match's local date. Use the already-resolved `tz` and `effective_date` (or compute the match's own date):

```python
from soccer.inspection import team_inspection_status

# ... inside the per-match loop, after computing the match's local date:
match_date = m.scheduled_start.astimezone(tz).date() if m.scheduled_start else None
if match_date is not None:
    m.home_inspection = team_inspection_status(m.home_team, match_date)
    m.away_inspection = team_inspection_status(m.away_team, match_date)
else:
    m.home_inspection = None
    m.away_inspection = None
```

Then in the results-entry template, render a marker when status is not `ok`, e.g.:

```html
{% if match.home_inspection and match.home_inspection != "ok" %}
  <span class="inspection-{{ match.home_inspection }}" title="Home robots not cleared">⚠</span>
{% endif %}
{% if match.away_inspection and match.away_inspection != "ok" %}
  <span class="inspection-{{ match.away_inspection }}" title="Away robots not cleared">⚠</span>
{% endif %}
```

> Find the results-entry template (rendered by `MatchResultsEntryView`; grep its `template_name`) and place these spans in each match row. Match the existing markup/cell structure.

- [ ] **Step 6: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_match_flag.py -v`
Expected: PASS (3 tests).

- [ ] **Step 7: Run the entire test suite**

Run: `uv run pytest -q`
Expected: all tests PASS (existing + new). Investigate any regression before committing.

- [ ] **Step 8: Commit**

```bash
git add soccer/views.py soccer/templates/ soccer/tests/test_inspection_match_flag.py
git commit -F - <<'EOF'
feat(soccer): flag uninspected robots on the results-entry grid

Surfaces a soft warning (no hard block) on each match row when a team's
robots lack a passing inspection for the match's local date. PASS and
CONDITIONAL count as cleared; FAIL or missing records flag the row.

- Attach home/away inspection status per match row via team_inspection_status
- Render a warning marker in the results-entry template
- Tests pin the helper contract and the rendered marker
EOF
```

---

## Phase 9 — Navigation & docs (wiring it together)

### Task 9.1: Link inspection from the league sidebar/nav

**Files:**
- Modify: the soccer/core league navigation template (grep for where `league_standings` / `results_entry` links are rendered — likely a sidebar partial)
- Test: `soccer/tests/test_inspection_nav.py`

- [ ] **Step 1: Find the nav include**

Run:
```bash
grep -rn "soccer:results_entry\|soccer:league_standings" soccer/templates core/templates
```
Expected: locates the template(s) where league-scoped links live. Note the file path.

- [ ] **Step 2: Write the failing test**

Create `soccer/tests/test_inspection_nav.py`:

```python
import pytest
from django.urls import reverse

from core.tests.factories import TournamentMembershipFactory, UserFactory
from soccer.tests.factories import LeagueInspectionProfileFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def test_dashboard_links_to_modules(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    client.force_login(_editor(league.tournament))
    url = reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    resp = client.get(url)
    modules_url = reverse("soccer:inspection_modules", kwargs={"slug": league.tournament.slug})
    assert modules_url.encode() in resp.content
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_inspection_nav.py -v`
Expected: FAIL — the modules link is absent from the dashboard.

- [ ] **Step 4: Add the link to the dashboard template**

In `soccer/templates/inspection/dashboard.html`, add inside the content block:

```html
<p><a href="{% url 'soccer:inspection_modules' slug=tournament.slug %}">Module registry</a></p>
```

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_inspection_nav.py -v`
Expected: PASS.

- [ ] **Step 6: (Optional) Add a league-nav entry**

If the grep in Step 1 found a shared league nav partial, add an "Inspection" link there pointing at `soccer:inspection_dashboard` (guarded by `can_enter_results` if the template gates editor links — match how `results_entry` is gated). Add a test mirroring existing nav tests if the project tests nav rendering.

- [ ] **Step 7: Commit**

```bash
git add soccer/templates/ soccer/tests/test_inspection_nav.py
git commit -m "feat(soccer): link module registry from the inspection dashboard"
```

### Task 9.2: Full suite + lint

- [ ] **Step 1: Run the full suite**

Run: `uv run pytest -q`
Expected: all PASS.

- [ ] **Step 2: Run lint/format (matches pre-commit hooks)**

Run:
```bash
uv run ruff check .
uv run ruff format --check .
```
Expected: no errors. Fix any reported issues and re-run.

- [ ] **Step 3: Run Django checks + migration check**

Run:
```bash
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
```
Expected: no issues; no missing migrations.

- [ ] **Step 4: Commit any lint fixes**

```bash
git add -A
git commit -m "chore(soccer): lint and formatting for inspection feature"
```

---

## Notes for the implementer

- **Base template:** Several templates use `{% extends "base.html" %}`. Before creating templates, open an existing soccer template (e.g. `soccer/templates/` — find one rendered by `standings_views`) and copy its `{% extends %}` target and `{% block %}` name exactly. Adjust the new templates to match.
- **`league.teams` accessor:** Confirm the reverse accessor name on `core.Team.league` (`related_name`). If it isn't `teams`, use the actual name in the dashboard view.
- **Membership role strings:** Tests use `role="host"` / `role="editor"` (lowercase), matching `TournamentMembershipFactory` usage in `soccer/tests/test_match_reopen.py`.
- **Phase ordering caveat (5.1 ↔ 5.3 ↔ 6.2):** The dashboard and robot templates reference URLs defined in later tasks. When executing, wire all URL `path(...)` entries for Phase 5–6 together (they're cheap), or strip the forward-referencing template blocks and restore them when the target task lands. Each task's *test* only asserts its own behaviour.
- **`filterwarnings = ["error"]`:** pytest treats warnings as errors. Avoid naive-datetime warnings — always build aware datetimes via `timezone.make_aware(..., tz)` as shown.
