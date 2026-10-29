"""Run the due feed syncs (#411). The only caller that matters is a loop, a cron line or
#184's notifier tick; this module has no worker of its own and starts nothing."""

from __future__ import annotations

import datetime as dt
import logging
import time
import zoneinfo
from dataclasses import dataclass, field

from django.utils.timezone import now as timezone_now

from core.ical import status, sync
from core.ical_models import CalendarFeed

logger = logging.getLogger(__name__)

#: A feed is synced from this long before its tournament starts to a day after it ends
#: (calendars are set up in advance).
LEAD = dt.timedelta(days=14)
TRAIL = dt.timedelta(days=1)
#: Stop starting new syncs once a pass has run this long (each fetch can take 15 s).
PASS_BUDGET_SECONDS = 240


@dataclass
class PassResult:
    due: list[int] = field(default_factory=list)  # feed ids that were (or would be) synced
    runs: list = field(default_factory=list)
    skipped_budget: int = 0


def in_season(tournament, now) -> bool:
    """Not archived, and between ``LEAD`` before it starts and ``TRAIL`` after it ends."""
    if tournament.is_archived:
        return False
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    local_day = now.astimezone(tz).date()
    return tournament.start_date - LEAD <= local_day <= tournament.end_date + TRAIL


def due_feeds(now, *, feed_id=None):
    feeds = CalendarFeed.objects.select_related("tournament").order_by("last_attempt_at", "pk")
    if feed_id is not None:
        # An explicit request ignores the interval and the season, but not an archive.
        return [f for f in feeds.filter(pk=feed_id) if not f.tournament.is_archived]
    return [f for f in feeds if sync.due(f, now) and in_season(f.tournament, now)]


def run_due(
    *, now=None, feed_id=None, dry_run=False, trigger="scheduled", fetcher=None, clock=None
):
    """Sync every due feed once. A failing feed never stops the others. ``dry_run`` lists what
    would run and writes nothing (not even the heartbeat)."""
    now = now or timezone_now()
    clock = clock or time.monotonic
    result = PassResult()
    started = clock()
    for feed in due_feeds(now, feed_id=feed_id):
        result.due.append(feed.pk)
        if dry_run:
            continue
        if clock() - started > PASS_BUDGET_SECONDS:
            result.skipped_budget += 1
            continue
        try:
            result.runs.append(sync.sync_feed(feed.pk, trigger=trigger, now=now, fetcher=fetcher))
        except Exception:  # one broken feed must not stop the rest; never log the address
            logger.exception("ical.sync_failed feed=%s", feed.pk)
    if not dry_run:
        status.beat(now)
    return result


def tick(now=None) -> str:
    """The hook #184's notifier tick calls (``core.periodic``): one pass, a short summary."""
    result = run_due(now=now)
    return f"ical: {len(result.runs)} feed(s) synced"
