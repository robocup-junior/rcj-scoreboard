#!/usr/bin/env bash
set -euo pipefail

# Production entrypoint: wait for the DB, migrate, exec gunicorn. The image's bare
# CMD stays migration-free for one-off containers.

# Portainer CE deletes .git and the image has no git, so ask the Portainer API for
# the deployed commit (read by core.context_processors). Best-effort only.
if [ -n "${PORTAINER_URL:-}" ] && [ -n "${PORTAINER_API_KEY:-}" ] && [ -n "${PORTAINER_STACK_ID:-}" ]; then
  export GIT_COMMIT="$(python -c "
import urllib.request, json, os
url = os.environ['PORTAINER_URL'].rstrip('/') + '/api/stacks/' + os.environ['PORTAINER_STACK_ID']
req = urllib.request.Request(url, headers={'X-API-Key': os.environ['PORTAINER_API_KEY']})
print(json.load(urllib.request.urlopen(req, timeout=5)).get('GitConfig', {}).get('ConfigHash', ''))
" 2>/dev/null || true)"
fi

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

# Catch-up for robot photos, run after migrate in one background job and never blocking
# startup: a failure is logged and the web server starts anyway. The thumbnail backfill only
# queries photos with no thumbnail, so it is cheap when there is nothing to do. The
# metadata strip reads every original, so it runs once: it leaves a marker file on the
# media volume only after it succeeded, and later starts skip it. Delete the marker (or bump
# the version in its name) to run it again. Both take long on a first deploy over many
# photos, hence the background.
(
  python manage.py backfill_robot_photo_thumbnails && echo "maintenance: backfill_robot_photo_thumbnails ok" >&2 \
    || echo "WARNING: maintenance step backfill_robot_photo_thumbnails failed; web server continues" >&2

  PHOTO_STRIP_MARKER="${MEDIA_ROOT:-/data/media}/.photo-metadata-stripped-v1"
  if [ -e "$PHOTO_STRIP_MARKER" ]; then
    echo "maintenance: strip_robot_photo_metadata already done (marker present), skipping" >&2
  elif python manage.py strip_robot_photo_metadata; then
    if touch "$PHOTO_STRIP_MARKER"; then
      echo "maintenance: strip_robot_photo_metadata ok, marker written" >&2
    else
      echo "WARNING: strip_robot_photo_metadata ok but the marker $PHOTO_STRIP_MARKER could not be written; it will run again on the next start" >&2
    fi
  else
    echo "WARNING: maintenance step strip_robot_photo_metadata failed (no marker, retried on the next start); web server continues" >&2
  fi
) &

# --no-control-socket: its default path under /app is not writable by `app`.
exec gunicorn --bind :8000 --workers "${GUNICORN_WORKERS:-2}" --timeout 120 \
  --no-control-socket rcj_scoreboard.wsgi
