# syntax=docker/dockerfile:1
# Production image; compose.yml overrides `command:` with runserver for dev.

FROM python:3.14-slim-trixie AS builder

# Exact uv pin so rebuilds resolve the same binary.
COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /uvx /bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

WORKDIR /app

# --locked: a stale uv.lock aborts the build instead of installing an old set.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --extra backups

FROM python:3.14-slim-trixie

ENV PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# /data/media is the MEDIA_ROOT volume mount; owned here so a fresh volume is writable.
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 liblz4-1 libzstd1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app && useradd --system --gid app --home-dir /app app \
    && mkdir -p /data/media /backups && chown -R app:app /data/media /backups

# Match the stack's PostgreSQL major. Trixie's default pg_restore 17 sets
# transaction_timeout, which PostgreSQL 16 refuses.
COPY --from=postgres:16-trixie /usr/lib/postgresql/16/bin/pg_dump \
    /usr/lib/postgresql/16/bin/createdb /usr/lib/postgresql/16/bin/pg_restore /usr/local/bin/

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --chown=app:app . .

# DEBUG=0 selects the manifest storage; the placeholders only satisfy the settings
# tripwires (ALLOW_PER_PROCESS_CACHE waives the shared-cache one for this command only;
# runtime containers get CACHE_URL from compose). Runs against throwaway SQLite, so
# AppConfig.ready() must never hit the DB.
RUN DEBUG=0 DJANGO_SECRET_KEY=build-placeholder ALLOWED_HOSTS=build.invalid \
    ALLOW_PER_PROCESS_CACHE=1 \
    sh -c "python manage.py translations compile && python manage.py collectstatic --noinput" \
    && chown -R app:app /app/staticfiles

USER app

EXPOSE 8000

# scripts/start-web.sh wraps this with migrations in the compose stack.
# sh -c only to expand GUNICORN_WORKERS (as start-web.sh does); exec keeps gunicorn PID 1.
# --no-control-socket: its default path under /app is not writable by `app`.
CMD ["sh", "-c", "exec gunicorn --bind :8000 --workers ${GUNICORN_WORKERS:-2} --no-control-socket rcj_scoreboard.wsgi"]
