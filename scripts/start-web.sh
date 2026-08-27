#!/usr/bin/env bash
set -euo pipefail

# Production web entrypoint (issue #37): wait for the DB, run
# migrations, then exec gunicorn. Used by docker-compose.portainer.yml;
# the image's bare CMD (gunicorn only) stays useful for one-off
# containers that must not migrate.

# Record the deployed commit for the "what's live" banner. Portainer CE
# deletes .git after cloning and the slim image has no git binary, so we
# ask the Portainer API for this stack's commit and hand it to gunicorn
# via the environment (read by core.context_processors.deployed_commit).
# Best-effort: any failure just leaves the banner hidden, never blocks
# boot.
if [ -n "${PORTAINER_URL:-}" ] && [ -n "${PORTAINER_API_KEY:-}" ] && [ -n "${PORTAINER_STACK_ID:-}" ]; then
  export GIT_COMMIT="$(python -c "
import urllib.request, json, os
url = os.environ['PORTAINER_URL'].rstrip('/') + '/api/stacks/' + os.environ['PORTAINER_STACK_ID']
req = urllib.request.Request(url, headers={'X-API-Key': os.environ['PORTAINER_API_KEY']})
print(json.load(urllib.request.urlopen(req, timeout=5)).get('GitConfig', {}).get('ConfigHash', ''))
" 2>/dev/null || true)"
fi

# Raw-TCP DB readiness fallback in case the Compose depends_on
# service_healthy condition is not honoured (older Compose). 15 retries
# (30s) covers a fresh PostgreSQL initdb on a new volume.
DB_WAIT_HOST="${DB_WAIT_HOST:-db}"
DB_WAIT_PORT="${DB_WAIT_PORT:-5432}"
db_ready=0
for i in $(seq 1 15); do
  if python -c "import socket; socket.create_connection(('${DB_WAIT_HOST}', ${DB_WAIT_PORT}), timeout=2).close()" 2>/dev/null; then
    db_ready=1
    break
  fi
  echo "Waiting for database at ${DB_WAIT_HOST}:${DB_WAIT_PORT} (attempt $i/15)..." >&2
  sleep 2
done
if [ "$db_ready" -eq 0 ]; then
  echo "ERROR: Database at ${DB_WAIT_HOST}:${DB_WAIT_PORT} not reachable after 30s" >&2
  exit 1
fi

python manage.py migrate --noinput
# Rate-limit counters live in the CACHE_URL backend; with the default
# dbcache:// this creates its table. Idempotent: no-ops when the table
# exists or when no database cache is configured.
python manage.py createcachetable
# --no-control-socket: gunicorn 26 otherwise opens a control socket at
# $PWD/.gunicorn/gunicorn.ctl, but /app is root-owned and the container
# runs as the non-root `app` user, so the bind fails with EACCES on
# every boot. We don't use the runtime control interface, so disable it.
exec gunicorn --bind :8000 --workers "${GUNICORN_WORKERS:-2}" --timeout 120 \
  --no-control-socket rcj_scoreboard.wsgi
