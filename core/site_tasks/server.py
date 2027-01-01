"""Site tasks about the server itself: backups late or never run, and a disk almost full.

See core.site_tasks. The backups follow :func:`core.backups.health.current_health`; the disk is
looked at when the page or the scheduler's pass runs, and nothing is recorded.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from django.conf import settings
from django.urls import reverse

from core.backups.health import current_health, last_good_runs
from core.management.commands import backup_nightly
from core.setup.todo_rules import SITE, TodoKind
from core.site_tasks import SiteTask
from core.site_tasks.messages import ALWAYS

KINDS = (
    TodoKind(
        "backups_late",
        "Scheduled backups fall behind (first shown at once)",
        SITE,
        help="As soon as a daily or weekly backup is late or failed.",
        after_s=86400,
        lowest=3600,
        highest=14 * 86400,
        unit="an acknowledgement, if still behind",
        site=True,
    ),
    TodoKind(
        "backups_never",
        "No backup has ever succeeded",
        SITE,
        help="On the real server, until the first backup succeeds.",
        site=True,
        always=ALWAYS,
    ),
    TodoKind(
        "disk_full",
        "The server's disk is almost full",
        SITE,
        limit=10,
        lowest=1,
        highest=50,
        unit="percent free",
        site=True,
        urgent=True,
        always=ALWAYS,
    ),
)

ACTION_BACKUPS = (
    "Check the backup schedule (crontab) on the server and the failed runs on the backup page."
)


def tasks(now, rules):
    items = []
    if rules.on("backups_late") or rules.on("backups_never"):
        items.extend(_backups(now, rules))
    if rules.on("disk_full"):
        items.extend(_disks(rules.limit("disk_full")))
    return items


def _backups(now, rules):
    health = current_health(now)
    url = reverse("core:backup_status")
    # No successful backup at all, also when some runs failed. A test copy (without
    # RCJ_PRODUCTION=1, which is also what turns mail test mode off) has no backup cron job, so
    # it stays silent there.
    if rules.on("backups_never") and not settings.MAIL_TEST_MODE and not last_good_runs():
        return [
            SiteTask(
                step="backups_never",
                title="No backup has ever succeeded on this server.",
                action="Add the backups to the server's crontab (docs/runbook-restore.md) and run a first backup.",
                url=url,
                link_text="Backups",
                level="danger",
            )
        ]
    if health.level == "danger" and rules.on("backups_late"):
        return [
            SiteTask(
                step="backups_late",
                title=health.problems[0],
                action=ACTION_BACKUPS,
                url=url,
                link_text="Backups",
                level="danger",
                ack_lasts=rules.after("backups_late"),
            )
        ]
    return []


def _paths():
    return (Path(settings.MEDIA_ROOT), backup_nightly.DIRECTORY)


def unchecked(now) -> set[str]:
    """The disks this process cannot see: the scheduler's container may not mount the backup
    directory, so its pass must not take a disk alarm the web pages show for solved."""
    return {f"disk_full:{path}" for path in _paths() if not path.exists()}


def _disks(limit):
    """One item per disk with less than ``limit`` percent free, named by the first path on it."""
    items = []
    seen = set()
    for path in _paths():
        try:
            device = os.stat(path).st_dev
        except FileNotFoundError:
            continue  # no backup directory on a test copy
        if device in seen:
            continue
        seen.add(device)
        usage = shutil.disk_usage(path)
        percent = usage.free * 100 / usage.total
        if percent >= limit:
            continue
        items.append(
            SiteTask(
                step="disk_full",
                case=str(path),
                title=(
                    f"The disk of {path} is almost full: "
                    f"{usage.free / 1e9:.1f} GB free ({percent:.0f}%)."
                ),
                action=(
                    "Free space on the server or enlarge its disk "
                    "before uploads and backups start to fail."
                ),
                url=reverse("core:backup_status"),
                link_text="Backups",
                level="danger",
            )
        )
    return items
