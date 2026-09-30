#!/usr/bin/env bash
set -euo pipefail

# Postgres (+ media) backups for the Portainer stack's `backup` service; see
# docs/deploy.md. Connection comes from the standard libpq env (PGHOST, PGUSER,
# PGPASSWORD, PGDATABASE). Usage:
#   backup.sh loop             hourly scheduler (the service's command)
#   backup.sh tick HOUR        what the scheduler does at UTC hour HOUR
#   backup.sh run daily|hourly one dump now, then prune
#   backup.sh hourly-enabled   exit 0 if hourly dumps are on right now

BACKUP_DIR="${BACKUP_DIR:-/backups}"
# Empty skips the media archive.
MEDIA_DIR="${MEDIA_DIR:-}"
BACKUP_NIGHTLY_HOUR="${BACKUP_NIGHTLY_HOUR:-3}"
# on | off | auto (auto = a tournament runs within BACKUP_WINDOW_DAYS of today).
BACKUP_HOURLY="${BACKUP_HOURLY:-auto}"
BACKUP_WINDOW_DAYS="${BACKUP_WINDOW_DAYS:-1}"
BACKUP_KEEP_DAILY="${BACKUP_KEEP_DAILY:-30}"
BACKUP_KEEP_MONTHLY="${BACKUP_KEEP_MONTHLY:-12}"
BACKUP_KEEP_HOURLY="${BACKUP_KEEP_HOURLY:-72}"
BACKUP_KEEP_MEDIA="${BACKUP_KEEP_MEDIA:-7}"

log() { echo "backup: $*" >&2; }

# Timestamped names sort chronologically, so "newest" is simply "last".
prune() {
  local dir="$1" keep="$2" old
  [ -d "$dir" ] || return 0
  # Names are generated here and never contain whitespace.
  for old in $(find "$dir" -maxdepth 1 -type f ! -name '*.partial' | sort -r | tail -n +"$((keep + 1))"); do
    log "pruning $old"
    rm -f "$old"
  done
}

run() {
  local kind="$1" stamp name dir
  case "$kind" in
    daily | hourly) ;;
    *)
      log "unknown kind '$kind' (expected daily or hourly)"
      return 2
      ;;
  esac
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  name="${PGDATABASE}-${stamp}.dump"
  dir="$BACKUP_DIR/$kind"
  mkdir -p "$dir"
  # Left behind only if the container was killed mid-dump.
  rm -f "$dir"/*.partial

  # Write to .partial and rename, so a crash never leaves a truncated .dump.
  if ! pg_dump -Fc -f "$dir/$name.partial"; then
    rm -f "$dir/$name.partial"
    log "pg_dump failed; keeping existing $kind dumps"
    return 1
  fi
  mv "$dir/$name.partial" "$dir/$name"
  log "wrote $dir/$name"

  if [ "$kind" = hourly ]; then
    prune "$dir" "$BACKUP_KEEP_HOURLY"
    return 0
  fi
  prune "$dir" "$BACKUP_KEEP_DAILY"
  # The month's first daily dump doubles as its monthly (hard link, no extra space).
  mkdir -p "$BACKUP_DIR/monthly"
  if ! compgen -G "$BACKUP_DIR/monthly/${PGDATABASE}-${stamp:0:6}*.dump" >/dev/null; then
    ln "$dir/$name" "$BACKUP_DIR/monthly/$name"
    log "kept $name as the monthly dump"
  fi
  prune "$BACKUP_DIR/monthly" "$BACKUP_KEEP_MONTHLY"
  [ -z "$MEDIA_DIR" ] || archive_media "$stamp"
}

# Robot photos are already-compressed JPEGs, so a plain tar is enough.
archive_media() {
  local dir="$BACKUP_DIR/media" name="media-$1.tar"
  mkdir -p "$dir"
  if ! tar --numeric-owner -cf "$dir/$name.partial" -C "$MEDIA_DIR" .; then
    rm -f "$dir/$name.partial"
    log "media archive failed"
    return 1
  fi
  mv "$dir/$name.partial" "$dir/$name"
  log "wrote $dir/$name"
  prune "$dir" "$BACKUP_KEEP_MEDIA"
}

hourly_enabled() {
  case "$BACKUP_HOURLY" in
    on) return 0 ;;
    off) return 1 ;;
    auto)
      case "$BACKUP_WINDOW_DAYS" in
        '' | *[!0-9]*)
          log "BACKUP_WINDOW_DAYS must be a whole number of days (got '$BACKUP_WINDOW_DAYS')"
          return 1
          ;;
      esac
      # Missing table (fresh DB) or unreachable DB just means "no window".
      [ "$(psql -XtAc "SELECT EXISTS (SELECT 1 FROM core_tournament
            WHERE CURRENT_DATE BETWEEN start_date - ${BACKUP_WINDOW_DAYS}
                                   AND end_date + ${BACKUP_WINDOW_DAYS})" 2>/dev/null)" = t ]
      ;;
    *)
      log "BACKUP_HOURLY must be on, off or auto (got '$BACKUP_HOURLY')"
      return 1
      ;;
  esac
}

tick() {
  # 10# so "08"/"09" are not read as octal.
  if [ "$((10#$1))" -eq "$((10#$BACKUP_NIGHTLY_HOUR))" ]; then
    run daily
  elif hourly_enabled; then
    run hourly
  fi
}

loop() {
  # As PID 1 bash ignores SIGTERM unless trapped; `sleep & wait` lets the trap fire.
  trap 'exit 0' TERM INT
  log "waiting for the database"
  until pg_isready -q; do
    sleep 2 &
    wait $!
  done
  # A (re)deploy should not leave the stack without a dump until the next night.
  if [ -z "$(find "$BACKUP_DIR/daily" -name '*.dump' -mmin -1440 2>/dev/null)" ]; then
    run daily || true
  fi
  while true; do
    sleep "$((3600 - $(date -u +%s) % 3600))" &
    wait $!
    # A failed dump is logged; the next hour tries again.
    tick "$(date -u +%H)" || true
  done
}

case "${1:-}" in
  loop) loop ;;
  tick) tick "$2" ;;
  run) run "$2" ;;
  hourly-enabled) hourly_enabled ;;
  *)
    echo "usage: $0 loop | tick HOUR | run daily|hourly | hourly-enabled" >&2
    exit 2
    ;;
esac
