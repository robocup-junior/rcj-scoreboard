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
  for old in $(find "$dir" -maxdepth 1 -type f ! -name '*.partial' | sort -r | tail -n +"$((10#$keep + 1))"); do
    log "pruning $old"
    rm -f "$old"
  done
}

# Checked before any dump: prune with a count of 0 or less would delete every
# dump in the directory, including the one just written.
check_keep_counts() {
  local var value bad=0
  for var in BACKUP_KEEP_DAILY BACKUP_KEEP_MONTHLY BACKUP_KEEP_HOURLY BACKUP_KEEP_MEDIA; do
    value="${!var}"
    case "$value" in
      # A leading zero ("08") is rejected rather than guessed at.
      '' | *[!0-9]* | 0*)
        log "$var must be a whole number of at least 1, without leading zeros (got '$value')"
        bad=1
        ;;
    esac
  done
  return "$bad"
}

run() {
  local kind="$1" stamp name dir
  check_keep_counts || return 1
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

# Uploads (photos, PDFs, zips, videos) are mostly compressed already, so a
# plain tar is enough.
archive_media() {
  local dir="$BACKUP_DIR/media" name="media-$1.tar"
  mkdir -p "$dir"
  local rc=0
  tar --numeric-owner -cf "$dir/$name.partial" -C "$MEDIA_DIR" . || rc=$?
  # GNU tar exits 1 when a file changed while it was read (a file uploaded
  # mid-archive); only that file may be inconsistent, so keep the archive.
  if [ "$rc" -gt 1 ]; then
    rm -f "$dir/$name.partial"
    log "media archive failed"
    return 1
  fi
  [ "$rc" -eq 0 ] || log "some media files changed during the archive"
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
      local answer
      # psql's own error goes to the log. An unanswerable query must not
      # silently stop hourly dumps mid-tournament, so it errs towards "on".
      if ! answer="$(psql -XtAc "SELECT EXISTS (SELECT 1 FROM core_tournament
            WHERE CURRENT_DATE BETWEEN start_date - ${BACKUP_WINDOW_DAYS}
                                   AND end_date + ${BACKUP_WINDOW_DAYS})")"; then
        log "tournament window check failed; taking hourly dumps anyway"
        return 0
      fi
      [ "$answer" = t ]
      ;;
    *)
      log "BACKUP_HOURLY must be on, off or auto (got '$BACKUP_HOURLY')"
      return 1
      ;;
  esac
}

# Checked up front: a bad value would otherwise abort the shell mid-arithmetic.
check_nightly_hour() {
  case "$BACKUP_NIGHTLY_HOUR" in
    '' | *[!0-9]*) ;;
    *) [ "$((10#$BACKUP_NIGHTLY_HOUR))" -gt 23 ] || return 0 ;;
  esac
  log "BACKUP_NIGHTLY_HOUR must be a UTC hour from 0 to 23 (got '$BACKUP_NIGHTLY_HOUR')"
  return 1
}

# hourly_enabled rejects these too, but only logs once an hour while the
# service stays healthy; at startup a typo stops it with a clear error.
check_hourly_settings() {
  case "$BACKUP_HOURLY" in
    on | off | auto) ;;
    *)
      log "BACKUP_HOURLY must be on, off or auto (got '$BACKUP_HOURLY')"
      return 1
      ;;
  esac
  case "$BACKUP_WINDOW_DAYS" in
    '' | *[!0-9]*)
      log "BACKUP_WINDOW_DAYS must be a whole number of days (got '$BACKUP_WINDOW_DAYS')"
      return 1
      ;;
  esac
}

# No daily dump in the last 24 hours (a failed nightly, or a fresh volume).
daily_overdue() {
  [ -z "$(find "$BACKUP_DIR/daily" -name '*.dump' -mmin -1440 2>/dev/null)" ]
}

tick() {
  check_nightly_hour || return 1
  check_keep_counts || return 1
  # 10# so "08"/"09" are not read as octal.
  if [ "$((10#$1))" -eq "$((10#$BACKUP_NIGHTLY_HOUR))" ] || daily_overdue; then
    run daily
  elif hourly_enabled; then
    run hourly
  fi
}

loop() {
  # As PID 1 bash ignores SIGTERM unless trapped; `sleep & wait` lets the trap fire.
  trap 'exit 0' TERM INT
  check_nightly_hour
  check_keep_counts
  check_hourly_settings
  log "waiting for the database"
  until pg_isready -q; do
    sleep 2 &
    wait $!
  done
  # A (re)deploy should not leave the stack without a dump until the next night.
  if daily_overdue; then
    run daily || true
  fi
  while true; do
    sleep "$((3600 - $(date -u +%s) % 3600))" &
    wait $!
    # A failed dump is logged; the next hour tries again (tick retakes an
    # overdue daily at any hour).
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
