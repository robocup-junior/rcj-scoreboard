# syntax=docker/dockerfile:1
# Production image (issue #37). The dev workflow overrides `command:`
# in compose.yml (runserver + bind mount); this image's own CMD is the
# production gunicorn server.

# --- builder: resolve and install dependencies into /opt/venv ----------
FROM python:3.14-slim AS builder

# Pinned to an exact uv patch so two image rebuilds at different times
# resolve to the same uv binary. Keep in lockstep with CI if CI ever
# pins one.
COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /uvx /bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

WORKDIR /app

# `--locked` (not `--frozen`): a stale uv.lock vs pyproject.toml aborts
# the build instead of silently installing the previous resolved set.
# `--no-dev`: pytest/ruff/factory-boy have no place in production.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

# --- runtime ------------------------------------------------------------
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# Non-root runtime user. /data/media is the expected MEDIA_ROOT volume
# mount point — created and owned here so a fresh volume is writable.
RUN groupadd --system app && useradd --system --gid app --home-dir /app app \
    && mkdir -p /data/media && chown -R app:app /data/media

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --chown=app:app . .

# Pre-build static files so collectstatic is not on the startup critical
# path. DEBUG must be off so STORAGES picks WhiteNoise's compressed
# manifest backend; the placeholder SECRET_KEY/ALLOWED_HOSTS exist only
# to satisfy the production-safety tripwires in settings.py —
# collectstatic hashes file contents, no secret or host ever matters.
# ALLOW_PER_PROCESS_CACHE is the same kind of placeholder: it waives the
# shared-cache tripwire for this one command, which never touches the
# cache. The runtime containers do NOT set it — they get CACHE_URL from
# the compose file instead.
# WARNING: runs against a throwaway SQLite default (no DATABASE_URL);
# if any AppConfig.ready() ever hits the database this step will break.
RUN DEBUG=0 DJANGO_SECRET_KEY=build-placeholder ALLOWED_HOSTS=build.invalid \
    ALLOW_PER_PROCESS_CACHE=1 \
    python manage.py collectstatic --noinput \
    && chown -R app:app /app/staticfiles

USER app

EXPOSE 8000

# Workers=2 matches the rcj-slot-manager house style; override via the
# stack's command if the host has cores to spare. The entrypoint script
# (scripts/start-web.sh) wraps this with migrations in the compose stack.
# --no-control-socket: the default control socket path ($PWD/.gunicorn)
# is not writable by the non-root `app` user (see scripts/start-web.sh).
CMD ["gunicorn", "--bind", ":8000", "--workers", "2", "--no-control-socket", "rcj_scoreboard.wsgi"]
