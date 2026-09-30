#!/usr/bin/env bash
set -euo pipefail

# Restore a scripts/backup.sh dump; see "Restoring from a backup" in docs/deploy.md.
# Connection comes from the standard libpq env (PGHOST, PGUSER, PGPASSWORD). Usage:
#   restore.sh verify DUMP       load DUMP into a scratch database, report, drop it
#   restore.sh restore DUMP DB   replace database DB with the contents of DUMP
# Both load into a scratch database first, so a bad dump never touches DB.

log() { echo "restore: $*" >&2; }

# Hide dropdb --if-exists "does not exist, skipping" notices.
export PGOPTIONS="${PGOPTIONS:-} -c client_min_messages=warning"

# Owner/ACLs are dropped so a dump restores under whichever role runs this.
load_scratch() {
  local dump="$1" scratch="$2"
  pg_restore --list "$dump" >/dev/null
  dropdb --if-exists --force --maintenance-db=postgres "$scratch"
  createdb --maintenance-db=postgres "$scratch"
  if ! pg_restore --no-owner --no-acl --exit-on-error --single-transaction \
    -d "$scratch" "$dump"; then
    dropdb --if-exists --force --maintenance-db=postgres "$scratch"
    log "pg_restore failed; $scratch dropped"
    return 1
  fi
}

report() {
  psql -XtA -d "$1" -c "SELECT 'tables: ' || count(*) FROM pg_tables WHERE schemaname = 'public'" \
    -c "SELECT 'migrations: ' || count(*) FROM django_migrations" \
    -c "SELECT 'tournaments: ' || count(*) FROM core_tournament"
}

verify() {
  local dump="$1"
  SCRATCH="restore_check_$$"
  trap 'dropdb --if-exists --force --maintenance-db=postgres "$SCRATCH"' EXIT
  load_scratch "$dump" "$SCRATCH"
  report "$SCRATCH"
  log "OK: $dump restores cleanly"
}

restore() {
  local dump="$1" target="$2"
  # Not derived from $target: a long name plus a suffix could truncate back to $target.
  # Globals, as the EXIT traps may fire after this function has returned.
  SCRATCH="restore_new_$$" TARGET="$target"
  trap 'dropdb --if-exists --force --maintenance-db=postgres "$SCRATCH"' EXIT
  load_scratch "$dump" "$SCRATCH"
  # From here the scratch database may hold the only copy: never drop it.
  trap 'log "restore did not finish; the restored data is in database $SCRATCH (if $TARGET is gone, rename it to $TARGET by hand)"' EXIT
  log "replacing database $target"
  dropdb --if-exists --force --maintenance-db=postgres "$target"
  psql -X -d postgres -v ON_ERROR_STOP=1 -c "ALTER DATABASE \"$SCRATCH\" RENAME TO \"$target\""
  trap - EXIT
  report "$target"
  log "restored $dump into $target"
}

usage() {
  echo "usage: $0 verify DUMP | restore DUMP DB" >&2
  exit 2
}

# Plain calls (not `cmd && fn`): errexit is suspended inside functions run in a list.
case "${1:-}:$#" in
  verify:2) verify "$2" ;;
  restore:3) restore "$2" "$3" ;;
  *) usage ;;
esac
