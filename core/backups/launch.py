"""Start a manual backup from the web process, and close runs that stopped without a result."""

import subprocess
import sys
from datetime import datetime, timedelta

from auditlog.context import disable_auditlog
from django.conf import settings
from django.db import IntegrityError, transaction

from core.backups.models import BackupRun

#: A run with no result after this long has stopped (the container restarted mid-dump).
STUCK_AFTER = timedelta(hours=1)


def close_stuck_runs(now: datetime) -> None:
    stuck = BackupRun.objects.filter(
        status=BackupRun.Status.RUNNING, started_at__lt=now - STUCK_AFTER
    ).select_for_update()
    # The row lock makes PostgreSQL recheck the status, so a run that saved its result after
    # the page started this query keeps it. The runs table is itself the record of what the
    # system did; the audit log only gets the site admin's "Back up now".
    with transaction.atomic(), disable_auditlog():
        for run in stuck:
            run.finish(error="Stopped without a result within an hour.")


def start_manual_backup(user) -> BackupRun | None:
    """Record a running manual backup and start it once that row commits, so the command finds
    it. ``None`` when a manual backup is already running."""
    try:
        with transaction.atomic():
            run = BackupRun.objects.create(kind=BackupRun.Kind.MANUAL, started_by=user)
    except IntegrityError:  # core_backuprun_one_manual_running
        return None
    transaction.on_commit(lambda: _spawn(run))
    return run


def _spawn(run: BackupRun) -> None:
    command = [sys.executable, str(settings.BASE_DIR / "manage.py"), "backup_nightly"]
    try:
        subprocess.Popen(
            [*command, "--run", str(run.pk)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,  # the command records its outcome on the run
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # outlives a restart of the web worker
        )
    except OSError as exc:
        with disable_auditlog():
            run.finish(error=f"Could not start the backup: {exc}")
