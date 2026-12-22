#!/bin/sh
# The stack's scheduler (the `scheduler` service of docker-compose.portainer.yml): two plain
# loops, no cron. One runs send_due_notifications every minute; the other runs
# generate_regular_notifications every five minutes. The loops run side by side, so a slow pass
# of one (a slow mail server, a tournament lock) never delays the other, and a failing command (a
# database not up yet, a bug) never stops either loop; the next round tries again. Both commands
# are safe to run while the web container runs them too ("Run now" on the Sending messages page).
#
# The web container migrates the database; until it has, the commands fail and are retried.

set -u
cd /app

# every <seconds> <command>: run the command, then wait out the rest of the period; a round
# that took longer starts the next one at once.
every() {
  period=$1
  name=$2
  while :; do
    started=$(date +%s)
    python manage.py "$name" || echo "scheduler: $name failed" >&2
    pause=$((started + period - $(date +%s)))
    if [ "$pause" -gt 0 ]; then
      sleep "$pause"
    fi
  done
}

every 300 generate_regular_notifications &
regular=$!
every 60 send_due_notifications &
sending=$!

# Stop both loops at once on `docker stop`, not after the 10 s grace period.
trap 'kill "$regular" "$sending" 2>/dev/null; exit 0' TERM INT
wait
