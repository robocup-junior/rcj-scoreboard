#!/usr/bin/env bash
# CI's runner has Docker, while its throwaway postgres:16 container has the matching tools.
set -euo pipefail
: "${PG_CONTAINER:?Run after the CI test databases are ready}"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cat > "$tmp/pg_dump" <<'DUMP'
#!/bin/sh
exec docker exec -e PGPASSWORD "$PG_CONTAINER" pg_dump "$@"
DUMP
chmod +x "$tmp/pg_dump"
source_db=test_rcj_scoreboard_ci_gw0
target_db=backup_smoke
mkdir -p "$tmp/uploads/badges/1"
head -c 4096 /dev/urandom > "$tmp/uploads/badges/1/artwork.png"
PATH="$tmp:$PATH" DEBUG=1 BACKUP_S3_BUCKET="" DATABASE_URL="${DATABASE_URL%/*}/$source_db" \
    uv run --frozen python manage.py backup_nightly --directory "$tmp" --media-root "$tmp/uploads"
cmp "$tmp/uploads/badges/1/artwork.png" "$tmp"/rcj-daily-*.media/badges/1/artwork.png
docker cp "$tmp"/rcj-daily-*.dump "$PG_CONTAINER:/tmp/test.dump"
docker cp scripts/restore.sh "$PG_CONTAINER:/tmp/restore.sh"
docker exec -e PGUSER=postgres -e PGDATABASE="$target_db" "$PG_CONTAINER" \
    /tmp/restore.sh /tmp/test.dump
migrations() {
    docker exec "$PG_CONTAINER" psql -U postgres -d "$1" -Atc 'SELECT count(*) FROM django_migrations'
}
expected=$(migrations "$source_db")
actual=$(migrations "$target_db")
test "$actual" -gt 0
test "$actual" = "$expected"
echo "Verified $actual migration records in $target_db and the media snapshot"
