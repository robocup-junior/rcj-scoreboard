# Issue #1 — Project scaffolding design

**Status:** draft, awaiting review
**Date:** 2026-04-15
**Owner:** @mrshu
**Tracks:** [#1 — Project scaffolding](../../../../../issues/1)
**Parent spec:** [2026-04-15-rcj-scoreboard-design.md](./2026-04-15-rcj-scoreboard-design.md) (§4 Architecture, §15 Deployment)

---

## 1. Goal

Bootstrap the greenfield repository so every downstream issue has a working Django project, dev tooling, Docker-based dev environment, and CI in place. **No models, no views, no business logic.** Only scaffolding.

## 2. Deviations from the parent spec

Conscious upgrades over the parent spec's stated minimums:

| Area | Parent spec | This design | Reason |
|---|---|---|---|
| Package manager | Poetry | **uv** | User preference; fewer moving parts, fast resolver, native lockfile. |
| Python floor | 3.11+ | **3.14 only** | Local dev box runs 3.14.2; Django 6.0.x supports it; greenfield has no migration cost. |
| Django | 5.0+ | **6.0.x** | Latest stable; supports Python 3.14. |

All other spec decisions (app layout, third-party dependency list, deployment shape) are honored.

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
│   ├── urls.py                # placeholders for /, /admin/
│   ├── wsgi.py
│   └── asgi.py
├── core/                      # empty app skeleton
│   ├── __init__.py
│   ├── apps.py                # CoreConfig
│   ├── migrations/__init__.py
│   └── tests/__init__.py
├── soccer/                    # same shape as core/
├── public/                    # same shape as core/
├── tests/
│   └── test_sanity.py         # placeholder: "django imports & settings load"
├── compose.yml                # dev only (web + db + mail)
├── Dockerfile                 # dev image (prod Dockerfile deferred to #37)
├── .env.example
├── .gitignore                 # extend existing
├── .pre-commit-config.yaml
└── .github/workflows/ci.yml
```

Three empty Django apps are created up-front (`core/`, `soccer/`, `public/`) so downstream model/view issues don't each have to edit `INSTALLED_APPS`. Each app has `apps.py`, empty `models.py`/`views.py` (placeholder so pytest import works), `migrations/__init__.py`, and `tests/__init__.py`. No URLs wired yet.

## 4. `pyproject.toml`

### 4.1 Runtime dependencies

Only what the scaffolding itself needs — everything else arrives with its own issue.

- `django ~= 6.0`
- `psycopg[binary] ~= 3.2` (Postgres driver; binary is fine for dev, #37 can swap to `psycopg[c]` in prod)
- `django-environ`
- `whitenoise`
- `python-json-logger`

### 4.2 Dev dependencies (`[dependency-groups].dev`)

- `ruff`
- `pre-commit`
- `pytest`, `pytest-django`
- `mypy`, `django-stubs`

Full pytest plugins (xdist, testmon, env, factory-boy) land with issue #2.

### 4.3 Python pin

```toml
[project]
requires-python = ">=3.14"
```

`.python-version` contains `3.14` so `uv sync` picks the right interpreter.

## 5. `settings.py`

Env-driven via `django-environ`. Key policies:

- `SECRET_KEY` — read from env, with a dev-unsafe default (`"dev-unsafe-change-me"`). Prod deployments (issue #37) must set `DJANGO_SECRET_KEY` explicitly; no startup enforcement in v1 scaffolding.
- `DEBUG` — env-gated, default `False`.
- `DATABASES["default"]` — parsed from `DATABASE_URL`, **default SQLite** (`sqlite:///db.sqlite3`). Docker compose sets `DATABASE_URL=postgres://…`.
  - This satisfies both parent-spec §4.2 ("SQLite for local dev") and issue #1 acceptance ("`docker compose up` → web + Postgres + mail").
- `INSTALLED_APPS` — django contrib + `core`/`soccer`/`public` via `AppConfig` paths.
- Middleware order — `SecurityMiddleware`, then `WhiteNoiseMiddleware`, then the rest of Django defaults.
- `STATIC_ROOT = BASE_DIR / "staticfiles"`, `STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"`.
- `TIME_ZONE = "UTC"`, `USE_TZ = True`.
- Email backend env-driven: `console` default, `smtp` in compose (pointing at maildev).
- Logging dict: stdout, `python-json-logger` JSON formatter when `DEBUG=False`, human formatter otherwise.

## 6. Docker Compose (dev)

`compose.yml` at repo root. Three services:

- `web` — built from `Dockerfile`, runs `uv run manage.py runserver 0.0.0.0:8000`, mounts repo into `/app`, exposes `:8000`, sets `DATABASE_URL`, `EMAIL_*`, `DEBUG=1`, `depends_on: [db, mail]`.
- `db` — `postgres:16`, creds `rcj/rcj/rcj`, named volume `pgdata`, exposes `:5432` for host-side `psql`.
- `mail` — `maildev/maildev`, exposes `:1080` (UI) and `:1025` (SMTP).

Prod compose (gunicorn, Portainer webhook, healthcheck, non-root user, multi-stage build) is **issue #37**. This compose file is dev-only and uses `runserver` intentionally.

### 6.1 Dockerfile (dev)

`python:3.14-slim` base. Install `uv` via the official installer. `WORKDIR /app`. Copy `pyproject.toml` + `uv.lock`, run `uv sync --frozen`. Copy source. Default `CMD` = `uv run manage.py runserver 0.0.0.0:8000`. Non-root user is a production concern → #37.

## 7. `.env.example`

Commits safe dev defaults only:

```
DEBUG=1
DJANGO_SECRET_KEY=dev-unsafe-change-me
ALLOWED_HOSTS=localhost,127.0.0.1
DATABASE_URL=sqlite:///db.sqlite3
EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend
```

Real `.env` is gitignored (already in `.gitignore` — verify).

## 8. Ruff

In `pyproject.toml`:

```toml
[tool.ruff]
line-length = 100
target-version = "py314"
extend-exclude = ["migrations"]

[tool.ruff.lint]
select = ["E", "F", "W", "I", "UP", "B", "SIM", "DJ", "RUF"]
ignore = ["E501"]  # formatter handles line length
```

Line-length 100 because Django identifiers trend long. `DJ` rules are worth having from day one. Deliberately **not** `ALL` — it invites blanket `noqa` pragmas, which the user's CLAUDE.md flags as a review smell.

## 9. Pre-commit

`.pre-commit-config.yaml`:

- `astral-sh/ruff-pre-commit` → `ruff` (with `--fix`), `ruff-format`
- `pre-commit/pre-commit-hooks` → `trailing-whitespace`, `end-of-file-fixer`, `check-yaml`, `check-added-large-files`

No mypy hook — spec §4.2 says types are "best-effort, not blocking."

## 10. Mypy

Configured but not enforced in CI.

```toml
[tool.mypy]
plugins = ["mypy_django_plugin.main"]
ignore_missing_imports = true

[tool.django-stubs]
django_settings_module = "rcj_scoreboard.settings"
```

## 11. Pytest placeholder

`pyproject.toml`:

```toml
[tool.pytest.ini_options]
DJANGO_SETTINGS_MODULE = "rcj_scoreboard.settings"
python_files = ["test_*.py"]
testpaths = ["tests", "core/tests", "soccer/tests", "public/tests"]
```

One placeholder test `tests/test_sanity.py`:

```python
def test_settings_load():
    from django.conf import settings
    assert settings.INSTALLED_APPS
```

This proves Django boots, settings parse, and the app registry populates. Full test harness (factory-boy, xdist, coverage thresholds, DB fixtures) is **issue #2**.

## 12. GitHub Actions CI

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

## 13. `.gitignore` additions

Append to existing `.gitignore`:

```
.venv/
__pycache__/
*.pyc
db.sqlite3
staticfiles/
.env
.mypy_cache/
.ruff_cache/
.pytest_cache/
```

## 14. Acceptance-criteria mapping

Tracing each bullet from issue #1:

- [ ] **`poetry install` succeeds on Python 3.11+** → *replaced with* `uv sync` succeeds on Python 3.14.
- [ ] **Django 5 project boots with `docker compose up` (web + Postgres + mail)** → `compose.yml` §6 does exactly this (Django **6**, per deviations §2).
- [ ] **`ruff check` + `ruff format --check` pass** → §8 config, §12 CI enforces.
- [ ] **Pre-commit enforces ruff** → §9.
- [ ] **GitHub Actions CI runs ruff + placeholder test** → §12.
- [ ] **`.env.example` checked in; real `.env` gitignored** → §7 + §13.

## 15. Out of scope (enforced)

- No models in any app.
- No views, urls, templates beyond Django defaults.
- No DRF, no django-sesame, no django-auditlog, no django-bootstrap5, no django-htmx.
- No production Dockerfile / gunicorn / WhiteNoise compression config tuning.
- No Postgres in CI.
- No coverage thresholds, no factory-boy, no xdist, no fixtures.
- No healthcheck endpoint (`/healthz/` belongs to #37).

## 16. Follow-ups this unblocks

Per issue #1's "Blocks" list: #3 (User model), #31 (API base setup), #37 (production deploy stack). Indirectly unblocks every other Phase-1 item since they all `import` Django settings and rely on the dev environment.
