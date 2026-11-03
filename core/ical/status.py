"""Is something syncing the feeds? (#411)

The runner (``manage.py sync_calendar_feeds``, called by #184's tick or host cron) writes a
heartbeat to the shared cache; the feed page reads it so a missing runner is visible instead
of silently stale.
"""

from __future__ import annotations

import datetime as dt

from django.core.cache import cache
from django.utils.timezone import now as timezone_now

HEARTBEAT_KEY = "ical-sync-heartbeat"
#: A runner that has not ticked for this long counts as not running (cron every 5 min is typical).
ALIVE_WITHIN = dt.timedelta(minutes=20)
HEARTBEAT_TTL = 24 * 3600


def beat(now=None) -> None:
    cache.set(HEARTBEAT_KEY, (now or timezone_now()).isoformat(), HEARTBEAT_TTL)


def runner_alive(now=None) -> bool:
    raw = cache.get(HEARTBEAT_KEY)
    if not raw:
        return False
    try:
        last = dt.datetime.fromisoformat(raw)
    except ValueError:
        return False
    return (now or timezone_now()) - last <= ALIVE_WITHIN
