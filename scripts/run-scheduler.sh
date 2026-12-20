#!/bin/sh
# The stack's scheduler (the `scheduler` service of docker-compose.portainer.yml): a plain loop,
# no cron. Every minute it runs send_due_notifications; every five minutes, before that, it runs
# generate_regular_notifications. Each command is its own call, so one failing (a database not up
# yet, a bug) never stops the other or the loop; the next round tries again. Both commands are
# safe to run while the web container runs them too ("Run now" on the Sending messages page).
#
# The web container migrates the database; until it has, the commands fail and are retried.

set -u
cd /app

# Stop at once on `docker stop`, not after the 10 s grace period.
trap 'exit 0' TERM INT

next_regular=0
while :; do
  started=$(date +%s)
  if [ "$started" -ge "$next_regular" ]; then
    python manage.py generate_regular_notifications \
      || echo "scheduler: generate_regular_notifications failed" >&2
    next_regular=$((started + 300))
  fi
  python manage.py send_due_notifications \
    || echo "scheduler: send_due_notifications failed" >&2
  # Wait out the rest of the minute; a round that took longer starts the next one at once.
  pause=$((started + 60 - $(date +%s)))
  if [ "$pause" -gt 0 ]; then
    sleep "$pause" &
    wait $!
  fi
done
