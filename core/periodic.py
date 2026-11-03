"""Tick tasks: small jobs a periodic runner calls on every tick (#411).

Nothing here starts a worker. Whatever the team runs periodically (the notifier loop of #184,
a host cron line, a task queue) calls ``run_tick()``; ``manage.py sync_calendar_feeds`` is the
same job for a caller that only wants the calendars.

Add a job by listing its dotted path in ``TICK_TASKS``: a callable taking the current time and
returning a short summary line (or ``None``). A task that raises is logged and does not stop
the others.
"""

from __future__ import annotations

import logging

from django.utils.module_loading import import_string
from django.utils.timezone import now as timezone_now

logger = logging.getLogger(__name__)

TICK_TASKS = ("core.ical.runner.tick",)


def run_tick(now=None, tasks=TICK_TASKS) -> list[str]:
    now = now or timezone_now()
    summaries = []
    for path in tasks:
        try:
            summary = import_string(path)(now)
        except Exception:
            logger.exception("periodic.task_failed task=%s", path)
            continue
        if summary:
            summaries.append(summary)
    return summaries
