#!/usr/bin/env bash
# Back up a CI test database, restore the dump into a new one and compare them. Needs the
# PostgreSQL 16 tools and the PG* variables that ci-postgres sets on the CI runner.
set -euo pipefail
: "${PGHOST:?Run after ci-postgres start and the CI test databases}"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
source_db=test_rcj_scoreboard_ci_gw0
target_db=backup_smoke
mkdir -p "$tmp/uploads/badges/1"
head -c 4096 /dev/urandom > "$tmp/uploads/badges/1/artwork.png"
DEBUG=1 BACKUP_S3_BUCKET="" DATABASE_URL="${DATABASE_URL%/*}/$source_db" \
    uv run --frozen python manage.py backup_nightly --directory "$tmp" --media-root "$tmp/uploads"
cmp "$tmp/uploads/badges/1/artwork.png" "$tmp"/rcj-daily-*.media/badges/1/artwork.png
PGDATABASE="$target_db" scripts/restore.sh "$tmp"/rcj-daily-*.dump
migrations() {
    psql -d "$1" -Atc 'SELECT count(*) FROM django_migrations'
}
expected=$(migrations "$source_db")
actual=$(migrations "$target_db")
test "$actual" -gt 0
test "$actual" = "$expected"
echo "Verified $actual migration records in $target_db and the media snapshot"
