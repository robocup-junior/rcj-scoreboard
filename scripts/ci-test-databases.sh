#!/usr/bin/env bash
# Migrate one test database and copy it for every other xdist worker; pytest's --reuse-db
# (addopts) then finds each worker's database ready (pytest-django names them
# test_<NAME>_gw<N>). Six workers migrating side by side took ~1 min each on a busy host.
# Run by ci.yml and sweeps.yml after `ci-postgres start rcj_scoreboard_ci`, which sets
# DATABASE_URL and PG*. Exports WORKERS, the number of databases, to the next steps.
set -euo pipefail

WORKERS="${PYTEST_XDIST_AUTO_NUM_WORKERS:-$(nproc)}"  # set by the runner
echo "WORKERS=$WORKERS" >> "$GITHUB_ENV"
psql -d rcj_scoreboard_ci -qc "CREATE DATABASE test_rcj_scoreboard_ci_gw0"
DATABASE_URL="${DATABASE_URL%/*}/test_rcj_scoreboard_ci_gw0" \
  DJANGO_SECRET_KEY=ci-not-a-real-secret-key DEBUG=1 \
  uv run python manage.py migrate --noinput -v0
for i in $(seq 1 $((WORKERS - 1))); do
  psql -d rcj_scoreboard_ci -qc \
    "CREATE DATABASE test_rcj_scoreboard_ci_gw$i TEMPLATE test_rcj_scoreboard_ci_gw0"
done
