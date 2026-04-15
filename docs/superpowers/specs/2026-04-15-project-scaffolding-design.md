# Issue #1 — Project scaffolding design

**Status:** draft, awaiting review
**Date:** 2026-04-15
**Owner:** @mrshu
**Tracks:** [#1 — Project scaffolding](../../../../../issues/1)
**Parent spec:** [2026-04-15-rcj-scoreboard-design.md](./2026-04-15-rcj-scoreboard-design.md) (§4 Architecture, §15 Deployment)

---

## 1. Goal

Bootstrap the greenfield repository so every downstream issue has a working Django project, dev tooling, Docker-based dev environment, and CI in place. **No models, no views, no business logic** — with one deliberate carve-out: a minimal custom `User` model, because Django forces that decision to be made before the first `migrate` runs (see §5a).

## 2. Deviations from the parent spec

Conscious upgrades over the parent spec's stated minimums, plus one filename modernization:

| Area | Parent spec | This design | Reason |
|---|---|---|---|
| Package manager | Poetry | **uv** | User preference; fewer moving parts, fast resolver, native lockfile. |
| Python floor | 3.11+ | **3.14 only** (`>=3.14,<3.15`) | Local dev box runs 3.14.2; Django 6 supports it; greenfield has no migration cost. |
| Django | 5.0+ | **6.x** | Latest stable; supports Python 3.14. |
| Compose filename | `docker-compose.yml` | **`compose.yml`** | Compose V2 canonical name since 2020; old name still works but is legacy. |

Application layout, naming, and deployment shape from the parent spec are honored. The parent's **full** dependency list (DRF, django-sesame, django-auditlog, django-bootstrap5, django-htmx, gunicorn, uvicorn, python-json-logger, etc.) is deliberately **not** installed by this issue — each dep lands with the issue that first actually needs it (DRF→#31, sesame→#8, auditlog→#38, bootstrap5/htmx→#10+, gunicorn/uvicorn/json-logger→#37).

## 3. File layout

```
rcj-scoreboard/
├── pyproject.toml             # uv-managed, [project] + [dependency-groups]
├── uv.lock
├── .python-version            # 3.14
├── manage.py
├── rcj_scoreboard/            # Django project package
│   ├── __init__.py
│   ├── settings.py
│   ├── urls.py                # mounts /admin/, /api/v1/, /accounts/, /t/<slug>/
│   ├── wsgi.py
│   └── asgi.py
├── core/
│   ├── __init__.py
│   ├── apps.py                # CoreConfig
│   ├── models.py              # minimal User(AbstractUser) stub — see §5a
│   ├── views.py               # empty
│   ├── urls.py                # urlpatterns = []
│   ├── migrations/
│   │   ├── __init__.py
│   │   └── 0001_initial.py    # auto-generated for the User stub
│   └── tests/__init__.py
├── soccer/                    # same shape as core/
├── public/                    # same shape as core/
├── templates/                 # repo-root shared templates (empty for now)
├── static/                    # repo-root shared assets (empty for now)
├── tests/
│   └── test_bootstrap.py      # Django app-registry check
├── compose.yml                # dev only (web + db + mail)
├── Dockerfile                 # dev image (prod Dockerfile deferred to #37)
├── .env.example
├── .gitignore                 # extend existing
├── .pre-commit-config.yaml
└── .github/workflows/ci.yml
```

Three Django apps are created up-front (`core/`, `soccer/`, `public/`) so downstream model/view issues don't each edit `INSTALLED_APPS`. `soccer/` and `public/` ship empty `models.py`/`views.py`, empty `urls.py` (`urlpatterns = []`), `migrations/__init__.py`, and `tests/__init__.py`. `core/` additionally ships a one-line `User(AbstractUser)` stub (§5a) and its auto-generated `0001_initial` migration; all other `core/` model concerns belong to #3.

Root `templates/` and `static/` exist as empty directories so `TEMPLATES["DIRS"]` / `STATICFILES_DIRS` can point at stable paths from day one.

## 4. `pyproject.toml`

### 4.1 Runtime dependencies

Only what the scaffolding itself needs — everything else arrives with its own issue.

- `django ~= 6.0`  (floats across 6.x; section 2 text intentionally says "6.x")
- `psycopg[binary] ~= 3.2` (Postgres driver; binary is fine for dev, #37 can swap to `psycopg[c]` in prod)
- `django-environ`
- `whitenoise`

### 4.2 Dev dependencies (`[dependency-groups].dev`)

- `ruff`
- `pre-commit`
- `pytest`, `pytest-django`

Full pytest plugins (xdist, testmon, env, factory-boy) land with issue #2. `mypy` and `django-stubs` land alongside the first annotated model (likely #3) so configuration and the code it applies to arrive together.

### 4.3 Python pin

```toml
[project]
requires-python = ">=3.14,<3.15"
```

`.python-version` contains `3.14` so `uv sync` picks the right interpreter.

## 5. `settings.py`

Env-driven via `django-environ`. Key policies:

- `SECRET_KEY` — read from env, with a dev-unsafe default (`"dev-unsafe-change-me"`). Settings.py raises `ImproperlyConfigured` at import time when `DEBUG=False` and the default is still in place, so any prod deploy that forgets to set `DJANGO_SECRET_KEY` fails fast instead of silently boot-signing with a public key. The same tripwire fires when `ALLOWED_HOSTS` still contains any dev sentinel (`localhost` / `127.0.0.1`) under `DEBUG=False`. Both checks run at **settings-module import time**, which means `manage.py migrate`, `manage.py check`, and every other `manage.py` subcommand also require the real env to be present in prod — #37's entrypoint must set the env before the first `manage.py` call, not just before `gunicorn`.
- `DEBUG` — env-gated, default `False`.
- `ALLOWED_HOSTS` — `env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])`. Comma-separated in env.
- `DATABASES["default"]` — parsed from `DATABASE_URL` via `env.db()`, **default SQLite** (`sqlite:///db.sqlite3`). Docker compose sets `DATABASE_URL=postgres://…`.
  - Satisfies both parent-spec §4.2 ("SQLite for local dev") and issue #1 acceptance ("`docker compose up` → web + Postgres + mail").
- `INSTALLED_APPS` — django contrib + `core`/`soccer`/`public` via `AppConfig` paths.
- `AUTH_USER_MODEL = "core.User"` — **must be set before the first `migrate`** (see §5a).
- Middleware order — `SecurityMiddleware`, then `WhiteNoiseMiddleware`, then the rest of Django defaults.
- `STATIC_ROOT = BASE_DIR / "staticfiles"`, `STATICFILES_DIRS = [BASE_DIR / "static"]`.
- `STORAGES` — Django 6 dict form; `staticfiles` backend is the **default** `django.contrib.staticfiles.storage.StaticFilesStorage` for now. WhiteNoise's `CompressedManifestStaticFilesStorage` is deferred to #37 (production deploy stack), where manifest handling and `collectstatic` are part of the prod pipeline. Using manifest storage at scaffolding time breaks tests that don't run `collectstatic`.
- `TEMPLATES[0]["DIRS"] = [BASE_DIR / "templates"]`.
- `TIME_ZONE = "UTC"`, `USE_TZ = True`.
- Email backend env-driven: `console` default, `smtp` in compose (pointing at maildev).
- **Logging** — Django defaults (stdout). Structured JSON logging is a production concern and lands with #37.

## 5a. Custom User carve-out (why this isn't "no models")

Django requires `AUTH_USER_MODEL` to be set **before the first `migrate`**. Switching after an initial migration runs against `auth.User` requires a destructive migration or full DB reset. Since issue #2's test harness, #1's CI placeholder test, and every `manage.py runserver` invocation all trigger `migrate`, the User-model decision cannot be deferred to #3 without inflicting a guaranteed future reset.

Concretely, `core/models.py` ships exactly:

```python
from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Stub so AUTH_USER_MODEL = 'core.User' is reserved from day one.

    Fields (email-as-username, external_ref, etc.) land in #3 via
    ALTER migrations on top of this 0001_initial.
    """
```

This is zero behavior change versus `auth.User` — it only reserves the migration path. #3 will:
1. Make `email` unique + required, set `USERNAME_FIELD = "email"`, blank `username`.
2. Add `external_ref = JSONField(default=dict)`.
3. Generate a single follow-up migration.

No other fields, no manager overrides, no admin registration here — all of that is #3's scope.

## 5b. Root URL reservations

`rcj_scoreboard/urls.py`:

```python
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", include(([], "api_v1"))),       # empty tuple = no patterns yet
    path("accounts/", include(([], "accounts"))),   # replaced by django_sesame.urls in #8
    path("t/<slug:slug>/", include("public.urls")), # public.urls: urlpatterns = []
    path("", include("core.urls")),                 # core.urls: urlpatterns = []
]
```

Five mount points reserved; no placeholder URL modules needed for the two externally-provided ones:

- `/admin/` — `django.contrib.admin` is always present; no reservation work.
- `/api/v1/` — **inline empty include** `([], "api_v1")`. #31 replaces it with `include("soccer.urls_api")` once DRF and the namespace convention land. If `soccer/urls_api.py` sets its own `app_name` that is not `"api_v1"`, use the two-tuple form: `include(("soccer.urls_api", "api_v1"), namespace="api_v1")`.
- `/accounts/` — **inline empty include**. #8 replaces with a project-owned `accounts/urls.py` that sets `app_name = "accounts"` and wires `sesame.views.LoginView` and friends directly. **Note:** `django-sesame` does NOT ship a `sesame.urls` module — any prior draft that said `include("django_sesame.urls", …)` was incorrect. The host project creates the URLconf and references `sesame.views` itself. See django-sesame's own docs for the view names to mount.
- `/t/<slug:slug>/` — **real include** of `public.urls`, which exists now with `urlpatterns = []`. #30 populates it.
- `""` (root) — **real include** of `core.urls`. #10 populates the tournament-dashboard landing page here.

Using inline tuple-includes for `/api/v1/` and `/accounts/` avoids committing empty stub `.py` files for modules that will be entirely replaced, while still locking the mount paths so `reverse()` calls and `@login_required` `LOGIN_URL` can already reference them.

## 6. Docker Compose (dev)

`compose.yml` at repo root. Three services:

- `web` — built from `Dockerfile`, runs `uv run manage.py runserver 0.0.0.0:8000`, mounts repo into `/app`, exposes `:8000`, sets `DATABASE_URL`, `EMAIL_*`, `DEBUG=1`, `depends_on: [db, mail]`.
- `db` — `postgres:16`, creds `rcj/rcj/rcj`, named volume `pgdata`, exposes `:5432` for host-side `psql`.
- `mail` — `maildev/maildev:2.2.1`, exposes `:1080` (UI) and `:1025` (SMTP).

Minor-pinning (`postgres:16`, `python:3.14-slim` below) is intentional for a dev compose file — we want patch updates without edits; digest-pinning waits for #37. `maildev` pins to patch because its `:latest` has historically been floaty.

Prod compose (gunicorn, Portainer webhook, healthcheck, non-root user, multi-stage build) is **#37**. This compose file is dev-only and uses `runserver` intentionally.

### 6.1 Dockerfile (dev)

`python:3.14-slim` base. Install `uv` via the **official image, pinned**, rather than the curl-to-bash installer:

```dockerfile
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /uvx /bin/
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen
COPY . .
CMD ["uv", "run", "manage.py", "runserver", "0.0.0.0:8000"]
```

This avoids the `curl`-installer path, avoids needing `ca-certificates`/`curl` in the base image, and gives a deterministic uv version. Non-root user is a production concern → #37.

## 7. `.env.example`

Commits safe dev defaults only:

```
DEBUG=1
DJANGO_SECRET_KEY=dev-unsafe-change-me
ALLOWED_HOSTS=localhost,127.0.0.1
DATABASE_URL=sqlite:///db.sqlite3
EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend
```

Real `.env` is gitignored (see §12).

## 8. Ruff

In `pyproject.toml`:

```toml
[tool.ruff]
line-length = 100
target-version = "py314"   # explicit; redundant with requires-python but clearer in isolation
extend-exclude = ["migrations"]

[tool.ruff.lint]
select = ["E", "F", "W", "I", "UP", "B", "SIM", "DJ", "RUF"]
ignore = ["E501"]  # formatter handles line length
```

Line-length 100 because Django identifiers trend long. `DJ` rules are worth having from day one. Deliberately **not** `ALL` — it invites blanket `noqa` pragmas, which the user's CLAUDE.md flags as a review smell.

## 9. Pre-commit

`.pre-commit-config.yaml`:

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

Hook IDs are `ruff-check` + `ruff-format` (current official IDs; legacy `ruff` is deprecated). `rev` pinned to immutable tags per pre-commit's own guidance.

## 10. Pytest placeholder

`pyproject.toml`:

```toml
[tool.pytest.ini_options]
DJANGO_SETTINGS_MODULE = "rcj_scoreboard.settings"
python_files = ["test_*.py"]
testpaths = ["tests", "core/tests", "soccer/tests", "public/tests"]
```

One placeholder test `tests/test_bootstrap.py`:

```python
def test_apps_registry_ready():
    from django.apps import apps
    assert apps.ready                       # Django fully initialized
    assert apps.is_installed("core")
    assert apps.is_installed("soccer")
    assert apps.is_installed("public")
```

This exercises the full Django bootstrap (settings + app registry + `django.setup()` via pytest-django), not just settings-module import. Full test harness (factory-boy, xdist, coverage thresholds, DB fixtures) is **issue #2**.

## 11. GitHub Actions CI

`.github/workflows/ci.yml`:

```yaml
name: ci
on: [push, pull_request]
jobs:
  lint-and-test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
        with:
          python-version: "3.14"
      - run: uv sync --frozen
      - run: uv run ruff check .
      - run: uv run ruff format --check .
      - run: uv run pytest
```

One job, Python 3.14 only, no Postgres service (placeholder test uses SQLite). Multi-version matrix and Postgres service arrive with the first issue that actually needs them (#2).

## 12. `.gitignore` additions

Append to existing `.gitignore`:

```
.venv/
__pycache__/
*.pyc
db.sqlite3
staticfiles/
.env
.ruff_cache/
.pytest_cache/
```

(`.mypy_cache/` intentionally omitted — mypy not yet installed.)

## 13. Acceptance-criteria mapping

Issue #1's body is edited in lockstep with this design to reflect the deviations in §2. The resulting checklist:

- [ ] **`uv sync` succeeds on Python 3.14** → §4.
- [ ] **Django 6 project `rcj_scoreboard` boots with `docker compose up` (web + Postgres + mail)** → §6.
- [ ] **`ruff check` + `ruff format --check` pass** → §8 config, §11 CI enforces.
- [ ] **Pre-commit enforces ruff** → §9.
- [ ] **GitHub Actions CI runs ruff + placeholder test** → §10 + §11.
- [ ] **`.env.example` checked in; real `.env` gitignored** → §7 + §12.
- [ ] **Root URL mounts settled: `/admin/`, `/api/v1/`, `/accounts/`, `/t/<slug>/`, `""`** per §5b (inline empty includes for the first two, empty `urlpatterns = []` in `public.urls` / `core.urls` for the last two).
- [ ] **`AUTH_USER_MODEL = "core.User"` reserved** via a minimal `User(AbstractUser)` stub and its `0001_initial` migration (see §5a).

## 14. Out of scope (enforced)

- No models in any app, **except** the `core.User(AbstractUser)` stub reserving `AUTH_USER_MODEL` (§5a). No fields, no manager, no admin — the real User work is #3.
- No business URL patterns — §5b reserves the five mount points (`/admin/`, `/api/v1/`, `/accounts/`, `/t/<slug>/`, `""`) but inside each included module `urlpatterns = []` until a subsequent issue populates it.
- No views, templates, or static assets — empty dirs only.
- No DRF, no django-sesame, no django-auditlog, no django-bootstrap5, no django-htmx, no gunicorn, no uvicorn, no python-json-logger.
- No mypy / django-stubs config (arrives with the first model, likely #3).
- No production Dockerfile / WhiteNoise compression / manifest storage.
- No Postgres in CI.
- No coverage thresholds, no factory-boy, no xdist, no fixtures.
- No healthcheck endpoint (`/healthz/` belongs to #37).
- No structured JSON logging (belongs to #37).

## 15. Follow-ups this unblocks

Per issue #1's "Blocks" list: #3 (User model), #31 (API base setup), #37 (production deploy stack). Indirectly unblocks every other Phase-1 item since they all `import` Django settings and rely on the dev environment.
