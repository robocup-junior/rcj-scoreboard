"""The site admins' backup page: how the scheduled backups are doing, and "Back up now". The page
also closes the runs that stopped without a result."""

import subprocess
import sys
from datetime import datetime, timedelta

from auditlog.context import disable_auditlog
from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.generic import TemplateView
from django_ratelimit.decorators import ratelimit

from core.backups.health import backup_health, last_good_runs, tournament_requested
from core.backups.models import BackupRun
from core.mixins import SiteAdminRequiredMixin

#: Runs listed on the page. During a tournament a run starts every five minutes.
RECENT_RUNS = 50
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
    manage = str(settings.BASE_DIR / "manage.py")
    try:
        subprocess.Popen(
            [sys.executable, manage, "backup_nightly", "--run", str(run.pk)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,  # the command records its outcome on the run
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # outlives a restart of the web worker
        )
    except OSError as exc:
        with disable_auditlog():
            run.finish(error=f"Could not start the backup: {exc}")


class BackupAdminMixin(SiteAdminRequiredMixin):
    denied_message = "Only site admins can see and start backups."


class BackupStatusView(BackupAdminMixin, TemplateView):
    template_name = "backups/status.html"

    def get_context_data(self, **kwargs):
        now = timezone.now()
        close_stuck_runs(now)
        runs = list(BackupRun.objects.select_related("started_by")[:RECENT_RUNS])
        last_good = last_good_runs()
        in_window = tournament_requested(now)
        return super().get_context_data(
            **kwargs,
            health=backup_health(last_good, any_run=bool(runs), in_window=in_window, now=now),
            in_window=in_window,
            last_good=[(label, last_good.get(kind)) for kind, label in BackupRun.Kind.choices],
            runs=runs,
            manual_running=BackupRun.objects.filter(
                kind=BackupRun.Kind.MANUAL, status=BackupRun.Status.RUNNING
            ).exists(),
        )


class BackupStartView(BackupAdminMixin, View):
    http_method_names = ["post"]

    @method_decorator(ratelimit(key="user", rate="4/h", method="POST", block=False))
    def post(self, request):
        if getattr(request, "limited", False):
            messages.error(request, "Four manual backups an hour at most. Try again later.")
        else:
            close_stuck_runs(timezone.now())
            if start_manual_backup(request.user):
                messages.success(request, "Backup started. Reload the page to see when it ends.")
            else:
                messages.error(request, "A manual backup is already running.")
        return redirect("core:backup_status")
