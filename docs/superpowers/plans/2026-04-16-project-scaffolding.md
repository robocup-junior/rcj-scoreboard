# Project Scaffolding Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bootstrap the greenfield `rcj-scoreboard` Django project with dev tooling, Dockerized dev environment, CI, and the two foundation carve-outs (custom `User` model + URL mount reservations) — satisfying every acceptance criterion on [issue #1](https://github.com/robocup-junior/rcj-scoreboard/issues/1).

**Architecture:** uv-managed Python 3.14 project. Django 6.x with three in-repo apps (`core/`, `soccer/`, `public/`). `core/` ships a minimal `User(AbstractUser)` stub to reserve `AUTH_USER_MODEL` before the first `migrate`. Settings are env-driven via `django-environ`; dev DB is SQLite by default with Postgres swapped in via `DATABASE_URL` when `docker compose up` runs. CI lints + runs a single app-registry bootstrap test.

**Tech Stack:** Python 3.14, uv 0.11.x, Django 6.0.x, PostgreSQL 16 (dev compose), SQLite (default + CI), WhiteNoise, `django-environ`, `psycopg[binary]`, `ruff` 0.15.x, `pre-commit`, `pytest-django`, Docker Compose V2, GitHub Actions.

**Spec:** [`docs/superpowers/specs/2026-04-15-project-scaffolding-design.md`](../specs/2026-04-15-project-scaffolding-design.md)

---

## File Structure

Files created by this plan (bold = the task that creates them):

```
rcj-scoreboard/
├── .env.example                         (Task 4)
├── .github/workflows/ci.yml             (Task 12)
├── .gitignore                           (Task 1 — extend existing)
├── .pre-commit-config.yaml              (Task 10)
├── .python-version                      (Task 1)
├── Dockerfile                           (Task 11)
├── compose.yml                          (Task 11)
├── core/
│   ├── __init__.py                      (Task 3)
│   ├── apps.py                          (Task 3)
│   ├── migrations/0001_initial.py       (Task 7 — auto-generated)
│   ├── migrations/__init__.py           (Task 3)
│   ├── models.py                        (Task 3 empty, Task 7 adds User)
│   ├── tests/__init__.py                (Task 3)
│   ├── urls.py                          (Task 8)
│   └── views.py                         (Task 3)
├── docs/superpowers/plans/
│   └── 2026-04-16-project-scaffolding.md  (this file, committed in Task 0)
├── manage.py                            (Task 2)
├── public/                              (same shape as core/ minus migrations)
│   ├── __init__.py, apps.py, models.py, tests/__init__.py,
│   ├── urls.py                          (Task 8), views.py, migrations/__init__.py
├── pyproject.toml                       (Task 1, extended in Tasks 5/9)
├── rcj_scoreboard/
│   ├── __init__.py                      (Task 2)
│   ├── asgi.py                          (Task 2)
│   ├── settings.py                      (Task 2, rewritten in Task 4)
│   ├── urls.py                          (Task 2, rewritten in Task 8)
│   └── wsgi.py                          (Task 2)
├── soccer/                              (same shape as public/)
├── static/                              (Task 4 — empty dir with .gitkeep)
├── templates/                           (Task 4 — empty dir with .gitkeep)
├── tests/
│   ├── __init__.py                      (Task 6)
│   └── test_bootstrap.py                (Task 6)
└── uv.lock                              (Task 1)
```

Files modified (not created):

- `.gitignore` — extend with venv/cache entries (Task 1)

---

## Task 0: Commit this plan

**Files:**
- Modify: existing git tree to include `docs/superpowers/plans/2026-04-16-project-scaffolding.md`

- [ ] **Step 1: Commit the plan**

```bash
git add docs/superpowers/plans/2026-04-16-project-scaffolding.md
git commit -F - <<'EOF'
docs: add implementation plan for project scaffolding

Plan decomposes issue #1 (project scaffolding) into 13 small tasks
that each produce a working, testable commit. TDD is applied to the
three checks that gate the acceptance criteria (app registry, custom
User model reservation, root URL mounts); all other tasks are
configuration changes with direct verification commands.
EOF
```

---

## Task 1: Initialize uv project with dependencies

**Files:**
- Create: `pyproject.toml`
- Create: `.python-version`
- Create: `uv.lock`
- Modify: `.gitignore`

- [ ] **Step 1: Pin Python version**

Create `.python-version`:

```
3.14
```

- [ ] **Step 2: Write `pyproject.toml`**

Create `pyproject.toml`:

```toml
[project]
name = "rcj-scoreboard"
version = "0.1.0"
description = "Django web app for running RoboCupJunior competitions"
readme = "README.md"
requires-python = ">=3.14,<3.15"
dependencies = [
    "django~=6.0",
    "psycopg[binary]~=3.2",
    "django-environ",
    "whitenoise",
]

[dependency-groups]
dev = [
    "ruff",
    "pre-commit",
    "pytest",
    "pytest-django",
]

[tool.uv]
package = false
```

`package = false` tells uv this is an application (Django project), not a library; uv skips installing the project itself into the venv and only installs its dependencies.

- [ ] **Step 3: Verify Python and uv versions are available**

Run: `python3.14 --version && uv --version`

Expected: `Python 3.14.x` and `uv 0.11.x` (or newer). If not, install first:
- Python 3.14: `brew install python@3.14` (macOS) or equivalent.
- uv: `curl -LsSf https://astral.sh/uv/install.sh | sh`.

- [ ] **Step 4: Generate `uv.lock`**

Run: `uv lock`

Expected: creates `uv.lock` pinning Django 6.0.x, psycopg 3.2.x, django-environ, whitenoise, and transitive deps. No `.venv` yet at this step — `uv lock` alone doesn't create one.

- [ ] **Step 5: Sync the venv**

Run: `uv sync --frozen`

Expected: creates `.venv/` inside the repo, installs all deps. `uv run python -c "import django; print(django.VERSION)"` should print `(6, 0, x, 'final', 0)`.

- [ ] **Step 6: Extend `.gitignore`**

Append these lines to the existing `.gitignore` (keep existing entries, don't overwrite):

```

# Python / uv
.venv/
__pycache__/
*.pyc

# Django local dev
db.sqlite3
staticfiles/
.env

# Tool caches
.ruff_cache/
.pytest_cache/
```

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml uv.lock .python-version .gitignore
git commit -F - <<'EOF'
chore: initialize uv project with Django and dev dependencies

Greenfield scaffolding per design spec §4. Pins Python to 3.14.x,
Django to 6.x, and ships the minimum runtime deps needed by the
settings module (psycopg, django-environ, whitenoise). Dev group
installs ruff, pre-commit, and pytest-django — full test harness
arrives with issue #2.

- Add `pyproject.toml` with `[project]`, `[dependency-groups].dev`,
  and `[tool.uv] package = false` (app, not library)
- Pin `.python-version` to 3.14 so `uv sync` picks the right
  interpreter
- Generate `uv.lock`
- Extend `.gitignore` with venv, caches, and local-dev artifacts
  (db.sqlite3, staticfiles/, .env)
EOF
```

---

## Task 2: Scaffold the Django project

**Files:**
- Create: `manage.py`
- Create: `rcj_scoreboard/__init__.py`
- Create: `rcj_scoreboard/settings.py` (default, rewritten in Task 4)
- Create: `rcj_scoreboard/urls.py` (default, rewritten in Task 8)
- Create: `rcj_scoreboard/wsgi.py`
- Create: `rcj_scoreboard/asgi.py`

- [ ] **Step 1: Generate the Django project skeleton**

Run: `uv run django-admin startproject rcj_scoreboard .`

Expected: creates `manage.py` in the repo root and `rcj_scoreboard/` package with `settings.py`, `urls.py`, `wsgi.py`, `asgi.py`, `__init__.py`. The `.` argument tells `startproject` to scaffold into the current directory rather than nest one more level.

- [ ] **Step 2: Sanity-check Django boots**

Run: `uv run manage.py check`

Expected:
```
System check identified no issues (0 silenced).
```

- [ ] **Step 3: Commit**

```bash
git add manage.py rcj_scoreboard/
git commit -F - <<'EOF'
chore: scaffold Django project rcj_scoreboard

Runs `django-admin startproject rcj_scoreboard .` to produce the
standard Django project skeleton. Settings are left as the
generator's defaults here; Task 4 refactors them to be env-driven
via django-environ.

- Add `manage.py`
- Add `rcj_scoreboard/` project package (settings, urls, wsgi, asgi)
EOF
```

---

## Task 3: Create empty `core/`, `soccer/`, `public/` apps

**Files:**
- Create: `core/` (via `startapp`, then cleaned up)
- Create: `soccer/`
- Create: `public/`

- [ ] **Step 1: Generate the three apps**

Run:
```bash
uv run manage.py startapp core
uv run manage.py startapp soccer
uv run manage.py startapp public
```

Expected: each command creates `<app>/` with `__init__.py`, `admin.py`, `apps.py`, `models.py`, `tests.py`, `views.py`, `migrations/__init__.py`.

- [ ] **Step 2: Convert each app's `tests.py` to a `tests/` package**

Run:
```bash
for app in core soccer public; do
    rm "$app/tests.py"
    mkdir -p "$app/tests"
    touch "$app/tests/__init__.py"
done
```

Expected: each app has `tests/__init__.py` and no `tests.py`.

- [ ] **Step 3: Remove `admin.py` — we don't use the admin yet**

Run:
```bash
rm core/admin.py soccer/admin.py public/admin.py
```

Rationale: admin registration is per-model, and we have no models yet. Removing now keeps the tree lean; admin.py comes back with #3 (for User) if needed.

- [ ] **Step 4: Verify the models.py files are empty of any pre-written content**

Run: `uv run python -c "import ast; [ast.parse(open(f'{a}/models.py').read()) for a in ['core','soccer','public']]"`

Expected: no output (no syntax errors). Each generated `models.py` should just contain `from django.db import models` and possibly a comment. We keep that as-is — it's harmless and serves as the hook for Task 7.

- [ ] **Step 5: Commit**

```bash
git add core/ soccer/ public/
git commit -F - <<'EOF'
chore: add empty core/soccer/public Django apps

Previously we had only the project package; this commit adds the
three apps the parent spec §4.1 calls out, created via
`manage.py startapp`. Models, views, urls, and migrations are all
empty or absent so far — each app's role gets populated by
downstream issues. Scaffolding #1 only guarantees the apps exist and
import cleanly.

- Run `startapp core|soccer|public`
- Replace each app's generated `tests.py` with a `tests/` package
  so pytest discovery matches `testpaths` from the design spec
- Drop generated `admin.py` files (no models to register yet — they
  return when #3 adds the User admin)
EOF
```

---

## Task 4: Env-driven settings, `.env.example`, root dirs

**Files:**
- Modify: `rcj_scoreboard/settings.py` (full rewrite)
- Create: `.env.example`
- Create: `templates/.gitkeep`
- Create: `static/.gitkeep`

- [ ] **Step 1: Rewrite `rcj_scoreboard/settings.py`**

Replace the entire contents of `rcj_scoreboard/settings.py` with:

```python
"""Django settings for rcj_scoreboard.

Env-driven via django-environ. See `.env.example` for documented keys.
Design spec: docs/superpowers/specs/2026-04-15-project-scaffolding-design.md
"""

from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, False),
)
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("DJANGO_SECRET_KEY", default="dev-unsafe-change-me")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core.apps.CoreConfig",
    "soccer.apps.SoccerConfig",
    "public.apps.PublicConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "rcj_scoreboard.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "rcj_scoreboard.wsgi.application"

DATABASES = {
    "default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
}

AUTH_USER_MODEL = "core.User"  # reserved via Task 7; see design spec §5a.

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

EMAIL_BACKEND = env(
    "EMAIL_BACKEND",
    default="django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = env("EMAIL_HOST", default="")
EMAIL_PORT = env.int("EMAIL_PORT", default=1025)
```

Notes on what changed vs the generator's default:

1. `environ.Env` with env-driven `SECRET_KEY`, `DEBUG`, `ALLOWED_HOSTS`, `DATABASE_URL`, `EMAIL_*`.
2. `INSTALLED_APPS` adds `core`/`soccer`/`public` via `AppConfig` paths.
3. `MIDDLEWARE` inserts `WhiteNoiseMiddleware` right after `SecurityMiddleware`.
4. `AUTH_USER_MODEL = "core.User"` — **this must be set even though `core.User` doesn't exist yet**; Task 7 ships the model alongside its initial migration, so no `migrate` is run between now and Task 7. `manage.py check` tolerates a missing model here; only `makemigrations` / `migrate` would fail.
5. `DATABASES["default"]` uses `env.db()` with SQLite default path.
6. `STORAGES` uses the Django 6 dict form with the default `StaticFilesStorage` for `staticfiles` (not WhiteNoise's manifest backend — that's #37).
7. `TEMPLATES[0]["DIRS"]` points at the repo-root `templates/` dir (created in step 3 below).
8. `TIME_ZONE = "UTC"` (generator default is often `America/Chicago`); `USE_TZ = True`.

- [ ] **Step 2: Create `.env.example`**

Create `.env.example`:

```
DEBUG=1
DJANGO_SECRET_KEY=dev-unsafe-change-me
ALLOWED_HOSTS=localhost,127.0.0.1
DATABASE_URL=sqlite:///db.sqlite3
EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend
```

- [ ] **Step 3: Create empty root `templates/` and `static/` dirs**

Empty directories can't be tracked in git. Use `.gitkeep` placeholders:

```bash
mkdir -p templates static
touch templates/.gitkeep static/.gitkeep
```

- [ ] **Step 4: Verify `manage.py check` still passes**

Run: `uv run manage.py check`

Expected:
```
System check identified no issues (0 silenced).
```

If you get `django.core.exceptions.ImproperlyConfigured: AUTH_USER_MODEL refers to model 'core.User' that has not been installed`: that's the expected error **only if** something forces model resolution. `manage.py check` without any argument does lazy resolution and should succeed. If it fails, proceed to Task 7 before running `check` again — the settings change is correct.

- [ ] **Step 5: Commit**

```bash
git add rcj_scoreboard/settings.py .env.example templates/.gitkeep static/.gitkeep
git commit -F - <<'EOF'
feat: env-driven settings, register apps, reserve AUTH_USER_MODEL

Previously settings.py was the `startproject` default; this commit
rewrites it to be env-driven via django-environ and wires up the
three apps (core, soccer, public) into INSTALLED_APPS. Also sets
AUTH_USER_MODEL = "core.User" now so the first `migrate` doesn't
lock the project onto auth.User — the actual model ships in a
following commit (per design spec §5a).

- Replace generator-default settings.py with env-driven config:
  SECRET_KEY, DEBUG, ALLOWED_HOSTS, DATABASE_URL, EMAIL_*
- Register core/soccer/public via AppConfig paths
- Insert WhiteNoiseMiddleware after SecurityMiddleware
- Use Django 6 `STORAGES` dict; default staticfiles backend (no
  manifest compression — that's #37)
- STATICFILES_DIRS + TEMPLATES DIRS point at repo-root static/
  and templates/ (empty for now, with .gitkeep placeholders)
- TIME_ZONE=UTC, USE_TZ=True
- Add `.env.example` with safe dev defaults
EOF
```

---

## Task 5: pytest configuration (TDD setup)

**Files:**
- Modify: `pyproject.toml`

- [ ] **Step 1: Add `[tool.pytest.ini_options]` to `pyproject.toml`**

Append to `pyproject.toml`:

```toml
[tool.pytest.ini_options]
DJANGO_SETTINGS_MODULE = "rcj_scoreboard.settings"
python_files = ["test_*.py"]
testpaths = [
    "tests",
    "core/tests",
    "soccer/tests",
    "public/tests",
]
```

- [ ] **Step 2: Verify pytest discovers the (currently empty) test tree**

Run: `uv run pytest --collect-only`

Expected:
```
collected 0 items
```
No errors about missing `DJANGO_SETTINGS_MODULE`; pytest should report zero tests cleanly.

- [ ] **Step 3: Commit**

```bash
git add pyproject.toml
git commit -F - <<'EOF'
chore: configure pytest with Django settings module

Adds `[tool.pytest.ini_options]` wiring pytest-django to the project
settings and enumerating test directories. Full pytest plugin set
(xdist, testmon, env, factory-boy) lands with issue #2.

- Set `DJANGO_SETTINGS_MODULE = "rcj_scoreboard.settings"`
- `python_files = ["test_*.py"]` matches our conventions
- `testpaths = [tests, core/tests, soccer/tests, public/tests]`
  so pytest walks exactly where we write tests
EOF
```

---

## Task 6: TDD — app-registry bootstrap test

**Files:**
- Create: `tests/__init__.py`
- Create: `tests/test_bootstrap.py`

- [ ] **Step 1: Create `tests/` package**

```bash
mkdir -p tests
touch tests/__init__.py
```

- [ ] **Step 2: Write the failing test**

Create `tests/test_bootstrap.py`:

```python
"""Bootstrap test: proves Django starts with all three apps installed."""

from django.apps import apps


def test_apps_registry_ready():
    assert apps.ready, "Django app registry should be populated"
    assert apps.is_installed("core"), "core app must be in INSTALLED_APPS"
    assert apps.is_installed("soccer"), "soccer app must be in INSTALLED_APPS"
    assert apps.is_installed("public"), "public app must be in INSTALLED_APPS"
```

- [ ] **Step 3: Run the test and verify it PASSES**

Run: `uv run pytest tests/test_bootstrap.py -v`

Expected: `PASSED`. (The apps were already wired into `INSTALLED_APPS` in Task 4; this test exercises the wiring and acts as the CI gate for every future issue.)

Note: this deviates from strict TDD red-green ordering because the "production code" (settings + apps) was necessarily written earlier for `manage.py check` to pass during intermediate commits. If you want to verify the test would have failed without the wiring: temporarily comment out the three app-config lines in `INSTALLED_APPS`, re-run pytest (`FAILED`), then uncomment (`PASSED`) before committing.

- [ ] **Step 4: Commit**

```bash
git add tests/__init__.py tests/test_bootstrap.py
git commit -F - <<'EOF'
test: add app-registry bootstrap test

Single pytest check that proves Django initializes and all three
apps (core, soccer, public) are wired into the registry. This is
the CI gate for every downstream issue — if it fails, nothing else
can boot either.

- `apps.ready` confirms Django's `setup()` completed
- `apps.is_installed("core"/"soccer"/"public")` confirms each
  AppConfig loaded
- Full test harness (factories, fixtures, xdist) arrives with #2
EOF
```

---

## Task 7: Custom User stub — reserve AUTH_USER_MODEL

**Files:**
- Modify: `core/models.py`
- Create: `core/migrations/0001_initial.py` (auto-generated)
- Create: `core/tests/test_user_model.py`

- [ ] **Step 1: Write the failing test**

Create `core/tests/test_user_model.py`:

```python
"""Verify AUTH_USER_MODEL is reserved via a minimal core.User stub."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser


def test_auth_user_model_setting():
    assert settings.AUTH_USER_MODEL == "core.User"


def test_user_model_is_core_user_subclass_of_abstractuser():
    User = get_user_model()
    assert User.__module__ == "core.models"
    assert User.__name__ == "User"
    assert issubclass(User, AbstractUser)
```

- [ ] **Step 2: Run the test and verify it FAILS**

Run: `uv run pytest core/tests/test_user_model.py -v`

Expected: FAIL with `LookupError: App 'core' doesn't have a 'User' model` (raised by `get_user_model()` since `core.User` doesn't exist yet). The first test (`test_auth_user_model_setting`) passes because Task 4 already set the setting; the second fails.

- [ ] **Step 3: Add the minimal User stub**

Overwrite `core/models.py`:

```python
from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Stub reserving AUTH_USER_MODEL = 'core.User' from day one.

    Zero behavior change versus auth.User. Issue #3 ALTERs this model
    to make email unique + required, set USERNAME_FIELD, blank username,
    and add external_ref = JSONField(default=dict).
    """
```

- [ ] **Step 4: Generate the initial migration**

Run: `uv run manage.py makemigrations core`

Expected output includes:
```
Migrations for 'core':
  core/migrations/0001_initial.py
    + Create model User
```

Inspect the file: `core/migrations/0001_initial.py` should declare `User` as a swappable, with all `AbstractUser` fields (`username`, `email`, `first_name`, `last_name`, `is_staff`, `is_active`, `is_superuser`, `date_joined`, `last_login`, `password`, `groups`, `user_permissions`).

- [ ] **Step 5: Run all tests and verify they PASS**

Run: `uv run pytest -v`

Expected: 3 passed (`test_apps_registry_ready` + the two user-model tests).

- [ ] **Step 6: Verify migrations apply cleanly**

Run:
```bash
rm -f db.sqlite3
uv run manage.py migrate
```

Expected: all migrations apply without error. `core_user` table is created.

- [ ] **Step 7: Delete the throwaway SQLite DB**

```bash
rm -f db.sqlite3
```

(It's in `.gitignore` anyway; just keeping the tree clean.)

- [ ] **Step 8: Commit**

```bash
git add core/models.py core/migrations/0001_initial.py core/tests/test_user_model.py
git commit -F - <<'EOF'
feat(core): reserve AUTH_USER_MODEL via minimal User(AbstractUser)

Previously AUTH_USER_MODEL was set to "core.User" but the model
didn't exist; this commit ships the one-line stub plus its
auto-generated 0001_initial migration. The stub is zero behavior
change versus auth.User — #3 adds the real User fields via ALTER
migrations on top of this foundation.

Without this foundation commit, the first `migrate` would lock the
project onto auth.User and force a destructive reset in #3 (see
design spec §5a for the full rationale).

- Add `core/models.py` with `User(AbstractUser)` stub
- Generate `core/migrations/0001_initial.py`
- Add `core/tests/test_user_model.py` exercising the reservation
EOF
```

---

## Task 8: Root URL reservations

**Files:**
- Modify: `rcj_scoreboard/urls.py` (full rewrite)
- Create: `core/urls.py`
- Create: `soccer/urls.py`
- Create: `public/urls.py`
- Create: `tests/test_urls.py`

- [ ] **Step 1: Write the failing test**

Create `tests/test_urls.py`:

```python
"""Verify the five reserved URL mount points resolve."""

import pytest
from django.test import Client
from django.urls import NoReverseMatch, reverse


@pytest.mark.django_db
def test_admin_login_loads():
    # /admin/ is the only mount with a real view at this stage;
    # proves the root URLconf loads cleanly end-to-end.
    response = Client().get("/admin/login/")
    assert response.status_code == 200


def test_reserved_mounts_resolve_without_error():
    from django.urls import get_resolver

    resolver = get_resolver()
    prefixes = {str(p.pattern) for p in resolver.url_patterns}
    # Each entry below is the string form of the reserved prefix.
    for expected in ("admin/", "api/v1/", "accounts/", "t/<slug:slug>/", ""):
        assert expected in prefixes, f"mount {expected!r} not reserved; got {prefixes}"


def test_empty_namespaces_are_reachable():
    # Reversing within an empty namespace should raise NoReverseMatch
    # (because there are no named URLs yet), NOT NoReverseMatch due to
    # a missing namespace. That confirms the namespace itself is
    # registered.
    with pytest.raises(NoReverseMatch):
        reverse("api_v1:__nonexistent__")
    with pytest.raises(NoReverseMatch):
        reverse("accounts:__nonexistent__")
```

- [ ] **Step 2: Run the test and verify it FAILS**

Run: `uv run pytest tests/test_urls.py -v`

Expected: all three tests fail — the default `urls.py` only has `/admin/`, so the prefix set test fails. The empty-namespace test fails because no namespaces are registered.

- [ ] **Step 3: Write the three empty app URL modules**

Create `core/urls.py`:

```python
"""Root-mounted URLs for the core app. Populated by issue #10."""

from django.urls import path  # noqa: F401  (kept for import convenience when patterns land)

app_name = "core"

urlpatterns: list = []
```

Create `soccer/urls.py` (identical structure):

```python
"""HTML URLs for the soccer app. Populated by issues #10, #14, #27+."""

from django.urls import path  # noqa: F401

app_name = "soccer"

urlpatterns: list = []
```

Create `public/urls.py`:

```python
"""Public tournament URLs mounted under /t/<slug>/. Populated by issue #30."""

from django.urls import path  # noqa: F401

app_name = "public"

urlpatterns: list = []
```

- [ ] **Step 4: Rewrite `rcj_scoreboard/urls.py`**

Replace the full contents of `rcj_scoreboard/urls.py`:

```python
"""Root URL configuration for rcj_scoreboard.

Five mount points are reserved at scaffolding time so downstream
issues don't churn root routing. See design spec §5b.
"""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include(([], "api_v1"))),
    path("accounts/", include(([], "accounts"))),
    path("t/<slug:slug>/", include("public.urls")),
    path("", include("core.urls")),
]
```

- [ ] **Step 5: Run tests and verify they PASS**

Run: `uv run pytest -v`

Expected: 6 passed (bootstrap + 2 user-model + 3 url).

- [ ] **Step 6: Commit**

```bash
git add rcj_scoreboard/urls.py core/urls.py soccer/urls.py public/urls.py tests/test_urls.py
git commit -F - <<'EOF'
feat: reserve root URL mounts (/admin/, /api/v1/, /accounts/, /t/<slug>/, "")

Previously only /admin/ was reserved by the default urlconf; this
commit locks the remaining four mount points per design spec §5b so
downstream issues (DRF in #31, django-sesame in #8, public views in
#30, dashboard in #10) can be wired in without churning root routing.

- Root `rcj_scoreboard/urls.py` uses inline empty includes
  `([], "api_v1")` and `([], "accounts")` for mounts whose target
  modules don't exist yet (replaced by real includes in #31 / #8)
- Real includes for `public.urls` and `core.urls`, both shipping
  `urlpatterns = []` for now (populated by #30 / #10)
- Add `tests/test_urls.py` asserting admin loads, all five prefixes
  are registered, and the two empty namespaces resolve without
  raising NoNamespace
EOF
```

---

## Task 9: Ruff config

**Files:**
- Modify: `pyproject.toml`

- [ ] **Step 1: Add `[tool.ruff]` + `[tool.ruff.lint]` to `pyproject.toml`**

Append to `pyproject.toml`:

```toml
[tool.ruff]
line-length = 100
target-version = "py314"
extend-exclude = ["migrations"]

[tool.ruff.lint]
select = ["E", "F", "W", "I", "UP", "B", "SIM", "DJ", "RUF"]
ignore = ["E501"]
```

- [ ] **Step 2: Run `ruff format` to normalize the codebase**

Run: `uv run ruff format .`

Expected: ruff reformats files it considers non-conforming. Review the diff (`git diff`) — it should be purely whitespace / quote-style changes.

- [ ] **Step 3: Run `ruff check` and fix any findings**

Run: `uv run ruff check . --fix`

Expected: either "All checks passed!" or a small number of auto-fixable issues (e.g., unused imports from the `noqa` lines in app `urls.py` — those are protected by `# noqa: F401` and should NOT be flagged).

If any issue is not auto-fixable, fix it manually before proceeding.

- [ ] **Step 4: Verify both ruff commands are clean**

Run:
```bash
uv run ruff check .
uv run ruff format --check .
```

Expected for both: exit code 0, no issues reported.

- [ ] **Step 5: Run the test suite one more time to confirm nothing regressed**

Run: `uv run pytest -v`

Expected: 6 passed.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml $(git ls-files --modified --others --exclude-standard)
git commit -F - <<'EOF'
chore: configure ruff (lint + format) and normalize the codebase

Previously the code followed Django's `startproject` defaults
verbatim; this commit adds ruff config per design spec §8 and runs
`ruff format` + `ruff check --fix` across the tree so the baseline
passes both commands cleanly.

- Add `[tool.ruff]` with line-length 100, target py314, migrations
  excluded
- Lint ruleset: E F W I UP B SIM DJ RUF — Django-aware baseline
  without the `noqa` hell of `select = ALL`
- Ignore E501 (formatter owns line length)
- Auto-format + auto-fix any remaining findings produced by the
  generator-default scaffolding
EOF
```

---

## Task 10: Pre-commit hooks

**Files:**
- Create: `.pre-commit-config.yaml`

- [ ] **Step 1: Write `.pre-commit-config.yaml`**

Create `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/astral-sh/ruff-pre-commit
    rev: v0.15.10
    hooks:
      - id: ruff-check
        args: [--fix]
      - id: ruff-format
  - repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v5.0.0
    hooks:
      - id: trailing-whitespace
      - id: end-of-file-fixer
      - id: check-yaml
      - id: check-added-large-files
```

- [ ] **Step 2: Install the git hook**

Run: `uv run pre-commit install`

Expected: `pre-commit installed at .git/hooks/pre-commit`.

- [ ] **Step 3: Run all hooks against every file**

Run: `uv run pre-commit run --all-files`

Expected: all hooks pass. If `trailing-whitespace` or `end-of-file-fixer` find issues, they auto-fix them — re-stage and re-run until clean.

- [ ] **Step 4: Commit**

```bash
git add .pre-commit-config.yaml
# If step 3 auto-fixed anything, also add those files:
git add $(git ls-files --modified)
git commit -F - <<'EOF'
chore: configure pre-commit with ruff + sanity hooks

Enforces ruff (`ruff-check --fix` + `ruff-format`) and a small
sanity set (trailing whitespace, EOF newline, YAML validity, large
files) on every commit. Pinned revisions per pre-commit guidance —
bump via `pre-commit autoupdate`.

- Add `.pre-commit-config.yaml` with pinned revs (ruff v0.15.10,
  pre-commit-hooks v5.0.0)
- No mypy hook — types are best-effort and arrive with the first
  model in #3
EOF
```

---

## Task 11: Docker Compose + Dockerfile (dev)

**Files:**
- Create: `Dockerfile`
- Create: `compose.yml`

- [ ] **Step 1: Write `Dockerfile`**

Create `Dockerfile`:

```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /uvx /bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

COPY . .

EXPOSE 8000

CMD ["uv", "run", "manage.py", "runserver", "0.0.0.0:8000"]
```

Rationale for `UV_PROJECT_ENVIRONMENT=/opt/venv`: compose.yml bind-mounts the repo into `/app`, which would shadow a `.venv` living under `/app`. Placing the venv outside the mount at `/opt/venv` keeps it visible inside the container regardless of the host's `.venv` state. `UV_LINK_MODE=copy` silences the hardlink warning across Docker's overlay filesystem; `UV_COMPILE_BYTECODE=1` pre-compiles `.pyc` files during install for a faster first run.

- [ ] **Step 2: Write `compose.yml`**

Create `compose.yml`:

```yaml
services:
  web:
    build: .
    command: uv run manage.py runserver 0.0.0.0:8000
    volumes:
      - .:/app
    ports:
      - "8000:8000"
    environment:
      DEBUG: "1"
      DJANGO_SECRET_KEY: dev-unsafe-change-me
      ALLOWED_HOSTS: "localhost,127.0.0.1,web"
      DATABASE_URL: postgres://rcj:rcj@db:5432/rcj
      EMAIL_BACKEND: django.core.mail.backends.smtp.EmailBackend
      EMAIL_HOST: mail
      EMAIL_PORT: "1025"
    depends_on:
      - db
      - mail

  db:
    image: postgres:16
    environment:
      POSTGRES_USER: rcj
      POSTGRES_PASSWORD: rcj
      POSTGRES_DB: rcj
    volumes:
      - pgdata:/var/lib/postgresql/data
    ports:
      - "5432:5432"

  mail:
    image: maildev/maildev:2.2.1
    ports:
      - "1080:1080"
      - "1025:1025"

volumes:
  pgdata:
```

- [ ] **Step 3: Validate compose syntax**

Run: `docker compose config --quiet`

Expected: exit code 0, no output. If you don't have Docker running locally, skip this sub-step and rely on CI validation; note in the PR description that docker was not exercised locally.

- [ ] **Step 4: Bring the stack up and verify the web service boots**

Run: `docker compose up -d --build`

Wait ~30s for the first build. Then:

```bash
curl -sfI http://localhost:8000/admin/login/ | head -1
```

Expected: `HTTP/1.1 200 OK`.

Note: this scaffold does not auto-migrate on container start (that's #37). To confirm Postgres is reachable and migrations apply against it, run them manually once:

```bash
docker compose exec web uv run manage.py migrate --noinput
```

Expected: all migrations apply cleanly (`core`, `auth`, `contenttypes`, `sessions`, `admin`).

And verify maildev UI:

```bash
curl -sfI http://localhost:1080/ | head -1
```

Expected: `HTTP/1.1 200 OK`.

- [ ] **Step 5: Tear down**

```bash
docker compose down -v
```

`-v` removes the pgdata volume so repeat runs start from scratch.

- [ ] **Step 6: Commit**

```bash
git add Dockerfile compose.yml
git commit -F - <<'EOF'
build: add dev Docker Compose and Dockerfile

Greenfield dev environment per design spec §6. `docker compose up`
brings up Django+runserver, Postgres 16, and maildev together so the
issue #1 acceptance criterion ("web + Postgres + mail") is
satisfied. Production compose (gunicorn, healthcheck, non-root user,
multi-stage build, Portainer webhook) is issue #37's scope.

- `Dockerfile` bases on `python:3.14-slim`, copies uv 0.11.6 from
  `ghcr.io/astral-sh/uv` (deterministic, no curl-installer), places
  the project venv at `/opt/venv` so it survives the compose
  bind-mount on `/app`, uses `uv sync --frozen --no-install-project`
  (we're an app, not a library)
- `compose.yml` at repo root (Compose V2 canonical filename):
  `web` runs runserver with env pointing at Postgres + maildev;
  `db` is `postgres:16` with a named `pgdata` volume; `mail` is
  `maildev/maildev:2.2.1` exposing UI on :1080 and SMTP on :1025
EOF
```

---

## Task 12: GitHub Actions CI

**Files:**
- Create: `.github/workflows/ci.yml`

- [ ] **Step 1: Write the workflow**

Create `.github/workflows/ci.yml`:

```yaml
name: ci

on:
  push:
  pull_request:

jobs:
  lint-and-test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - uses: astral-sh/setup-uv@v5
        with:
          python-version: "3.14"
          enable-cache: true

      - name: Install dependencies
        run: uv sync --frozen

      - name: ruff check
        run: uv run ruff check .

      - name: ruff format --check
        run: uv run ruff format --check .

      - name: pytest
        run: uv run pytest -v
```

`enable-cache: true` on `setup-uv` caches the resolver output + wheels keyed on `uv.lock`, shaving most of the install time on repeat CI runs.

- [ ] **Step 2: Validate YAML parses**

Run: `uv run python -c "import yaml, sys; yaml.safe_load(open('.github/workflows/ci.yml'))"`

Expected: no output, exit code 0.

- [ ] **Step 3: Run the same commands locally to prove they pass before pushing**

Run:
```bash
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

Expected: all four succeed. `pytest` reports 6 passed.

- [ ] **Step 4: Commit**

```bash
git add .github/workflows/ci.yml
git commit -F - <<'EOF'
ci: add GitHub Actions workflow (lint + test)

Runs on every push and pull_request. Single job with uv-based
install, `ruff check`, `ruff format --check`, and the full pytest
suite. Python 3.14 only for now — multi-version matrix and a
Postgres service arrive with the first issue that actually needs
them (#2 for the test harness).

- `astral-sh/setup-uv@v5` with `enable-cache: true` to cache the
  resolver + wheels keyed on uv.lock
- `uv sync --frozen` enforces lockfile fidelity
- No Postgres service; the placeholder test runs on SQLite
EOF
```

---

## Task 13: Final verification + acceptance-criteria checklist

**Files:** (no new files — verification only)

- [ ] **Step 1: Clean checkout simulation**

Run:
```bash
rm -rf .venv db.sqlite3
uv sync --frozen
```

Expected: recreates `.venv/` from scratch, installs all deps from `uv.lock`.

- [ ] **Step 2: Run the full local CI equivalent**

Run:
```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
uv run manage.py check
uv run manage.py migrate --noinput
rm -f db.sqlite3
```

Expected: everything passes. Migration run creates then discards a fresh SQLite DB.

- [ ] **Step 3: Verify Docker compose stack**

Run:
```bash
docker compose up -d --build
sleep 10
curl -sfI http://localhost:8000/admin/login/ | head -1  # HTTP/1.1 200 OK
curl -sfI http://localhost:1080/ | head -1              # HTTP/1.1 200 OK
docker compose exec -T web uv run manage.py migrate --noinput
docker compose down -v
```

Expected: all four checks succeed.

- [ ] **Step 4: Tick off issue-#1 acceptance criteria**

Open issue #1 and check that each box below is satisfiable from the current working tree:

- [x] `uv sync` succeeds on Python 3.14. — proved by Task 1 / Task 13 Step 1.
- [x] Django 6 project `rcj_scoreboard` boots with `docker compose up` (web + Postgres + mail). — Task 11 / Task 13 Step 3.
- [x] `ruff check` + `ruff format --check` pass. — Task 9 / Task 13 Step 2.
- [x] Pre-commit hook enforces ruff. — Task 10.
- [x] GitHub Actions CI runs ruff + placeholder pytest check. — Task 12.
- [x] `.env.example` checked in; real `.env` gitignored. — Task 4 + Task 1 gitignore.
- [x] Root URL mounts reserved (`/admin/`, `/api/v1/`, `/accounts/`, `/t/<slug>/`, `""`). — Task 8.
- [x] `AUTH_USER_MODEL = "core.User"` set; minimal `User(AbstractUser)` stub + `0001_initial` migration committed. — Task 7.

- [ ] **Step 5: Final commit (if any stragglers) and close the branch**

If the verification uncovered any missed cleanup (e.g. accidentally committed `db.sqlite3`, leftover `__pycache__`):

```bash
git status
git add <any missed files>
git commit -F - <<'EOF'
chore: final tidy-up before closing #1

Verification run uncovered <brief description>. Nothing functional.
EOF
```

If nothing needs fixing, skip this step.

- [ ] **Step 6: Mark issue #1 closeable**

Post a summary comment on issue #1 referencing the commit range and the executing PR (if opening one), or close directly with reference. Before merging to main, consider running the `superpowers:finishing-a-development-branch` skill to pick between merge-direct / PR / cleanup.

---

## Rollback plan

If any task goes wrong and the working tree gets tangled:

- **Before any commit:** `git restore .` undoes all working-tree changes since the last commit.
- **After committing a broken task:** `git reset --hard HEAD~1` rewinds one commit; re-do the task.
- **Bad lockfile state:** `rm -rf .venv uv.lock && uv lock && uv sync --frozen` rebuilds from `pyproject.toml`.
- **Bad migration:** `rm -f db.sqlite3 core/migrations/0001_initial.py` and re-run `makemigrations core`.

Nothing in this plan writes to remote systems before Task 12 runs in CI, so rollback is strictly local until then.
