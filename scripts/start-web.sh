#!/usr/bin/env bash
set -euo pipefail

# Production entrypoint: wait for the DB, migrate, exec gunicorn. The image's bare
# CMD stays migration-free for one-off containers.

# 15 x 2s covers a fresh PostgreSQL initdb on a new volume.
DB_WAIT_HOST="${DB_WAIT_HOST:-db}"
DB_WAIT_PORT="${DB_WAIT_PORT:-5432}"
for i in $(seq 1 15); do
  if python -c "import socket; socket.create_connection(('${DB_WAIT_HOST}', ${DB_WAIT_PORT}), timeout=2).close()" 2>/dev/null; then
    break
  fi
  if [ "$i" -eq 15 ]; then
    echo "ERROR: Database at ${DB_WAIT_HOST}:${DB_WAIT_PORT} not reachable after 15 attempts" >&2
    exit 1
  fi
  echo "Waiting for database at ${DB_WAIT_HOST}:${DB_WAIT_PORT} (attempt $i/15)..." >&2
  sleep 2
done

python manage.py migrate --noinput
# Creates the CACHE_URL table for dbcache:// (rate-limit counters); idempotent, no-op otherwise.
python manage.py createcachetable

# Portainer CE deletes .git and the image has no git, so ask the Portainer API for
# the deployed commit (read by core.web.context_processors). Best-effort only. Asked last:
# Portainer stores the new commit shortly after it starts this container, and until then
# it answers with the previous one.
if [ -n "${PORTAINER_URL:-}" ] && [ -n "${PORTAINER_API_KEY:-}" ] && [ -n "${PORTAINER_STACK_ID:-}" ]; then
  export GIT_COMMIT="$(python -c "
import urllib.request, json, os
url = os.environ['PORTAINER_URL'].rstrip('/') + '/api/stacks/' + os.environ['PORTAINER_STACK_ID']
req = urllib.request.Request(url, headers={'X-API-Key': os.environ['PORTAINER_API_KEY']})
print(json.load(urllib.request.urlopen(req, timeout=5)).get('GitConfig', {}).get('ConfigHash', ''))
" 2>/dev/null || true)"
fi

# --no-control-socket: its default path under /app is not writable by `app`.
exec gunicorn --bind :8000 --workers "${GUNICORN_WORKERS:-2}" --timeout 120 \
  --no-control-socket rcj_scoreboard.wsgi
