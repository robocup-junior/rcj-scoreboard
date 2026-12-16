#!/bin/sh
# Restore a trusted backup to a NEW database. See docs/runbook-restore.md.
set -eu
if [ "$#" -ne 1 ] || [ ! -r "$1" ]; then
    echo "Usage: PGDATABASE=new_database scripts/restore.sh path/to/backup.dump" >&2
    exit 2
fi
: "${PGDATABASE:?Set PGDATABASE to a new database name}"
case "$PGDATABASE" in
    *[!a-zA-Z0-9_]*) echo "Use letters, digits and underscores for PGDATABASE." >&2; exit 2 ;;
esac
pg_restore --list -- "$1" >/dev/null
# createdb refuses an existing name. Do not drop or clean any database.
createdb --no-password --template=template0 -- "$PGDATABASE"
pg_restore --no-password --single-transaction --no-owner --no-acl --dbname="$PGDATABASE" -- "$1"
echo "Restored $PGDATABASE"
