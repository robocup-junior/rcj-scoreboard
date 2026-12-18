"""The site admins' backup page: how the scheduled backups are doing, and "Back up now"."""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.generic import TemplateView
from django_ratelimit.decorators import ratelimit

from core.backups.health import backup_health, last_good_runs
from core.backups.launch import close_stuck_runs, start_manual_backup
from core.backups.models import BackupRun
from core.management.commands.backup_nightly import tournament_requested
from core.shorturl import SiteAdminRequiredMixin

#: Runs listed on the page. During a tournament a run starts every five minutes.
RECENT_RUNS = 50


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
